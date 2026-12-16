"""Transferência e limpeza do servidor com um servidor simulado (sem conexão).

O ponto principal: o robô só manda apagar no servidor quando tudo chegou aqui
igual (nomes, tamanhos, XML que abre, datas no período).
"""
import io
import re
import sys
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import robo  # noqa: E402
from remoto import Parada  # noqa: E402
from test_pos_processamento import (TERCEIRO, chave, chave_cte, chave_nfse, cte, evento, evento_cte,  # noqa: E402
                                    evento_nfse, nfse, nota)

PASTA_SERVIDOR = r"C:\Users\robo\Documents\robo-levdata"


class RoboSimulado(robo.Robo):
    """Troca o Win+R por um 'servidor' em memória que entende os comandos do robô."""

    def __init__(self, *a, servidor=None, sabotar=None, **kw):
        super().__init__(*a, **kw)
        self.servidor = dict(servidor or {})     # nome -> bytes na pasta do robô no servidor
        self.sabotar = sabotar
        self.comandos = []

    def xmls(self):
        return {n: c for n, c in self.servidor.items() if n.endswith(".xml")}   # os comandos usam *.xml

    def comando_windows(self, comando):
        limite = robo.LIMITE_ARQUIVO if self.modo_comandos() == "arquivo" else robo.LIMITE_EXECUTAR
        assert len(comando) <= limite, len(comando)
        self.comandos.append(comando)
        assert comando.startswith(f"cmd /c cd /d {self.cfg['dominio']['pasta_servidor']} && "), comando
        emp, d = re.search(r"\\levdata\\(\d+)\\([a-z_]+)", comando).groups()   # d: entradas, cte_entradas...
        assert emp == self.empresa, (emp, self.empresa)     # só mexe na pasta da empresa da vez
        aqui = self.compartilhada / emp
        lista = "".join(f"{n};{len(c)}\r\n" for n, c in self.xmls().items())
        if "copy /y *.xml" in comando:                      # modo arquivos
            (aqui / f"{d}-lista.txt").write_text(lista, encoding="cp850")
            for n, c in self.xmls().items():
                if self.sabotar == "faltando" and n == next(iter(self.xmls())):
                    continue
                if self.sabotar == "cortado":
                    c = c[: len(c) // 2]
                (aqui / d / n).write_bytes(c)
        elif "tar -a -cf lote.zip" in comando or "copy /y lista.txt" in comando:
            # zip: 1º comando só compacta no servidor; 2º traz lista e zip; no modo 'arquivo' os dois juntos
            if "tar -a -cf lote.zip" in comando:
                self.servidor["lista.txt"] = lista.encode("cp850")
                if self.xmls() and self.sabotar != "sem_tar":
                    buf = io.BytesIO()
                    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                        for i, (n, c) in enumerate(self.xmls().items()):
                            if self.sabotar == "zip_faltando" and i == 0:
                                continue
                            z.writestr(n, c)
                    self.servidor["lote.zip"] = buf.getvalue()
                if "-zipado.txt" in comando:
                    (aqui / f"{d}-zipado.txt").write_text("fim\r\n")
            if "copy /y lista.txt" in comando:
                (aqui / f"{d}-lista.txt").write_bytes(self.servidor["lista.txt"])
                if self.sabotar == "queda":                 # a conexão cai depois da lista, no meio do zip
                    if "lote.zip" in self.servidor:
                        (aqui / f"{d}.zip").write_bytes(self.servidor["lote.zip"][:50])
                    self.s.viva.return_value = False
                    return
                if "lote.zip" in self.servidor:
                    dados = self.servidor["lote.zip"]
                    if self.sabotar == "zip_estragado":
                        dados = dados[:-40]
                    (aqui / f"{d}.zip").write_bytes(dados)
                (aqui / f"{d}-zip.txt").write_text("ok\r\n")
        elif "del /q" in comando:
            alvos = comando.split("del /q ", 1)[1].split(" &", 1)[0].split()
            self.servidor = {n: c for n, c in self.servidor.items()
                             if not (n in alvos or ("*.xml" in alvos and n.endswith(".xml")))}
            (aqui / f"{d}-depois.txt").write_text("\r\n".join(self.servidor), encoding="cp850")
        else:
            raise AssertionError(f"comando inesperado: {comando}")


class TestTransferir(unittest.TestCase):
    """Modo arquivos: copia um por um."""
    modo = "arquivos"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cfg = {
            "dominio": {"pasta_servidor": PASTA_SERVIDOR},
            "dados": {"pasta": self.tmp},
            "tempos": {"transferencia_s": 5, "exportacao_s": 5},
            "transferencia": {"modo": self.modo},
        }
        self.args = SimpleNamespace(empresa="644", cnpj="11222333000181", de=date(2026, 11, 3),
                                    ate=date(2026, 11, 3), direcoes=["entradas"], execucao_id="t1",
                                    parar_antes_de=None, anexar=False, sozinho=False, a_partir_de=None)
        p = mock.patch.object(robo.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)

    def robo(self, servidor, sabotar=None):
        r = RoboSimulado(self.cfg, self.args, servidor=servidor, sabotar=sabotar)
        r.controle.mkdir(parents=True)
        return r

    def notas(self, n=3, data="2026-11-03"):
        return {f"{chave(numero=i)}.xml": nota(numero=i, data=data) for i in range(1, n + 1)}

    def apagou(self, r):
        return any("del /q" in c for c in r.comandos)

    def test_tudo_certo_copia_e_apaga_so_os_xml_da_pasta_do_robo(self):
        r = self.robo(self.notas(3))
        r.transferir("entradas")
        self.assertEqual(r.resultados["entradas"], 3)
        self.assertEqual(len(list((r.pasta_empresa / "entradas").glob("*.xml"))), 3)
        self.assertEqual(r.servidor, {})
        apagar = [c for c in r.comandos if "del /q" in c][0]
        self.assertIn(f"cd /d {PASTA_SERVIDOR} && del /q *.xml", apagar)
        self.assertNotIn("/s", apagar.split("&")[1])          # nunca apaga subpastas

    def test_arquivo_faltando_nao_apaga(self):
        r = self.robo(self.notas(3), sabotar="faltando")
        with self.assertRaisesRegex(Parada, "NÃO apaguei"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))

    def test_arquivo_cortado_nao_apaga(self):
        r = self.robo(self.notas(2), sabotar="cortado")
        with self.assertRaisesRegex(Parada, "NÃO apaguei"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))

    def test_nota_fora_do_periodo_nao_apaga(self):
        r = self.robo(self.notas(2, data="2026-11-04"))
        with self.assertRaisesRegex(Parada, "fora do período"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))

    def test_canceladas_de_outros_meses_sao_aceitas(self):
        self.args.direcoes = ["canceladas"]
        ev = {f"{chave(numero=9)}_110111.xml": evento(chave(numero=9), data="2026-10-20")}
        r = self.robo(ev)
        r.transferir("canceladas")
        self.assertEqual(r.resultados["canceladas"], 1)
        self.assertTrue(self.apagou(r))

    def test_exportacao_vazia_nao_manda_apagar(self):
        r = self.robo({})
        r.transferir("entradas")
        self.assertEqual(r.resultados["entradas"], 0)
        self.assertFalse(self.apagou(r))

    def test_sobra_no_servidor_depois_de_apagar_para(self):
        servidor = self.notas(1)
        servidor["outro.txt"] = b"x"
        r = self.robo(servidor)
        with self.assertRaisesRegex(Parada, "não ficou vazia"):
            r.transferir("entradas")


class TestConfig(unittest.TestCase):
    def test_config_do_repositorio(self):
        cfg = robo.carregar_config()
        self.assertNotIn(" ", cfg["dominio"]["pasta_servidor"])
        self.assertFalse(str(cfg["dados"]["pasta"]).startswith(str(robo.PASTA)))   # dados fora do código

    def test_periodo_em_dois_meses_e_recusado(self):
        with self.assertRaises(SystemExit):
            robo.main(["rodar", "--empresa", "644", "--cnpj", "11222333000181",
                       "--de", "2026-10-30", "--ate", "2026-11-02"])


class TestTransferirZip(TestTransferir):
    """Modo zip: herda os testes do modo arquivos que valem para os dois e soma os do zip."""
    modo = "zip"

    def robo(self, servidor, sabotar=None):
        r = RoboSimulado(self.cfg, self.args, servidor=servidor, sabotar=sabotar)
        r.controle.mkdir(parents=True)
        return r

    # os dois de "arquivo por arquivo" não se aplicam ao zip
    def test_arquivo_faltando_nao_apaga(self):
        r = self.robo(self.notas(3), sabotar="zip_faltando")
        with self.assertRaisesRegex(Parada, "NÃO apaguei"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))

    def test_arquivo_cortado_nao_apaga(self):
        r = self.robo(self.notas(2), sabotar="zip_estragado")
        with self.assertRaisesRegex(Parada, "NÃO apaguei"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))

    def test_servidor_sem_tar_nao_apaga(self):
        r = self.robo(self.notas(2), sabotar="sem_tar")
        with self.assertRaisesRegex(Parada, "zip não chegou"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))
        self.assertEqual(len([n for n in r.servidor if n.endswith(".xml")]), 2)

    def test_tudo_certo_copia_e_apaga_so_os_xml_da_pasta_do_robo(self):
        r = self.robo(self.notas(3))
        r.transferir("entradas")
        self.assertEqual(r.resultados["entradas"], 3)
        self.assertTrue((r.pasta_empresa / "entradas.zip").exists())
        self.assertEqual(r.servidor, {})                   # xml, zip e lista apagados
        apagar = [c for c in r.comandos if "del /q" in c][0]
        self.assertIn(f"cd /d {PASTA_SERVIDOR} && del /q *.xml lote.zip lista.txt", apagar)
        self.assertNotIn("/s", apagar.split("&")[1])

    def test_exportacao_vazia_nao_manda_apagar(self):
        # sem notas: só a lista vazia fica no servidor, e ela é apagada
        r = self.robo({})
        r.transferir("entradas")
        self.assertEqual(r.resultados["entradas"], 0)
        self.assertEqual(r.servidor, {})

    def test_zip_que_ja_existia_aqui_para(self):
        r = self.robo(self.notas(1))
        r.pasta_empresa.mkdir(parents=True)
        (r.pasta_empresa / "entradas.zip").write_bytes(b"velho")
        with self.assertRaisesRegex(Parada, "já existia"):
            r.transferir("entradas")
        self.assertEqual(r.comandos, [])

    def test_posprocessar_le_o_zip(self):
        r = self.robo(self.notas(3))
        r.transferir("entradas")
        r.posprocessar()
        self.assertEqual(r.resultados["entradas_lote"]["ok"], 3)

    def test_dois_comandos_para_trazer(self):
        r = self.robo(self.notas(2))
        r.transferir("entradas")
        self.assertEqual(len(r.comandos), 3)                # compactar, copiar, apagar
        self.assertIn("echo fim> \\\\tsclient\\levdata\\644\\entradas-zipado.txt", r.comandos[0])


class TestTransferirZipArquivo(TestTransferirZip):
    """Modo zip com os comandos num .cmd: compactar e copiar num comando só (15/12)."""

    def setUp(self):
        super().setUp()
        self.cfg["transferencia"]["comandos"] = "arquivo"

    def test_dois_comandos_para_trazer(self):
        r = self.robo(self.notas(2))
        r.transferir("entradas")
        self.assertEqual(len(r.comandos), 2)                # compactar+copiar, apagar
        u = "\\\\tsclient\\levdata\\644\\entradas"
        self.assertEqual(r.comandos[0],
                         f"cmd /c cd /d {PASTA_SERVIDOR} && (for %f in (*.xml) do @echo %~nxf;%~zf) > lista.txt && "
                         f"(tar -a -cf lote.zip *.xml & copy /y lista.txt {u}-lista.txt && "
                         f"(copy /y lote.zip {u}.zip & echo ok> {u}-zip.txt))")
        self.assertTrue(r.comandos[1].startswith(f"cmd /c cd /d {PASTA_SERVIDOR} && del /q "))


class TestPonte(unittest.TestCase):
    """Ao conectar, o robô confere que o servidor enxerga a pasta compartilhada."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = {"servidor": {"endereco": "x", "usuario": "u", "dominio_ad": "d", "cofre": "c"},
               "dominio": {"pasta_servidor": PASTA_SERVIDOR}, "dados": {"pasta": Path(tmp.name)},
               "tempos": {"ponte_s": 0.05}}
        args = SimpleNamespace(empresa="644", cnpj="11222333000181", execucao_id="t1",
                               parar_antes_de=None, anexar=False)
        self.r = robo.Robo(cfg, args)
        self.r.esperar = lambda *a, **k: (SimpleNamespace(nome="desktop_dominio_contabil"), (0, 0))
        self.sessoes, self.comandos = [], []
        for alvo, valor in ((robo.time, "sleep"), (robo.Sessao, "conectar")):
            p = mock.patch.object(alvo, valor, (lambda s: None) if valor == "sleep" else self.nova_sessao)
            p.start()
            self.addCleanup(p.stop)

    def nova_sessao(self, *a, **k):
        s = mock.Mock()
        s.foto.return_value = Path("foto.png")
        self.sessoes.append(s)
        return s

    def rodar(self, pasta_aparece):
        """pasta_aparece[i]: na conexão i o servidor enxerga a pasta?"""
        def comando(c, **k):
            self.comandos.append(c)
            if pasta_aparece[len(self.sessoes) - 1]:
                (self.r.controle / "ponte.txt").write_text("ok \r\n")
        self.r.comando_windows = comando
        self.r.conectar()

    def test_pasta_aparece_de_primeira(self):
        self.rodar([True])
        self.assertEqual(len(self.sessoes), 1)
        self.sessoes[0].desconectar.assert_not_called()

    def test_pasta_some_e_reconecta_uma_vez(self):
        self.rodar([False, True])
        self.assertEqual(len(self.sessoes), 2)
        self.sessoes[0].desconectar.assert_called_once()
        self.assertIs(self.r.s, self.sessoes[1])

    def test_pasta_some_duas_vezes_para(self):
        with self.assertRaisesRegex(Parada, "pasta compartilhada"):
            self.rodar([False, False])
        self.assertEqual(len(self.sessoes), 2)       # não fica reconectando

    def test_comando_de_teste_so_escreve_na_nossa_pasta(self):
        self.rodar([True])
        self.assertEqual(self.comandos, [robo.COMANDO_PONTE])
        c = robo.COMANDO_PONTE.lower()
        self.assertTrue(c.startswith("cmd /c echo ok> \\\\tsclient\\levdata\\controle\\"))
        for perigoso in ("del", "rd ", "rmdir", "move", "&", "|"):
            self.assertNotIn(perigoso, c)


class TestLinhaSelecionada(unittest.TestCase):
    """A linha azul da Troca de empresas é achada onde estiver (topo ou meio da lista)."""
    AZUL = (0, 123, 214)

    def tela(self, faixas=(), fundo=(255, 255, 255)):
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (1280, 800), fundo)
        d = ImageDraw.Draw(img)
        for y in faixas:
            d.rectangle((412, y, 849, y + 17), fill=self.AZUL)
            d.rectangle((470, y + 3, 700, y + 11), fill=(255, 255, 255))   # "texto" branco
        return img

    def test_foto_real_da_644_no_topo(self):
        from PIL import Image
        foto = Path(__file__).resolve().parent.parent / "fotos/sessao/150120-digitar.png"
        if not foto.exists():
            self.skipTest("foto de 11/12 não está aqui")
        self.assertEqual(robo.linha_selecionada(Image.open(foto)), (412, 290, 850, 308))

    def test_codigo_pequeno_linha_no_meio(self):
        self.assertEqual(robo.linha_selecionada(self.tela([537])), (412, 537, 850, 555))

    def test_sem_linha_selecionada(self):
        self.assertIsNone(robo.linha_selecionada(self.tela()))

    def test_duas_linhas_azuis_nao_confere(self):
        self.assertIsNone(robo.linha_selecionada(self.tela([300, 537])))

    def test_tela_toda_azul_nao_confere(self):
        self.assertIsNone(robo.linha_selecionada(self.tela(fundo=self.AZUL)))


class TestCampoNotas(unittest.TestCase):
    """O robô lê o campo Notas (Todas / Somente…) com e sem foco, e não lê com a lista aberta."""
    CASOS = [("145932-nfe-notas-somente.png", "somente"), ("150641-tecla-Up.png", "somente"),
             ("150646-tecla-Down.png", "todas"), ("150617-tecla-Escape.png", "todas"),
             ("160229-digitar.png", "todas"), ("081937-nfe-lembrou-canceladas.png", "todas"),
             ("150544-clicar-aqui.png", None), ("150608-tecla-Down.png", None),
             ("150120-digitar.png", None)]          # a última nem é a janela de NF-e

    def test_fotos_reais(self):
        from PIL import Image
        from remoto import carregar_refs
        refs = carregar_refs()
        fotos = Path(__file__).resolve().parent.parent / "fotos/sessao"
        for arq, esperado in self.CASOS:
            if not (fotos / arq).exists():
                continue
            with self.subTest(arq):
                self.assertEqual(robo.ler_notas(Image.open(fotos / arq), refs), esperado)

    CASOS_CTE = [("103405-clicar-aqui.png", "somente"), ("104528-clicar-aqui.png", "somente"),   # 644 e 15
                 ("103508-digitar.png", "todas"), ("103452-clique-450-353.png", "todas"),        # sem e com foco
                 ("103851-clique-540-340.png", "somente"),
                 ("103442-clique-813-321.png", None), ("103841-clique-813-321.png", None),       # lista aberta
                 ("103908-clicar-aqui.png", None),                                               # janela fechada
                 ("160229-digitar.png", None)]                                                   # janela de NF-e

    def test_fotos_reais_cte(self):
        from PIL import Image
        from remoto import carregar_refs
        refs = carregar_refs()
        fotos = Path(__file__).resolve().parent.parent / "fotos/sessao"
        for arq, esperado in self.CASOS_CTE:
            if not (fotos / arq).exists():
                continue
            with self.subTest(arq):
                self.assertEqual(robo.ler_notas(Image.open(fotos / arq), refs, "cte"), esperado)
        if (fotos / "103508-digitar.png").exists():         # a tela de CT-e não é lida como NF-e
            self.assertIsNone(robo.ler_notas(Image.open(fotos / "103508-digitar.png"), refs, "nfe"))


class TestFimExportacao(unittest.TestCase):
    def robo(self, imagens, parada_s=100):
        from remoto import carregar_refs
        r = robo.Robo.__new__(robo.Robo)
        r.cfg = {"tempos": {"exportacao_s": 30, "tela_parada_s": parada_s}}
        r.refs = carregar_refs()
        r.s = mock.Mock()
        r.s.imagem.side_effect = imagens
        r.clicar, r.esperar = mock.Mock(), mock.Mock()
        p = mock.patch.object(robo.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)
        return r

    def test_sem_arquivos_no_periodo_clica_ok_e_segue(self):
        from PIL import Image
        foto = Path(__file__).resolve().parent.parent / "fotos/sessao/153229-foto.png"
        if not foto.exists():
            self.skipTest("foto de 14/12 não está aqui")
        r = self.robo(lambda: Image.open(foto))
        self.assertEqual(r.aguardar_fim_exportacao(), "vazio")
        r.clicar.assert_called_once_with("aviso_sem_arquivos_ok")

    def test_relogio_da_barra_nao_esconde_tela_parada(self):
        from PIL import Image
        n = [0]

        def tela():
            n[0] += 1
            img = Image.new("RGB", (1280, 800), (255, 255, 255))
            img.putpixel((1200, 780), (n[0] % 256, 0, 0))       # só o "relógio" muda
            return img
        r = self.robo(tela, parada_s=0.01)
        with self.assertRaisesRegex(Parada, "a tela parou"):
            r.aguardar_fim_exportacao()


class TestCnpjDasNotas(unittest.TestCase):
    """Empresa nova sem CNPJ: o robô descobre pelas notas e para antes de organizar."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def zip(self, nome, docs):
        arq = self.tmp / nome
        with zipfile.ZipFile(arq, "w") as z:
            for i, d in enumerate(docs):
                z.writestr(f"{i}.xml", d)
        return arq

    def test_compra_e_venda_indicam_a_empresa(self):
        from test_pos_processamento import EMPRESA, TERCEIRO
        e = self.zip("entradas.zip", [nota(cnpj_emit=TERCEIRO, dest=EMPRESA, numero=1)])
        s = self.zip("saidas.zip", [nota(cnpj_emit=EMPRESA, dest="99888777000166", numero=2)])
        self.assertEqual(robo.cnpj_das_notas([e, s]), ([EMPRESA], 2))

    def test_um_so_parceiro_fica_ambiguo(self):
        from test_pos_processamento import EMPRESA, TERCEIRO
        e = self.zip("entradas.zip", [nota(cnpj_emit=TERCEIRO, dest=EMPRESA, numero=n) for n in (1, 2)])
        self.assertEqual(robo.cnpj_das_notas([e])[0], sorted([EMPRESA, TERCEIRO]))

    def test_posprocessar_sem_cnpj_para_e_nao_organiza(self):
        from test_pos_processamento import EMPRESA, TERCEIRO
        cfg = {"dados": {"pasta": self.tmp}, "dominio": {"pasta_servidor": PASTA_SERVIDOR}, "tempos": {}}
        args = SimpleNamespace(empresa="14", cnpj=None, de=date(2026, 11, 16), ate=date(2026, 11, 30),
                               execucao_id="t9", anexar=False, parar_antes_de=None)
        r = robo.Robo(cfg, args)
        r.compartilhada.mkdir(parents=True)
        with zipfile.ZipFile(r.compartilhada / "saidas.zip", "w") as z:
            z.writestr("a.xml", nota(cnpj_emit=EMPRESA, dest=TERCEIRO, numero=1))
            z.writestr("b.xml", nota(cnpj_emit=EMPRESA, dest="99888777000166", numero=2))
        with self.assertRaisesRegex(Parada, f"indicam {EMPRESA}"):
            r.posprocessar()
        self.assertFalse((self.tmp / "processado").exists())


class TestMenuNaColuna(unittest.TestCase):
    """Itens do menu achados em qualquer altura (o menu muda conforme a empresa), um só lugar."""
    CASOS = [("menu_importacao", "160034-tecla-alt-u.png", (558, 567)),
             ("menu_importacao", "170819-parada-14.png", (558, 603)),      # empresa 14: menu maior
             ("menu_exportacao", "160034-tecla-alt-u.png", (558, 589)),
             ("menu_importacao_padrao", "160042-clique-591-574.png", (1021, 597)),
             ("menu_importacao_api", "160050-clique-1072-604.png", (723, 533)),
             ("menu_nfe", "160059-clique-767-540.png", (1019, 535)),
             ("menu_cte", "160059-clique-767-540.png", (1019, 623)),
             ("menu_cte", "103356-clicar-aqui.png", (1019, 623))]           # 16/12

    def setUp(self):
        from remoto import carregar_refs
        self.refs = carregar_refs()
        self.fotos = Path(__file__).resolve().parent.parent / "fotos/sessao"

    def test_fotos_reais(self):
        from PIL import Image
        from remoto import mascara, procurar_coluna
        for nome, arq, esperado in self.CASOS:
            if not (self.fotos / arq).exists():
                continue
            with self.subTest(arq=arq, nome=nome):
                self.assertEqual(procurar_coluna(mascara(Image.open(self.fotos / arq)), self.refs[nome]), esperado)

    def test_dois_lugares_parecidos_nao_clica(self):
        from PIL import Image
        from remoto import mascara, procurar_coluna
        foto = self.fotos / "160034-tecla-alt-u.png"
        if not foto.exists():
            self.skipTest("foto de 11/12 não está aqui")
        img = Image.open(foto).convert("RGB")
        item = img.crop((557, 566, 625, 583))
        img.paste(item, (557, 300))                     # um 2º "Importação" no menu
        self.assertIsNone(procurar_coluna(mascara(img), self.refs["menu_importacao"]))


class TestMesmoCaminho(unittest.TestCase):
    """O robô compara o print do Caminho de antes com o de agora (não lê o texto)."""

    def campo(self, texto, dx=0):
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (405, 13), (255, 255, 255))
        ImageDraw.Draw(img).text((4 + dx, 0), texto, fill=(0, 0, 0))
        return img

    def test_mesmo_texto(self):
        self.assertTrue(robo.mesmo_caminho(self.campo(r"X:\Fulano"), self.campo(r"X:\Fulano")))

    def test_mesmo_texto_1px_ao_lado(self):
        self.assertTrue(robo.mesmo_caminho(self.campo(r"X:\Fulano", dx=1), self.campo(r"X:\Fulano")))

    def test_texto_diferente(self):
        self.assertFalse(robo.mesmo_caminho(self.campo(r"C:\Users\robo\Documents\robo-levdata"),
                                            self.campo(r"X:\Fulano")))

    def test_vazio_nao_e_igual(self):
        self.assertFalse(robo.mesmo_caminho(self.campo(""), self.campo(r"X:\Fulano")))


class TestLimiteExecutar(unittest.TestCase):
    def test_comando_longo_demais_nao_e_digitado(self):
        r = robo.Robo.__new__(robo.Robo)
        r.cfg, r.s = {}, mock.Mock()
        with self.assertRaisesRegex(Parada, "limite da janela Executar"):
            r.comando_windows("cmd /c " + "x" * 300)
        r.s.teclas.assert_not_called()

    def test_no_arquivo_cabe_mais_mas_tem_limite(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = robo.Robo.__new__(robo.Robo)
            r.cfg, r.s = {"transferencia": {"comandos": "arquivo"}}, mock.Mock()
            r.controle, r.log, r.r = Path(tmp), mock.Mock(), lambda nome: nome
            r.s.esperar.return_value = (SimpleNamespace(nome="executar_titulo"), (0, 0))
            r.esperar = lambda *a, **k: None
            with mock.patch.object(robo.time, "sleep", lambda s: None):
                r.comando_windows("cmd /c echo " + "x" * 300)            # 300 letras: vai no .cmd
                self.assertEqual(len(list(Path(tmp).glob("*.cmd"))), 1)
                with self.assertRaisesRegex(Parada, "limite do arquivo"):
                    r.comando_windows("cmd /c echo " + "x" * 1000)
            self.assertEqual(len(list(Path(tmp).glob("*.cmd"))), 1)     # o longo demais nem foi gravado


class TestEsperarArquivo(unittest.TestCase):
    """O servidor cria o arquivo de resposta e só depois escreve nele."""

    def esperar(self, pedacos):
        """pedacos: o que o servidor escreve a cada espera do robô (None = cria vazio)."""
        r = robo.Robo.__new__(robo.Robo)
        r.s = None
        with tempfile.TemporaryDirectory() as tmp:
            arq, fila, esperas = Path(tmp) / "x.txt", iter(pedacos), []

            def dormir(s):
                esperas.append(s)
                p = next(fila, "")
                with open(arq, "a") as f:
                    f.write(p or "")
            with mock.patch.object(robo.time, "sleep", dormir):
                return r.esperar_arquivo(arq, 30), esperas

    def test_vazio_por_um_instante_nao_e_aceito(self):
        texto, esperas = self.esperar([None, "", "ok\r\n"])
        self.assertEqual(texto, "ok\n")                   # (a leitura troca o \r\n do Windows por \n)
        self.assertEqual(set(esperas), {robo.CONFERIR_S})

    def test_crescendo_espera_parar(self):
        texto, _ = self.esperar([None, "a.xml;1\r\n", "b.xml;2\r\n"])
        self.assertEqual(texto, "a.xml;1\nb.xml;2\n")

    def test_resposta_vazia_de_verdade(self):
        """depois.txt vazio = pasta limpa: aceita depois de 1 s parado."""
        texto, esperas = self.esperar([None])
        self.assertEqual(texto, "")
        self.assertGreaterEqual(len(esperas), 1 + robo.CONFERENCIAS_IGUAIS)


class TestArquivoComando(unittest.TestCase):
    """Modo 'arquivo': o comando vai inteiro num .cmd e no Executar só se digita o caminho dele."""

    ZIP = (f"cmd /c cd /d {PASTA_SERVIDOR} && (for %f in (*.xml) do @echo %~nxf;%~zf) > lista.txt && "
           "tar -a -cf lote.zip *.xml & echo fim> \\\\tsclient\\levdata\\644\\entradas-zipado.txt")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = {"servidor": {"endereco": "x", "usuario": "u", "dominio_ad": "d", "cofre": "c"},
                    "dominio": {"pasta_servidor": PASTA_SERVIDOR}, "dados": {"pasta": Path(tmp.name)},
                    "transferencia": {"modo": "zip", "comandos": "arquivo"},
                    "tempos": {"ponte_s": 0.05, "transferencia_s": 5, "exportacao_s": 5}}
        self.r = self.robo(self.cfg)
        p = mock.patch.object(robo.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def robo(cfg):
        args = SimpleNamespace(empresa="644", cnpj=EMP, execucao_id="t1", parar_antes_de=None, anexar=False)
        r = robo.Robo(cfg, args)
        r.s = mock.Mock()
        r.s.esperar.return_value = (SimpleNamespace(nome="executar_titulo"), (0, 0))   # a janela Executar abriu
        r.esperar = lambda *a, **k: (SimpleNamespace(nome="executar_titulo"), (0, 0))
        return r

    def digitado(self):
        return [c.args[0] for c in self.r.s.digitar.call_args_list]

    def test_grava_o_comando_e_digita_so_o_caminho(self):
        self.r.comando_windows(self.ZIP)
        self.assertEqual(self.digitado(), ["cmd /c \\\\tsclient\\levdata\\controle\\c0001.cmd"])
        self.assertLessEqual(len(self.digitado()[0]), 44)
        esperado = (f"@echo off\r\ncd /d {PASTA_SERVIDOR} && (for %%f in (*.xml) do @echo %%~nxf;%%~zf) "
                    "> lista.txt && tar -a -cf lote.zip *.xml & echo fim> "
                    "\\\\tsclient\\levdata\\644\\entradas-zipado.txt\r\n")
        self.assertEqual((self.r.controle / "c0001.cmd").read_bytes(), esperado.encode("ascii"))
        self.r.s.teclas.assert_any_call("Return")

    def test_nunca_reaproveita_um_arquivo(self):
        self.r.controle.mkdir(parents=True)
        (self.r.controle / "c0007.cmd").write_bytes(b"antigo")
        self.r.comando_windows(self.ZIP)
        self.r.comando_windows("cmd /c echo ok> \\\\tsclient\\levdata\\controle\\x.txt")
        self.assertEqual((self.r.controle / "c0007.cmd").read_bytes(), b"antigo")
        self.assertTrue(self.digitado()[0].endswith("\\c0008.cmd"))
        self.assertTrue(self.digitado()[1].endswith("\\c0009.cmd"))

    def test_todo_comando_do_robo_vira_arquivo_igual(self):
        """Os comandos reais (modos zip e arquivos): só tira o 'cmd /c' e dobra o %."""
        for modo in ("zip", "arquivos"):
            sim = RoboSimulado(self.cfg | {"transferencia": {"modo": modo}}, SimpleNamespace(
                empresa="644", cnpj=EMP, execucao_id=f"s-{modo}", parar_antes_de=None, anexar=False,
                de=date(2026, 11, 3), ate=date(2026, 11, 3)),
                servidor={f"{chave(numero=i)}.xml": nota(numero=i, data="2026-11-03") for i in (1, 2)})
            for d in robo.DIRECOES:
                sim.transferir(d)
            self.assertEqual(sim.servidor, {})
            for c in sim.comandos + [robo.COMANDO_TESTE_ARQUIVO, f"cmd /c mkdir {PASTA_SERVIDOR}"]:
                self.r.comando_windows(c)
                arq = self.r.controle / self.digitado()[-1].rsplit("\\", 1)[1]
                linhas = arq.read_bytes().decode("ascii").split("\r\n")
                self.assertEqual(linhas, ["@echo off", c[len("cmd /c "):].replace("%", "%%"), ""])

    def test_comando_estranho_nao_roda(self):
        for ruim in ("del /q *.xml", "cmd /c echo ok\r\ndel x", "cmd /c echo ação> x.txt"):
            with self.subTest(ruim=ruim), self.assertRaises(Parada):
                self.r.comando_windows(ruim)
        self.r.s.teclas.assert_not_called()
        self.assertEqual(list(self.r.controle.glob("*.cmd")) if self.r.controle.exists() else [], [])

    def test_modo_digitar_digita_o_comando_inteiro(self):
        r = self.robo(self.cfg | {"transferencia": {"modo": "zip", "comandos": "digitar"}})
        r.comando_windows(self.ZIP)
        r.s.digitar.assert_called_once_with(self.ZIP)
        self.assertFalse(r.controle.exists() and any(r.controle.glob("*.cmd")))

    def test_sem_config_digita_como_antes(self):
        r = self.robo({k: v for k, v in self.cfg.items() if k != "transferencia"})
        self.assertEqual(r.modo_comandos(), "digitar")

    def test_ponte_continua_digitada(self):
        """A ponte confere a pasta em si: não pode depender de um arquivo nela."""
        self.assertFalse(self.r.ponte_ok())                  # ninguém respondeu
        self.assertEqual(self.digitado(), [robo.COMANDO_PONTE])
        self.assertFalse(any(self.r.controle.glob("*.cmd")))

    def test_conferencia_do_arquivo(self):
        self.r.controle.mkdir(parents=True)                  # o conectar cria
        def servidor(roda):
            def digitar(texto):
                if texto == robo.COMANDO_PONTE:
                    (self.r.controle / "ponte.txt").write_text("ok\r\n")
                elif roda and texto.endswith(".cmd"):
                    (self.r.controle / "arquivo-ok.txt").write_text("ok\r\n")
            return digitar
        self.r.s.digitar.side_effect = servidor(roda=True)
        self.assertTrue(self.r.ponte_ok())
        self.r.conferir_arquivo_comando()
        self.assertEqual(self.digitado()[1], "cmd /c \\\\tsclient\\levdata\\controle\\c0001.cmd")
        self.r.s.digitar.side_effect = servidor(roda=False)
        with self.assertRaisesRegex(Parada, "não rodou o arquivo"):
            self.r.conferir_arquivo_comando()

    def test_conectar_confere_o_arquivo(self):
        r = self.robo(self.cfg)
        r.args.anexar = False
        feitos = []
        r.ponte_ok = lambda: True
        r.conferir_arquivo_comando = lambda: feitos.append("arquivo")
        with mock.patch.object(robo.Sessao, "conectar", lambda *a, **k: mock.Mock()):
            r.esperar = lambda *a, **k: (SimpleNamespace(nome="desktop_dominio_contabil"), (0, 0))
            r.conectar()
        self.assertEqual(feitos, ["arquivo"])


class TestJanelaDoComando(unittest.TestCase):
    """15/12: a janela preta do comando ainda cobria o Domínio quando o robô foi clicar em saídas."""

    FOTO = Path(robo.PASTA) / "fotos" / "sessao" / "142900-console-barra.png"   # só a barra de tarefas

    def test_acha_o_icone_na_barra_e_nao_acha_sem_ele(self):
        from PIL import Image
        from remoto import carregar_refs, mascara, procurar_faixa
        if not self.FOTO.exists():
            self.skipTest("foto da barra (15/12) não está aqui")
        ref = carregar_refs()["console_barra"]
        img = Image.open(self.FOTO).convert("RGB")
        self.assertEqual(procurar_faixa(mascara(img), ref, *robo.FAIXA_BARRA), (648, 768))
        sem = img.copy()
        sem.paste(img.crop((700, 762, 760, 798)), (640, 762))        # tampa o ícone com barra vazia
        self.assertIsNone(procurar_faixa(mascara(sem), ref, *robo.FAIXA_BARRA))
        outro_lugar = Image.new("RGB", img.size, (128, 128, 128))
        outro_lugar.paste(img.crop((380, 760, 1280, 800)), (330, 760))  # menos programas abertos: mais à esquerda
        self.assertEqual(procurar_faixa(mascara(outro_lugar), ref, *robo.FAIXA_BARRA)[0], 598)

    def robo_simulado(self, fecha=True):
        cfg = {"dominio": {"pasta_servidor": PASTA_SERVIDOR}, "dados": {"pasta": Path(self.tmp.name)},
               "tempos": {"transferencia_s": 5, "exportacao_s": 5},
               "transferencia": {"modo": "zip", "comandos": "arquivo"}}
        args = SimpleNamespace(empresa="644", cnpj=EMP, de=date(2026, 11, 3), ate=date(2026, 11, 3),
                               execucao_id="t1", parar_antes_de=None, anexar=False)
        r = RoboSimulado(cfg, args, servidor={f"{chave(numero=1)}.xml": nota(numero=1, data="2026-11-03")})
        r.controle.mkdir(parents=True)
        r.s = mock.Mock()
        r.s.esperar_sumir.return_value = fecha
        return r

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(robo.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)

    def test_espera_a_janela_fechar_depois_de_cada_resposta(self):
        r = self.robo_simulado()
        r.transferir("entradas")
        self.assertEqual(len(r.comandos), 2)
        self.assertEqual(r.s.esperar_sumir.call_count, 2)            # depois do zip e depois do apagar
        ref, _, faixa = r.s.esperar_sumir.call_args.args
        self.assertEqual((ref.nome, faixa), ("console_barra", robo.FAIXA_BARRA))

    def test_janela_que_nao_fecha_para_antes_de_apagar(self):
        r = self.robo_simulado(fecha=False)
        with self.assertRaisesRegex(Parada, "não fechou"):
            r.transferir("entradas")
        self.assertFalse(any("del /q" in c for c in r.comandos))
        self.assertEqual(len(r.xmls()), 1)                          # nada apagado no servidor


class TestQuedaERetomada(unittest.TestCase):
    """Teste 7 da spec: sessão desconectada no meio. Parar e avisar (sem reconectar com senha),
    não apagar nada no servidor sem conferir, e conseguir retomar sem perder nota."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cfg = {"dominio": {"pasta_servidor": PASTA_SERVIDOR}, "dados": {"pasta": self.tmp},
                    "tempos": {"transferencia_s": 5, "exportacao_s": 5},
                    "transferencia": {"modo": "zip", "comandos": "arquivo"}}
        p = mock.patch.object(robo.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)
        self.notas = {f"{chave(numero=i)}.xml": nota(numero=i, data="2026-11-16") for i in range(1, 4)}

    def args(self, **kw):
        base = dict(empresas=[("644", EMP)], de=date(2026, 11, 16), ate=date(2026, 11, 16),
                    direcoes=["saidas", "canceladas"], execucao_id="t1", parar_antes_de=None,
                    anexar=False, sozinho=False, a_partir_de=None)
        return SimpleNamespace(**{**base, **kw})

    def robo(self, sabotar=None):
        r = RoboSimulado(self.cfg, self.args(), servidor=self.notas, sabotar=sabotar)
        r.controle.mkdir(parents=True)
        r.usar_empresa(("644", EMP))
        r.s = mock.Mock()
        r.s.viva.return_value = True
        r.s.esperar_sumir.return_value = True
        return r

    def test_espera_de_resposta_para_na_hora_se_a_conexao_cai(self):
        r = robo.Robo.__new__(robo.Robo)
        r.s = mock.Mock()
        r.s.viva.return_value = False
        with self.assertRaisesRegex(Parada, "conexão com o servidor caiu"):
            r.esperar_arquivo(self.tmp / "nunca.txt", 7200)

    def test_queda_no_meio_da_copia_nao_apaga_nada(self):
        r = self.robo(sabotar="queda")
        with self.assertRaisesRegex(Parada, "conexão com o servidor caiu"):
            r.transferir("saidas")
        self.assertFalse(any("del /q" in c for c in r.comandos))
        self.assertEqual(r.xmls(), self.notas)                     # tudo continua no servidor

    def test_retomada_sem_o_aviso_de_fim_transfere_de_novo(self):
        r = self.robo(sabotar="queda")
        with self.assertRaises(Parada):
            r.transferir("saidas")
        r.sabotar, r.s.viva.return_value = None, True               # reconectou
        r.retomar_transferencia("saidas")
        self.assertEqual(r.resultados["saidas"], 3)
        self.assertEqual(r.servidor, {})                            # agora sim apagou, depois de conferir
        guardados = sorted(p.name for p in r.pasta_empresa.glob("falha-*"))
        self.assertEqual([n.split("-", 2)[2] for n in guardados], ["saidas-lista.txt", "saidas.zip"])
        self.assertEqual([d for d, _ in r.lotes_trazidos()], ["saidas"])   # os guardados não entram
        r.posprocessar()
        self.assertEqual(r.resultados["saidas_lote"]["ok"], 3)

    def test_retomada_com_o_zip_completo_so_confere_e_apaga(self):
        r = self.robo()
        r.pasta_empresa.mkdir(parents=True)                         # (o transferir cria)
        r.trazer_zip("saidas")                                      # chegou tudo; caiu antes do apagar
        antes = len(r.comandos)
        r.retomar_transferencia("saidas")
        novos = r.comandos[antes:]
        self.assertEqual(len(novos), 1)
        self.assertIn("del /q", novos[0])                           # não compactou de novo
        self.assertEqual((r.resultados["saidas"], r.servidor), (3, {}))

    def test_retomada_depois_do_apagar_nao_perde_as_notas(self):
        r = self.robo()
        r.transferir("saidas")                                      # tudo feito; caiu antes de anotar
        r.resultados.clear()
        r.retomar_transferencia("saidas")
        self.assertEqual(r.resultados["saidas"], 3)                 # as notas estão no zip daqui
        self.assertTrue(any(p.name.endswith("-saidas-depois.txt") for p in r.pasta_empresa.glob("falha-*")))

    def test_rodar_retoma_a_primeira_direcao_sem_exportar(self):
        feitos = []

        class Gravando(robo.Robo):
            pass
        for nome in robo.PASSOS + ("transferir", "retomar_transferencia"):
            setattr(Gravando, nome, (lambda n: lambda self, *a: feitos.append(n + (f":{a[0]}" if a else "")))(nome))
        r = Gravando(self.cfg, self.args(anexar=True, a_partir_de="transferir"))
        with mock.patch.object(robo.Sessao, "anexar", lambda *a: mock.Mock()), \
                mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(r.rodar(), 0)
        self.assertEqual(feitos, ["retomar_transferencia:saidas", "exportar:canceladas", "transferir:canceladas",
                                  "restaurar_tela", "fechar_nfe", "fechar", "posprocessar"])

    def test_linha_de_comando_aceita_transferir(self):
        with mock.patch.object(robo.Robo, "rodar", lambda r: r.args):
            a = robo.main(["rodar", "--empresa", "644", "--cnpj", EMP, "--de", "2026-11-16", "--ate", "2026-11-16",
                           "--anexar", "--a-partir-de", "transferir", "--direcoes", "saidas,canceladas"])
        self.assertEqual((a.a_partir_de, a.direcoes), ("transferir", ["saidas", "canceladas"]))


EMP = "11222333000181"            # = EMPRESA de test_pos_processamento (CNPJ das notas de teste)
OUTRA = "55666777000188"          # CNPJ de uma 2ª empresa nos testes


class TestVariasEmpresas(unittest.TestCase):
    """Várias empresas na mesma sessão: cada uma na sua pasta, sem misturar notas."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cfg = {"dominio": {"pasta_servidor": PASTA_SERVIDOR}, "dados": {"pasta": self.tmp},
                    "tempos": {"transferencia_s": 5, "exportacao_s": 5}, "transferencia": {"modo": "zip"}}
        p = mock.patch.object(robo.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)

    def args(self, empresas, **kw):
        base = dict(empresas=empresas, de=date(2026, 11, 16), ate=date(2026, 11, 30), direcoes=["entradas"],
                    execucao_id="t1", parar_antes_de=None, anexar=False, sozinho=False, a_partir_de=None)
        return SimpleNamespace(**{**base, **kw})

    # ---------- linha de comando
    def lido(self, *extra):
        with mock.patch.object(robo.Robo, "rodar", lambda r: r.args):
            return robo.main(["rodar", *extra, "--de", "2026-11-16", "--ate", "2026-11-30"])

    def test_lista_de_empresas_com_cnpj(self):
        a = self.lido("--empresas", f"644:{EMP},15:{OUTRA},14")
        self.assertEqual(a.empresas, [("644", EMP), ("15", OUTRA), ("14", None)])

    def test_uma_empresa_continua_igual(self):
        self.assertEqual(self.lido("--empresa", "644", "--cnpj", EMP).empresas, [("644", EMP)])

    def test_listas_erradas_sao_recusadas(self):
        for extra in (["--empresas", f"644:{EMP},644:{OUTRA}"],            # repetida
                      ["--empresas", f"644:{EMP}", "--cnpj", EMP],         # CNPJ fora da lista
                      ["--empresas", "644:123"],                           # CNPJ curto
                      ["--empresas", f"64a:{EMP}"],                        # código com letra
                      ["--empresa", "644", "--empresas", f"15:{OUTRA}"]):  # as duas formas juntas
            with self.subTest(extra=extra), mock.patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit):
                    self.lido(*extra)

    # ---------- ordem dos passos
    def test_ordem_sessao_empresas_fechar_organizar(self):
        r = robo.Robo(self.cfg, self.args([("644", EMP), ("15", OUTRA)]))
        plano = [(p, e and e[0]) for p, e in r.plano()]
        por_empresa = [(p, "644") for p in robo.PASSOS_EMPRESA] + [(p, "15") for p in robo.PASSOS_EMPRESA]
        self.assertEqual(plano, [(p, None) for p in robo.PASSOS_ABRIR] + por_empresa
                         + [("fechar", None), ("posprocessar", "644"), ("posprocessar", "15")])

    def test_a_partir_de_vale_para_a_primeira_empresa(self):
        r = robo.Robo(self.cfg, self.args([("644", EMP), ("15", OUTRA)], a_partir_de="restaurar_tela"))
        plano = [(p, e and e[0]) for p, e in r.plano()]
        self.assertEqual(plano[:3], [("restaurar_tela", "644"), ("fechar_nfe", "644"), ("trocar_empresa", "15")])

    def robo_gravando(self, empresas, falhar=None):
        """Robô cujos passos só anotam (passo, empresa); falhar=(passo, empresa) para ali."""
        feitos = []

        class Gravando(robo.Robo):
            pass

        def passo(nome):
            def f(self, *a):
                feitos.append((nome + (f":{a[0]}" if a else ""), self.empresa))
                if falhar == (nome, self.empresa):
                    raise Parada("simulada")
                if nome == "conectar":
                    self.s = mock.Mock()
            return f
        for nome in robo.PASSOS + ("transferir",):
            setattr(Gravando, nome, passo(nome))
        return Gravando(self.cfg, self.args(empresas, direcoes=["entradas", "saidas"])), feitos

    def test_rodar_faz_cada_empresa_e_fecha_o_dominio_uma_vez(self):
        r, feitos = self.robo_gravando([("644", EMP), ("15", OUTRA)])
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(r.rodar(), 0)
        exportou = [(p, e) for p, e in feitos if p.startswith("exportar")]
        self.assertEqual(exportou, [("exportar:entradas", "644"), ("exportar:saidas", "644"),
                                    ("exportar:entradas", "15"), ("exportar:saidas", "15")])
        self.assertEqual([p for p, _ in feitos].count("fechar"), 1)
        self.assertLess(feitos.index(("fechar_nfe", "644")), feitos.index(("trocar_empresa", "15")))
        self.assertEqual(feitos[-2:], [("posprocessar", "644"), ("posprocessar", "15")])

    def test_parada_na_segunda_empresa_nao_segue_e_deixa_a_sessao_aberta(self):
        r, feitos = self.robo_gravando([("644", EMP), ("15", OUTRA), ("14", None)], falhar=("abrir_nfe", "15"))
        with mock.patch("sys.stdout", io.StringIO()) as saida:
            self.assertEqual(r.rodar(), 2)
        self.assertIn("PAREI (empresa 15)", saida.getvalue())
        self.assertEqual(feitos[-1], ("abrir_nfe", "15"))
        self.assertNotIn("fechar", [p for p, _ in feitos])
        r.s.desconectar.assert_not_called()

    def test_log_mostra_a_empresa_de_cada_passo(self):
        r, _ = self.robo_gravando([("644", EMP), ("15", OUTRA)])
        with mock.patch("sys.stdout", io.StringIO()):
            r.rodar()
        import json
        linhas = [json.loads(l) for l in (self.tmp / "logs-robo" / "robo.jsonl").read_text().splitlines()]
        empresa_de = {(l["passo"], l.get("empresa")) for l in linhas if l["status"] == "inicio"}
        self.assertIn(("login", "644,15"), empresa_de)
        self.assertIn(("exportar:entradas", "15"), empresa_de)
        self.assertIn(("fechar", "644,15"), empresa_de)

    # ---------- pastas separadas
    def test_duas_empresas_na_mesma_execucao_nao_se_misturam(self):
        r = RoboSimulado(self.cfg, self.args([("644", EMP), ("15", OUTRA)]))
        r.controle.mkdir(parents=True)
        notas_644 = {f"{chave(numero=i)}.xml": nota(numero=i, data="2026-11-20") for i in (1, 2, 3)}
        notas_15 = {f"{chave(OUTRA, numero=9)}.xml": nota(cnpj_emit=OUTRA, numero=9, data="2026-11-21")}
        r.usar_empresa(("644", EMP))
        r.servidor = dict(notas_644)
        r.transferir("entradas")
        r.usar_empresa(("15", OUTRA))
        r.servidor = dict(notas_15)          # o Domínio exportou as notas da 15 para a mesma pasta do robô
        r.transferir("entradas")
        self.assertEqual(r.por_empresa["644"]["entradas"], 3)
        self.assertEqual(r.por_empresa["15"]["entradas"], 1)
        with zipfile.ZipFile(r.compartilhada / "644" / "entradas.zip") as z:
            self.assertEqual(set(z.namelist()), set(notas_644))
        with zipfile.ZipFile(r.compartilhada / "15" / "entradas.zip") as z:
            self.assertEqual(set(z.namelist()), set(notas_15))
        with mock.patch("sys.stdout", io.StringIO()):
            for emp in (("644", EMP), ("15", OUTRA)):
                r.usar_empresa(emp)
                r.posprocessar()
        organizado = self.tmp / "processado" / "organizado"
        self.assertEqual(len(list((organizado / EMP).rglob("*.xml"))), 3)
        self.assertEqual(len(list((organizado / OUTRA).rglob("*.xml"))), 1)

    def test_notas_de_outra_empresa_nao_sao_organizadas(self):
        r = RoboSimulado(self.cfg, self.args([("15", OUTRA)]))
        r.controle.mkdir(parents=True)
        r.servidor = {f"{chave(numero=i)}.xml": nota(numero=i, data="2026-11-20") for i in (1, 2)}   # da 644
        r.transferir("entradas")
        with self.assertRaisesRegex(Parada, "nenhuma das 2 notas"):
            r.posprocessar()
        self.assertFalse((self.tmp / "processado").exists())

    def test_comandos_cabem_na_janela_executar_com_codigo_de_6_digitos(self):
        """Pasta real do config.toml + código grande + a direção de nome mais longo."""
        for modo, comandos in (("zip", "digitar"), ("arquivos", "digitar"), ("zip", "arquivo")):
            with self.subTest(modo=modo, comandos=comandos):
                cfg = {**self.cfg, "dominio": {"pasta_servidor": robo.carregar_config()["dominio"]["pasta_servidor"]},
                       "transferencia": {"modo": modo, "comandos": comandos},
                       "dados": {"pasta": self.tmp / f"{modo}-{comandos}"}}
                r = RoboSimulado(cfg, self.args([("123456", EMP)], execucao_id=f"t-{modo}-{comandos}"))
                r.controle.mkdir(parents=True)
                r.servidor = {f"{chave(numero=9)}_110111.xml": evento(chave(numero=9))}
                r.transferir("canceladas")          # RoboSimulado confere o tamanho de cada comando
                self.assertTrue(r.comandos)
                limite = robo.LIMITE_ARQUIVO if comandos == "arquivo" else robo.LIMITE_EXECUTAR
                self.assertLessEqual(max(map(len, r.comandos)), limite)


class TestAvisosAtrasados(unittest.TestCase):
    """O aviso do plano de energia chega uns 20-30 s depois do login (15/12)."""

    def robo(self, aviso_em=None):
        r = robo.Robo.__new__(robo.Robo)
        r.s = mock.Mock()
        r.clicar = mock.Mock()
        self.agora = [1000.0]
        estado = {"aviso": aviso_em}

        def esperar(nomes, timeout, erro):
            self.agora[0] += 3                          # cada olhada leva uns 3 s
            if estado["aviso"] is not None and self.agora[0] - 1000 >= estado["aviso"]:
                estado["aviso"] = None                  # aparece uma vez; o "Não" fecha
                return SimpleNamespace(nome="aviso_energia"), (0, 0)
            return SimpleNamespace(nome="dominio_menu"), (0, 0)
        r.esperar = esperar
        p = mock.patch.object(robo.time, "time", lambda: self.agora[0])
        p.start()
        self.addCleanup(p.stop)
        return r

    def test_aviso_que_chega_depois_e_respondido_com_nao(self):
        r = self.robo(aviso_em=25)
        r.tratar_avisos(180, minimo_s=45)
        r.clicar.assert_called_once_with("aviso_energia_nao", evitar=("aviso_energia_sim",))
        self.assertGreaterEqual(self.agora[0] - 1000, 45)

    def test_sem_aviso_espera_o_minimo(self):
        r = self.robo()
        r.tratar_avisos(180, minimo_s=45)
        r.clicar.assert_not_called()
        self.assertGreaterEqual(self.agora[0] - 1000, 45)

    def test_sem_minimo_volta_depois_de_duas_olhadas(self):
        r = self.robo()
        r.tratar_avisos(60)
        self.assertEqual(self.agora[0] - 1000, 6)

    def test_troca_de_empresa_trata_aviso_antes_de_digitar(self):
        r = self.robo(aviso_em=0)
        ordem = []
        r.clicar.side_effect = lambda nome, **kw: ordem.append(nome)
        r.referencia_empresa = mock.Mock(side_effect=Parada("parei depois dos avisos"))
        with self.assertRaisesRegex(Parada, "depois dos avisos"):
            r.trocar_empresa()
        self.assertEqual(ordem, ["aviso_energia_nao"])
        r.s.digitar.assert_not_called()


class TelaFoto:
    """Sessão falsa que mostra uma foto fixa: confere as referências com fotos reais."""

    def __init__(self, foto):
        from PIL import Image
        self.img = Image.open(foto)

    def imagem(self):
        return self.img

    def tirar_mouse(self):
        pass

    def teclas(self, *t):
        pass

    def ver(self, ref, tirar_mouse=True):
        from remoto import mascara, procurar
        return procurar(mascara(self.img), ref)


class TestCte(unittest.TestCase):
    """CT-e (16/12): a mesma conferência da NF-e, lotes com nome próprio e sem misturar as telas."""
    FOTOS = Path(__file__).resolve().parent.parent / "fotos/sessao"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cfg = {"dominio": {"pasta_servidor": PASTA_SERVIDOR}, "dados": {"pasta": self.tmp},
                    "tempos": {"transferencia_s": 5, "exportacao_s": 5},
                    "transferencia": {"modo": "zip", "comandos": "arquivo"}}
        p = mock.patch.object(robo.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)

    def args(self, **kw):
        base = dict(empresas=[("644", EMP)], de=date(2026, 11, 16), ate=date(2026, 11, 16),
                    direcoes=["entradas", "saidas", "canceladas"], documentos=["nfe", "cte"], execucao_id="t1",
                    parar_antes_de=None, anexar=False, sozinho=False, a_partir_de=None)
        return SimpleNamespace(**{**base, **kw})

    def robo(self, servidor=None, doc="nfe"):
        r = RoboSimulado(self.cfg, self.args(), servidor=servidor)
        r.controle.mkdir(parents=True)
        r.usar_empresa(("644", EMP))
        r.doc = doc
        r.s = mock.Mock()
        r.s.viva.return_value = True
        r.s.esperar_sumir.return_value = True
        return r

    def ctes(self, n=2, data="2026-11-16"):
        return {f"{chave_cte(numero=i)}-procCTe.xml": cte(numero=i, data=data) for i in range(1, n + 1)}

    def apagou(self, r):
        return any("del /q" in c for c in r.comandos)

    # ---------- transferir e conferir
    def test_lote_de_cte_tem_nome_proprio(self):
        r = self.robo(self.ctes(2), doc="cte")
        r.transferir("entradas")
        self.assertEqual(r.resultados, {"cte_entradas": 2})
        self.assertTrue((r.pasta_empresa / "cte_entradas.zip").exists())
        self.assertEqual(r.servidor, {})
        self.assertTrue(all("\\644\\cte_entradas" in c for c in r.comandos))

    def test_nfe_na_tela_de_cte_nao_apaga(self):
        r = self.robo({f"{chave(numero=1)}.xml": nota(numero=1, data="2026-11-16")}, doc="cte")
        with self.assertRaisesRegex(Parada, "é NF-e, mas veio da tela de CT-e.*NÃO apaguei"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))

    def test_cte_na_tela_de_nfe_nao_apaga(self):
        r = self.robo(self.ctes(1))
        with self.assertRaisesRegex(Parada, "é CT-e, mas veio da tela de NF-e.*NÃO apaguei"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))

    def test_cte_fora_do_periodo_nao_apaga(self):
        r = self.robo(self.ctes(1, data="2026-11-17"), doc="cte")
        with self.assertRaisesRegex(Parada, "cte_entradas: 1 nota.*fora do período"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))

    def test_cancelamentos_de_cte_de_outros_meses_sao_aceitos(self):
        ch = chave_cte(numero=9)
        r = self.robo({f"{ch}-procEventoCTe.xml": evento_cte(ch, autor=TERCEIRO, data="2026-10-02")}, doc="cte")
        r.transferir("canceladas")
        self.assertEqual(r.resultados["cte_canceladas"], 1)
        self.assertTrue(self.apagou(r))

    def test_queda_no_cte_e_retomada(self):
        r = self.robo(self.ctes(2), doc="cte")
        r.sabotar = "queda"
        with self.assertRaisesRegex(Parada, "conexão com o servidor caiu"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))
        r.sabotar, r.s.viva.return_value = None, True               # reconectou
        r.retomar_transferencia("entradas")
        self.assertEqual((r.resultados["cte_entradas"], r.servidor), (2, {}))
        guardados = sorted(p.name.split("-", 2)[2] for p in r.pasta_empresa.glob("falha-*"))
        self.assertEqual(guardados, ["cte_entradas-lista.txt", "cte_entradas.zip"])

    # ---------- organizar
    def test_organiza_nfe_e_cte_da_empresa(self):
        r = self.robo({f"{chave(numero=1)}.xml": nota(numero=1, data="2026-11-16")})
        r.transferir("saidas")                                      # tela de NF-e
        r.doc, r.servidor = "cte", self.ctes(2)
        r.transferir("entradas")                                    # tela de CT-e
        self.assertEqual([n for n, _ in r.lotes_trazidos()], ["saidas", "cte_entradas"])
        self.assertEqual(robo.notas_com_cnpj([p for _, p in r.lotes_trazidos()], EMP), (3, 3))
        with mock.patch("sys.stdout", io.StringIO()):
            r.posprocessar()
        self.assertEqual(r.resultados["saidas_lote"]["ok"], 1)
        self.assertEqual(r.resultados["cte_entradas_lote"]["por_direcao"]["ENTRADA"], 2)
        base = self.tmp / "processado" / "organizado" / EMP / "2026-11"
        self.assertEqual(len(list((base / "55" / "SAIDA").glob("*.xml"))), 1)
        self.assertEqual(len(list((base / "57" / "ENTRADA").glob("*.xml"))), 2)
        import json
        lote = r.resultados["cte_entradas_lote"]["lote_id"]
        m = json.loads((self.tmp / "processado" / "manifestos" / f"{lote}.json").read_text())
        self.assertEqual((m["fonte"], m["direcao_tela"]), ("Domínio Importação API CT-e", "entradas"))

    # ---------- ordem dos passos
    def test_plano_por_empresa_nfe_e_depois_cte(self):
        r = robo.Robo(self.cfg, self.args(empresas=[("644", EMP), ("15", OUTRA)]))
        plano = [(p, e and e[0]) for p, e in r.plano()]
        uma = ["trocar_empresa", *robo.PASSOS_DOC["nfe"], *robo.PASSOS_DOC["cte"]]
        self.assertEqual(plano, [(p, None) for p in robo.PASSOS_ABRIR] + [(p, "644") for p in uma]
                         + [(p, "15") for p in uma]
                         + [("fechar", None), ("posprocessar", "644"), ("posprocessar", "15")])

    def test_sem_documentos_continua_so_nfe(self):
        r = robo.Robo(self.cfg, self.args(documentos=None))
        self.assertNotIn("abrir_cte", [p for p, _ in r.plano()])

    def gravando(self, **kw):
        """Robô cujos passos só anotam (passo, tela da vez)."""
        feitos = []

        class Gravando(robo.Robo):
            pass

        def passo(nome):
            def f(self, *a):
                feitos.append((nome + (f":{a[0]}" if a else ""), self.doc))
                if nome == "conectar":
                    self.s = mock.Mock()
            return f
        for nome in robo.PASSOS + ("transferir", "retomar_transferencia"):
            setattr(Gravando, nome, passo(nome))
        return Gravando(self.cfg, self.args(**kw)), feitos

    def test_rodar_faz_cte_depois_da_nfe_e_cada_passo_sabe_a_tela(self):
        r, feitos = self.gravando(direcoes=["entradas"])
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(r.rodar(), 0)
        i = feitos.index(("abrir_nfe", "nfe"))
        self.assertEqual(feitos[i:i + 12], [
            ("abrir_nfe", "nfe"), ("preencher", "nfe"), ("exportar:entradas", "nfe"), ("transferir:entradas", "nfe"),
            ("restaurar_tela", "nfe"), ("fechar_nfe", "nfe"),
            ("abrir_cte", "cte"), ("preencher_cte", "cte"), ("exportar_cte:entradas", "cte"),
            ("transferir:entradas", "cte"), ("restaurar_tela_cte", "cte"), ("fechar_cte", "cte")])
        self.assertEqual(feitos[i + 12][0], "fechar")
        import json
        linhas = [json.loads(l) for l in (self.tmp / "logs-robo" / "robo.jsonl").read_text().splitlines()]
        passos = [l["passo"] for l in linhas if l["status"] == "inicio"]
        for nome in ("exportar:entradas", "transferir:entradas", "exportar_cte:entradas", "transferir_cte:entradas"):
            self.assertIn(nome, passos)

    def test_retomada_no_cte_sem_exportar_de_novo(self):
        r, feitos = self.gravando(direcoes=["saidas", "canceladas"], anexar=True, a_partir_de="transferir_cte")
        with mock.patch.object(robo.Sessao, "anexar", lambda *a: mock.Mock()), \
                mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(r.rodar(), 0)
        self.assertEqual(feitos[:5], [("retomar_transferencia:saidas", "cte"), ("exportar_cte:canceladas", "cte"),
                                      ("transferir:canceladas", "cte"), ("restaurar_tela_cte", "cte"),
                                      ("fechar_cte", "cte")])

    # ---------- linha de comando
    def lido(self, *extra):
        with mock.patch.object(robo.Robo, "rodar", lambda r: r.args):
            return robo.main(["rodar", "--empresa", "644", "--cnpj", EMP, "--de", "2026-11-16",
                              "--ate", "2026-11-16", *extra])

    def test_linha_de_comando(self):
        self.assertEqual(self.lido().documentos, ["nfe"])                       # padrão: como antes
        self.assertEqual(self.lido("--documentos", "nfe,cte").documentos, ["nfe", "cte"])
        a = self.lido("--documentos", "nfe,cte", "--anexar", "--a-partir-de", "transferir_cte",
                      "--direcoes", "saidas")
        self.assertEqual(a.a_partir_de, "transferir_cte")
        self.assertEqual(self.lido("--documentos", "cte", "--parar-antes-de", "exportar_cte:saidas").documentos,
                         ["cte"])
        for extra in (["--documentos", "nfcom"], ["--documentos", "nfe,nfe"], ["--documentos", ","],
                      ["--anexar", "--a-partir-de", "abrir_cte"],                  # CT-e fora de --documentos
                      ["--parar-antes-de", "transferir_cte:entradas"],
                      ["--documentos", "cte", "--parar-antes-de", "abrir_nfe"]):
            with self.subTest(extra=extra), mock.patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit):
                    self.lido(*extra)

    # ---------- fotos reais (16/12)
    def robo_na_foto(self, arq, doc="cte"):
        if not (self.FOTOS / arq).exists():
            self.skipTest(f"foto {arq} não está aqui")
        from remoto import carregar_refs
        r = robo.Robo.__new__(robo.Robo)
        r.refs, r.doc, r.s = carregar_refs(), doc, TelaFoto(self.FOTOS / arq)
        return r

    def test_opcao_marcada_nas_fotos_reais(self):
        for arq, esperado in (("103405-clicar-aqui.png", "entradas"), ("103622-clique-346-411.png", "saidas"),
                              ("103653-clique-346-433.png", "canceladas"), ("104528-clicar-aqui.png", "entradas")):
            with self.subTest(arq):
                self.assertEqual(self.robo_na_foto(arq).direcao_marcada(), esperado)

    def test_as_duas_telas_nao_se_confundem(self):
        for arq, doc, outro in (("103508-digitar.png", "cte", "nfe"), ("160229-digitar.png", "nfe", "cte")):
            r = self.robo_na_foto(arq, doc)
            with self.subTest(arq):
                for nome in ("janela", "radio_entradas", "radio_saidas", "radio_canceladas"):
                    self.assertIsNotNone(r.s.ver(r.r(f"{doc}_{nome}")), f"{doc}_{nome}")
                    self.assertIsNone(r.s.ver(r.r(f"{outro}_{nome}")), f"{outro}_{nome}")

    def abrir_na_foto(self, arq):
        r = self.robo_na_foto(arq, "nfe")
        r.achar_no_menu = lambda *a, **k: (0, 0)
        r.clicar_menu, r.esperar = mock.Mock(), mock.Mock()
        r.abrir_tela("cte")
        return r

    def test_abrir_cte_usa_o_item_do_cte_e_confere_a_janela(self):
        r = self.abrir_na_foto("103405-clicar-aqui.png")
        self.assertEqual(r.clicar_menu.call_args_list[-1].args[0], "menu_cte")
        self.assertEqual(r.esperar.call_args.args[0], ["cte_janela"])

    def test_abriu_a_janela_errada_para(self):
        with self.assertRaisesRegex(Parada, "não parece a de CT-e"):
            self.abrir_na_foto("160229-digitar.png")                   # abriu a de NF-e



class TestNfse(unittest.TestCase):
    """NFS-e (16/12, LevData 99): Padrão Nacional, lotes nfse_*, Tipo de Arquivo devolvido no fim."""
    FOTOS = TestCte.FOTOS
    setUp, args, robo, apagou = TestCte.setUp, TestCte.args, TestCte.robo, TestCte.apagou
    gravando, lido, robo_na_foto = TestCte.gravando, TestCte.lido, TestCte.robo_na_foto

    def nfses(self, n=2, data="2026-11-16", **kw):
        return {f"{chave_nfse(numero=i)}.xml": nfse(numero=i, toma=EMP, data=data, **kw) for i in range(1, n + 1)}

    # ---------- transferir e conferir
    def test_lote_de_nfse_tem_nome_proprio(self):
        r = self.robo(self.nfses(2), doc="nfse")
        r.transferir("entradas")
        self.assertEqual(r.resultados, {"nfse_entradas": 2})
        self.assertTrue((r.pasta_empresa / "nfse_entradas.zip").exists())
        self.assertEqual(r.servidor, {})
        self.assertTrue(all("\\644\\nfse_entradas" in c for c in r.comandos))

    def test_padrao_api_por_engano_nao_apaga(self):
        r = self.robo({"PZMTHBX3.xml": b'<CompNfse xmlns="http://www.abrasf.org.br/nfse.xsd"/>'}, doc="nfse")
        with self.assertRaisesRegex(Parada, "não abre.*NÃO apaguei"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))

    def test_nfse_na_tela_de_cte_nao_apaga(self):
        r = self.robo(self.nfses(1), doc="cte")
        with self.assertRaisesRegex(Parada, "é NFS-e, mas veio da tela de CT-e.*NÃO apaguei"):
            r.transferir("entradas")
        self.assertFalse(self.apagou(r))

    def test_periodo_vale_emissao_competencia_ou_processamento(self):
        r = self.robo(self.nfses(1, data="2026-11-15", compet="2026-11-16"), doc="nfse")
        r.transferir("entradas")                                    # competência no período: aceita
        self.assertEqual(r.resultados["nfse_entradas"], 1)
        r.comandos, r.servidor = [], self.nfses(1, data="2026-11-15", compet="2026-11-15", proc="2026-11-15")
        with self.assertRaisesRegex(Parada, "nfse_saidas: 1 nota.*fora do período"):
            r.transferir("saidas")                                  # nenhuma das três datas no período
        self.assertFalse(self.apagou(r))

    def test_nfse_com_raiz_desconhecida_para_sem_apagar(self):
        r = self.robo({"x.xml": b'<outra xmlns="http://www.sped.fazenda.gov.br/nfse"/>'}, doc="nfse")
        with self.assertRaisesRegex(Parada, "ainda sem amostra.*NÃO apaguei"):
            r.transferir("canceladas")
        self.assertFalse(self.apagou(r))

    def test_cancelamento_de_nfse_e_trazido_e_organizado_junto_da_nota(self):
        """1º cancelamento de NFS-e (644, 16/12): o robô parava; agora traz, apaga e guarda em EVENTOS."""
        r = self.robo(self.nfses(1), doc="nfse")
        r.transferir("entradas")
        r.comandos = []
        r.servidor = {f"{chave_nfse(numero=1)}-Canc.xml": evento_nfse(chave_nfse(numero=1))}
        r.transferir("canceladas")                                  # fora do período não importa no cancelamento
        self.assertTrue(self.apagou(r))
        self.assertEqual(r.resultados["nfse_canceladas"], 1)
        with mock.patch("sys.stdout", io.StringIO()):
            r.posprocessar()
        self.assertEqual(r.resultados["nfse_canceladas_lote"]["por_direcao"]["EVENTO"], 1)
        eventos = self.tmp / "processado" / "organizado" / EMP / "2026-11" / "NFSE" / "EVENTOS"
        self.assertEqual([p.name for p in eventos.glob("*.xml")], [f"{chave_nfse(numero=1)}_101101_1.xml"])

    def test_organiza_nfse_da_empresa(self):
        r = self.robo(self.nfses(2), doc="nfse")
        r.transferir("entradas")
        with mock.patch("sys.stdout", io.StringIO()):
            r.posprocessar()
        self.assertEqual(r.resultados["nfse_entradas_lote"]["por_direcao"]["ENTRADA"], 2)
        base = self.tmp / "processado" / "organizado" / EMP / "2026-11" / "NFSE" / "ENTRADA"
        self.assertEqual(len(list(base.glob("*.xml"))), 2)
        import json
        lote = r.resultados["nfse_entradas_lote"]["lote_id"]
        m = json.loads((self.tmp / "processado" / "manifestos" / f"{lote}.json").read_text())
        self.assertEqual((m["fonte"], m["direcao_tela"]), ("Domínio Importação API NFS-e", "entradas"))

    # ---------- ordem dos passos
    def test_plano_na_ordem_da_po(self):
        r = robo.Robo(self.cfg, self.args(documentos=["nfe", "nfse", "cte"]))
        plano = [p for p, e in r.plano() if e]
        self.assertEqual(plano[:16], ["trocar_empresa", *robo.PASSOS_DOC["nfe"], *robo.PASSOS_DOC["nfse"],
                                      *robo.PASSOS_DOC["cte"]])

    def test_rodar_nfse_e_cada_passo_sabe_a_tela(self):
        r, feitos = self.gravando(direcoes=["entradas"], documentos=["nfse"])
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(r.rodar(), 0)
        i = feitos.index(("abrir_nfse", "nfse"))
        self.assertEqual(feitos[i:i + 6], [
            ("abrir_nfse", "nfse"), ("preencher_nfse", "nfse"), ("exportar_nfse:entradas", "nfse"),
            ("transferir:entradas", "nfse"), ("restaurar_tela_nfse", "nfse"), ("fechar_nfse", "nfse")])
        import json
        linhas = [json.loads(l) for l in (self.tmp / "logs-robo" / "robo.jsonl").read_text().splitlines()]
        passos = [l["passo"] for l in linhas if l["status"] == "inicio"]
        self.assertIn("exportar_nfse:entradas", passos)
        self.assertIn("transferir_nfse:entradas", passos)

    def test_retomada_na_nfse_sem_exportar_de_novo(self):
        r, feitos = self.gravando(direcoes=["saidas", "canceladas"], documentos=["nfse"], anexar=True,
                                  a_partir_de="transferir_nfse")
        with mock.patch.object(robo.Sessao, "anexar", lambda *a: mock.Mock()), \
                mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(r.rodar(), 0)
        self.assertEqual(feitos[:3], [("retomar_transferencia:saidas", "nfse"), ("exportar_nfse:canceladas", "nfse"),
                                      ("transferir:canceladas", "nfse")])

    def test_linha_de_comando(self):
        self.assertEqual(self.lido("--documentos", "nfe,nfse,cte").documentos, ["nfe", "nfse", "cte"])
        a = self.lido("--documentos", "nfse", "--anexar", "--a-partir-de", "transferir_nfse", "--direcoes", "saidas")
        self.assertEqual(a.a_partir_de, "transferir_nfse")
        self.assertEqual(self.lido("--documentos", "nfse", "--parar-antes-de", "exportar_nfse:saidas").documentos,
                         ["nfse"])
        for extra in (["--parar-antes-de", "abrir_nfse"], ["--documentos", "nfe,cte", "--anexar",
                                                            "--a-partir-de", "transferir_nfse"]):
            with self.subTest(extra=extra), mock.patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit):
                    self.lido(*extra)

    # ---------- Tipo de Arquivo: marca o Nacional e devolve o que estava
    def test_preencher_marca_padrao_nacional_e_clica_no_comeco_das_datas(self):
        r = self.robo(doc="nfse")
        m = mock.Mock()
        r.lembrar_tela, r.escolher_notas, r.esperar = mock.Mock(), mock.Mock(), mock.Mock()
        r.marcar_tipo, r.marcar_direcao, r.clicar_alvo, r.s = m.marcar_tipo, m.marcar_direcao, m.clicar_alvo, m.s
        r.preencher_nfse()
        self.assertEqual(m.mock_calls, [
            mock.call.marcar_tipo("nacional"), mock.call.marcar_direcao("entradas"),
            mock.call.clicar_alvo("nfse_janela", "data_inicial"), mock.call.s.teclas("Home"),
            mock.call.s.digitar("16112026"),
            mock.call.clicar_alvo("nfse_final", "campo"), mock.call.s.teclas("Home"), mock.call.s.digitar("16112026"),
            mock.call.clicar_alvo("nfse_caminho", "campo"), mock.call.s.teclas("Home", "shift+End"),
            mock.call.s.digitar(PASTA_SERVIDOR)])
        r.escolher_notas.assert_called_once_with("todas")

    def tela_falsa(self, **estado):
        """Robô de NFS-e com a janela num estado em memória (o que as fotos diriam)."""
        r = self.robo(doc="nfse")
        tela = {"notas": "todas", "direcao": "entradas", "caminho_vazio": True, "tipo": "api", **estado}
        r.notas_atual = lambda: tela["notas"]
        r.direcao_marcada = lambda: tela["direcao"]
        r.caminho_vazio = lambda: tela["caminho_vazio"]
        r.tipo_marcado = lambda: tela["tipo"]
        r.marcar_tipo = lambda t: tela.update(tipo=t)
        r.marcar_direcao = lambda d: tela.update(direcao=d)
        r.esperar, r.clicar_alvo = mock.Mock(), mock.Mock()
        return r, tela

    def test_lembra_e_devolve_o_tipo_de_arquivo(self):
        import json
        r, tela = self.tela_falsa(direcao="canceladas")
        r.lembrar_tela()
        self.assertEqual(json.loads(r.arq_tela.read_text()),
                         {"notas": "todas", "direcao": "canceladas", "caminho_vazio": True, "tipo": "api"})
        self.assertEqual(r.arq_tela.name, "tela_nfse_original-644.json")
        tela.update(tipo="nacional", direcao="saidas")              # o que o robô usou
        r.restaurar("nfse")
        self.assertEqual((tela["tipo"], tela["direcao"]), ("api", "canceladas"))

    def test_sem_ler_o_tipo_nao_mexe_na_janela(self):
        r, _ = self.tela_falsa(tipo=None)
        with self.assertRaisesRegex(Parada, "Tipo de Arquivo.*não mexi"):
            r.lembrar_tela()
        self.assertFalse(r.arq_tela.exists())

    def test_tipo_que_nao_volta_para(self):
        r, tela = self.tela_falsa()
        r.lembrar_tela()
        tela["tipo"] = "nacional"
        r.marcar_tipo = lambda t: None                              # o clique não pegou
        with self.assertRaisesRegex(Parada, "não voltou como estava: tipo"):
            r.restaurar("nfse")

    def test_exportar_confere_o_padrao_nacional_antes(self):
        r, tela = self.tela_falsa()
        r.clicar = mock.Mock()
        with self.assertRaisesRegex(Parada, "Tipo de Arquivo.*não exportei"):
            r.exportar_nfse("entradas")                             # ainda em Padrão API
        r.clicar.assert_not_called()
        tela["tipo"] = "nacional"
        r.aguardar_fim_exportacao = lambda: "ok"
        r.exportar_nfse("entradas")
        r.clicar.assert_called_once_with("nfse_exportar", evitar=("nfse_importar", "nfse_fechar"))

    # ---------- fotos reais (16/12, LevData 99)
    def test_opcoes_marcadas_nas_fotos_reais(self):
        for arq, tipo, direcao in (("160303-clicar-aqui.png", "api", "entradas"),
                                   ("160350-clicar-aqui.png", "nacional", "entradas"),
                                   ("160551-clicar-aqui.png", "nacional", "saidas"),
                                   ("160639-clicar-aqui.png", "nacional", "canceladas")):
            with self.subTest(arq):
                r = self.robo_na_foto(arq, "nfse")
                self.assertEqual((r.tipo_marcado(), r.direcao_marcada()), (tipo, direcao))

    def test_campo_notas_nas_fotos_reais(self):
        for arq, esperado in (("160303-clicar-aqui.png", "todas"), ("160335-clicar-aqui.png", "todas"),
                              ("160320-clicar-aqui.png", None)):
            with self.subTest(arq):
                self.assertEqual(self.robo_na_foto(arq, "nfse").notas_atual(), esperado)

    def test_as_tres_telas_nao_se_confundem(self):
        opcoes = ("radio_entradas", "radio_saidas", "radio_canceladas")
        r = self.robo_na_foto("160303-clicar-aqui.png", "nfse")
        for nome in opcoes + ("tipo_api", "tipo_nacional", "janela"):
            self.assertIsNotNone(r.s.ver(r.r(f"nfse_{nome}")), nome)
        for outro in ("nfe", "cte"):
            for nome in opcoes:
                self.assertIsNone(r.s.ver(r.r(f"{outro}_{nome}")), f"{outro}_{nome}")
        for arq in ("103508-digitar.png", "160229-digitar.png"):              # CT-e e NF-e
            r = self.robo_na_foto(arq, "cte")
            for nome in opcoes + ("tipo_api", "tipo_nacional"):
                with self.subTest(arq=arq, nome=nome):
                    self.assertIsNone(r.s.ver(r.r(f"nfse_{nome}")))

    def abrir_na_foto(self, arq):
        r = self.robo_na_foto(arq, "nfe")
        r.achar_no_menu = lambda *a, **k: (0, 0)
        r.clicar_menu, r.esperar = mock.Mock(), mock.Mock()
        r.abrir_tela("nfse")
        return r

    def test_abrir_nfse_usa_o_item_da_nfse_e_confere_a_janela(self):
        r = self.abrir_na_foto("160303-clicar-aqui.png")
        self.assertEqual(r.clicar_menu.call_args_list[-1].args[0], "menu_nfse")
        self.assertEqual(r.esperar.call_args.args[0], ["nfse_janela"])

    def test_abriu_a_de_cte_no_lugar_da_nfse_para(self):
        with self.assertRaisesRegex(Parada, "não parece a de NFS-e"):
            self.abrir_na_foto("103405-clicar-aqui.png")               # mesma moldura, outras opções


if __name__ == "__main__":
    unittest.main()
