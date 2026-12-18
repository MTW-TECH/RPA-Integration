"""Testes do nuvem.py (bucket da AWS) com um S3 falso em memória: nada sai desta máquina."""
import hashlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import nuvem  # noqa: E402

BUCKET = "bucket-teste"
PASTA = "rpa-dominio"


class S3Falso:
    def __init__(self, por_pagina=1000):
        self.objetos: dict[str, bytes] = {}
        self.por_pagina = por_pagina
        self.enviados: list[str] = []

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        assert Bucket == BUCKET
        chaves = sorted(k for k in self.objetos if k.startswith(Prefix))
        inicio = int(ContinuationToken or 0)
        pagina = chaves[inicio:inicio + self.por_pagina]
        r = {"Contents": [{"Key": k, "Size": len(self.objetos[k]),
                           "ETag": '"%s"' % hashlib.md5(self.objetos[k]).hexdigest()} for k in pagina]}
        if inicio + self.por_pagina < len(chaves):
            r.update(IsTruncated=True, NextContinuationToken=str(inicio + self.por_pagina))
        return r

    def upload_file(self, Filename, Bucket, Key):
        self.objetos[Key] = Path(Filename).read_bytes()
        self.enviados.append(Key)

    def download_file(self, Bucket, Key, Filename):
        Path(Filename).write_bytes(self.objetos[Key])


def criar_dados(base: Path) -> Path:
    dados = base / "dados"
    proc = dados / "processado"
    (proc / "logs").mkdir(parents=True)
    for nome in ("indice.sqlite", "envios.sqlite"):
        con = sqlite3.connect(proc / nome)
        con.execute("create table t (chave text)")
        con.execute("insert into t values ('35261111222333000181550010000000011000000011')")
        con.commit()
        con.close()
    (proc / "logs" / "envio_api.jsonl").write_text('{"x": 1}\n')
    (proc / "organizado").mkdir()
    (proc / "organizado" / "nota.xml").write_text("<nota/>")           # notas não sobem
    refs = dados / "referencias-empresas"
    (refs / "candidatas").mkdir(parents=True)
    (refs / "644-lista.png").write_bytes(b"png-lista")
    (refs / "candidatas" / "77-cabecalho.png").write_bytes(b"png-candidata")
    exe = dados / "execucoes" / "rodada-1"
    (exe / "fotos").mkdir(parents=True)
    (exe / "compartilhada" / "644").mkdir(parents=True)
    (exe / "fotos" / "01-conectar.png").write_bytes(b"foto")
    (exe / "tela_nfe_original-644.json").write_text("{}")
    (exe / "compartilhada" / "644" / "nota.xml").write_text("<nota/>")  # notas não sobem
    return dados


class TestNuvem(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.s3 = S3Falso()

    def tearDown(self):
        self.tmp.cleanup()

    def test_guardar_sobe_historico_imagens_e_a_rodada_sem_as_notas(self):
        dados = criar_dados(self.base)
        r = nuvem.guardar(dados, self.s3, BUCKET, PASTA, "rodada-1")
        self.assertEqual(r, {"historico": 3, "imagens": 2, "execucao": 2})
        self.assertEqual(sorted(self.s3.objetos), [
            "rpa-dominio/execucoes/rodada-1/fotos/01-conectar.png",
            "rpa-dominio/execucoes/rodada-1/tela_nfe_original-644.json",
            "rpa-dominio/historico/envios.sqlite",
            "rpa-dominio/historico/indice.sqlite",
            "rpa-dominio/historico/logs/envio_api.jsonl",
            "rpa-dominio/referencias-empresas/644-lista.png",
            "rpa-dominio/referencias-empresas/candidatas/77-cabecalho.png",
        ])
        self.assertFalse(any(k.endswith(".xml") for k in self.s3.objetos))

    def test_guardar_de_novo_sem_mudanca_nao_sobe_nada(self):
        dados = criar_dados(self.base)
        nuvem.guardar(dados, self.s3, BUCKET, PASTA, "rodada-1")
        self.s3.enviados.clear()
        r = nuvem.guardar(dados, self.s3, BUCKET, PASTA, "rodada-1")
        self.assertEqual(r, {"historico": 0, "imagens": 0, "execucao": 0})
        self.assertEqual(self.s3.enviados, [])

    def test_guardar_sobe_o_que_mudou(self):
        dados = criar_dados(self.base)
        nuvem.guardar(dados, self.s3, BUCKET, PASTA)
        con = sqlite3.connect(dados / "processado" / "envios.sqlite")
        con.execute("insert into t values ('outra')")
        con.commit()
        con.close()
        (dados / "referencias-empresas" / "99-lista.png").write_bytes(b"png-nova")
        self.s3.enviados.clear()
        r = nuvem.guardar(dados, self.s3, BUCKET, PASTA)
        self.assertEqual(sorted(self.s3.enviados), ["rpa-dominio/historico/envios.sqlite",
                                                    "rpa-dominio/referencias-empresas/99-lista.png"])
        self.assertEqual(r["execucao"], 0)

    def test_baixar_num_disco_novo_traz_imagens_e_historico(self):
        nuvem.guardar(criar_dados(self.base / "antiga"), self.s3, BUCKET, PASTA, "rodada-1")
        novo = self.base / "nova" / "dados"
        r = nuvem.baixar(novo, self.s3, BUCKET, PASTA)
        self.assertEqual(r, {"imagens": 2, "historico": 3})
        self.assertEqual((novo / "referencias-empresas" / "644-lista.png").read_bytes(), b"png-lista")
        con = sqlite3.connect(novo / "processado" / "indice.sqlite")
        self.assertEqual(con.execute("select count(*) from t").fetchone()[0], 1)
        con.close()
        self.assertFalse(list(novo.rglob("*.baixando")))

    def test_baixar_nunca_troca_o_que_ja_existe_aqui(self):
        dados = criar_dados(self.base)
        nuvem.guardar(dados, self.s3, BUCKET, PASTA)
        self.s3.objetos["rpa-dominio/referencias-empresas/644-lista.png"] = b"outra-versao"
        self.s3.objetos["rpa-dominio/historico/logs/envio_api.jsonl"] = b"outro-log"
        r = nuvem.baixar(dados, self.s3, BUCKET, PASTA)
        self.assertEqual(r, {"imagens": 0, "historico": 0})
        self.assertEqual((dados / "referencias-empresas" / "644-lista.png").read_bytes(), b"png-lista")
        self.assertEqual((dados / "processado" / "logs" / "envio_api.jsonl").read_text(), '{"x": 1}\n')

    def test_chave_que_tenta_sair_da_pasta_e_ignorada(self):
        self.s3.objetos["rpa-dominio/referencias-empresas/../../fora.png"] = b"x"
        self.s3.objetos["rpa-dominio/referencias-empresas/ok.png"] = b"y"
        dados = self.base / "dados"
        r = nuvem.baixar(dados, self.s3, BUCKET, PASTA)
        self.assertEqual(r["imagens"], 1)
        self.assertFalse((self.base / "fora.png").exists())
        self.assertFalse((dados / "fora.png").exists())

    def test_lista_com_varias_paginas(self):
        self.s3 = S3Falso(por_pagina=1)
        nuvem.guardar(criar_dados(self.base / "a"), self.s3, BUCKET, PASTA, "rodada-1")
        r = nuvem.baixar(self.base / "b", self.s3, BUCKET, PASTA)
        self.assertEqual(r, {"imagens": 2, "historico": 3})

    def test_execucao_id_invalido(self):
        with self.assertRaises(ValueError):
            nuvem.guardar(criar_dados(self.base), self.s3, BUCKET, PASTA, "../outra")


if __name__ == "__main__":
    unittest.main()
