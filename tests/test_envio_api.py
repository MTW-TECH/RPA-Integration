"""Testes do envio para a API do Lev Notas (envio_api) e do passo "enviar" do robô.
XMLs inventados (nenhum dado de cliente), API e Cognito falsos: nada sai desta máquina."""
import base64
import contextlib
import hashlib
import hmac
import io
import json
import secrets
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import envio_api as ea  # noqa: E402
import pos_processamento as pp  # noqa: E402
import robo  # noqa: E402
from test_pos_processamento import (  # noqa: E402
    EMPRESA, TERCEIRO, chave, chave_cte, chave_nfse, cte, cte_os, evento, evento_cte, evento_nfse, nfse, nota)

CNPJ = EMPRESA


# ------------------------------------------------------------------ apoio

class Corpo(io.BytesIO):
    """Resposta do urlopen falso (serve de context manager, tem .status e .read())."""

    def __init__(self, dados: bytes, status=200):
        super().__init__(dados)
        self.status = status


def jwt(exp: float) -> str:
    def parte(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{parte({'alg': 'none'})}.{parte({'exp': exp, 'cognito:username': 'u-1'})}.assinatura"


class ApiFalsa:
    """Responde conforme a lista do teste; guarda a ordem das chamadas."""

    def __init__(self, notas=None, cancelamentos=None, por_chave=None, ctes=None, nfses=None):
        self.notas = list(notas or [])
        self.cancelamentos = list(cancelamentos or [])
        self.ctes = list(ctes or [])
        self.nfses = list(nfses or [])
        self.por_chave = dict(por_chave or {})       # resposta da nota pela chave (a ordem entre notas não importa)
        self.chamadas = []

    def _proxima(self, fila, padrao):
        r = fila.pop(0) if fila else padrao
        if isinstance(r, Exception):
            raise r
        return r

    def enviar_nota(self, xml, direcao, cnpj):
        ch = pp.validar(xml).chave
        self.chamadas.append(("nota", direcao, ch, cnpj))
        if ch in self.por_chave:
            return self._proxima([self.por_chave.pop(ch)], None)
        return self._proxima(self.notas, ea.Resultado("enviada", 200, "ok"))

    def enviar_cancelamento(self, xml, cnpj):
        self.chamadas.append(("cancelamento", "CANCELAMENTO", pp.validar(xml).chave, cnpj))
        return self._proxima(self.cancelamentos, ea.Resultado("cancelada", 200, "ok"))

    def enviar_cte(self, xml):
        d = pp.validar(xml)
        assert d.tipo == "CTE", "só CT-e pode ir para a rota de CT-e"
        self.chamadas.append(("cte", "CTE", d.chave, None))
        return self._proxima(self.ctes, ea.Resultado("enviada", 200, "ok"))

    def enviar_nfse(self, xml, chave):
        d = pp.validar(xml)
        assert d.tipo == "NFSE" and d.chave == chave, "só NFS-e pode ir para a rota de NFS-e"
        self.chamadas.append(("nfse", "NFSE", d.chave, None))
        return self._proxima(self.nfses, ea.Resultado("enviada", 200, "ok"))


class ComSaida(unittest.TestCase):
    """Pasta de saída com um lote organizado: 1 saída, 1 entrada e o cancelamento da saída."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.saida = Path(tmp.name) / "processado"
        self.saida_ch = chave(numero=1)
        self.entrada_ch = chave(cnpj_emit=TERCEIRO, numero=2)
        self.lote({"saida.xml": nota(numero=1),
                   "entrada.xml": nota(cnpj_emit=TERCEIRO, dest=EMPRESA, numero=2),
                   "cancelamento.xml": evento(self.saida_ch)})

    def lote(self, arquivos, contagem=None):
        pasta = self.saida.parent / f"lote{len(list(self.saida.parent.glob('lote*')))}"
        pasta.mkdir(parents=True)
        for nome, conteudo in arquivos.items():
            (pasta / nome).write_bytes(conteudo)
        return pp.processar_lote(pasta, CNPJ, "2026-11", self.saida, contagem_catalogo=contagem)

    def enviar(self, api, **kw):
        return ea.enviar(self.saida, CNPJ, api, **kw)


# ------------------------------------------------------------------ respostas da API

class TestRespostas(unittest.TestCase):
    def nota(self, http, corpo):
        return ea.ler_resposta_nota(http, json.dumps(corpo) if isinstance(corpo, dict) else corpo)

    def test_upload_nota_responde_200_ate_no_erro(self):
        self.assertEqual(self.nota(200, {"message": "Upload da nota realizado com sucesso!", "status": 200}).situacao,
                         "enviada")
        self.assertEqual(self.nota(200, {"message": "NF-e já existe na base de dados: 3526...", "status": 400})
                         .situacao, "ja_existia")
        self.assertEqual(self.nota(200, {"message": "Erro ao efetuar upload Nota Xml Inválido", "status": 400})
                         .situacao, "recusada")
        self.assertEqual(self.nota(200, {"message": "Falha no upload da nota! :timeout", "status": 400})
                         .situacao, "erro")
        self.assertEqual(self.nota(200, {"message": "boom", "status": 500}).situacao, "erro")

    def test_http_de_erro(self):
        self.assertEqual(self.nota(502, "Bad Gateway").situacao, "erro")
        self.assertEqual(self.nota(0, "sem resposta da API (URLError)").situacao, "erro")
        self.assertEqual(self.nota(400, {"erro": "String base64 inválida"}).situacao, "recusada")
        for http in (401, 403):
            with self.subTest(http=http), self.assertRaises(ea.ErroFatal):
                self.nota(http, {"message": "Usuário sem acesso ao CNPJ"})

    def test_upload_cancelamento(self):
        def canc(http, corpo):
            return ea.ler_resposta_cancelamento(http, json.dumps(corpo))
        self.assertEqual(canc(200, {"status": "CANCELADA", "mensagem": "NF-e marcada como cancelada."}).situacao,
                         "cancelada")
        self.assertEqual(canc(200, {"status": "NAO_ENCONTRADA"}).situacao, "nao_encontrada")
        self.assertEqual(canc(400, {"message": "Cancelamento sem registro da SEFAZ (cStat 573)"}).situacao,
                         "recusada")
        self.assertEqual(canc(502, {"message": "Erro no NotaAvulsa ao aplicar o cancelamento"}).situacao, "erro")
        with self.assertRaises(ea.RotaInexistente):
            canc(404, {"message": "Not Found"})
        with self.assertRaises(ea.ErroFatal):
            canc(403, {"message": "Usuário sem acesso ao CNPJ"})

    def test_upload_cte(self):
        def r(http, corpo):
            return ea.ler_resposta_cte(http, json.dumps(corpo) if isinstance(corpo, dict) else corpo).situacao
        self.assertEqual(r(200, {"message": "Upload do CTe realizado com sucesso!", "data": {}}), "enviada")
        # o NotaAvulsa responde em texto; o MakethePrice devolve {"message": <texto>} com o mesmo 400
        self.assertEqual(r(400, {"message": "CT-e já existe na base de dados: 4126... - Empresa: 1122"}), "ja_existia")
        self.assertEqual(r(400, {"message": "CT-e jÃ¡ existe na base de dados: 4126..."}), "ja_existia")
        self.assertEqual(r(400, {"message": "Erro CTe: HTTPConnectionPool(...): Max retries exceeded"}), "erro")
        self.assertEqual(r(400, {"message": "Empresa emitente( 1 ) e destinataria ( None ) não cadastradas"}),
                         "recusada")
        self.assertEqual(r(400, {"message": "Erro ao efetuar upload Cte null"}), "recusada")
        self.assertEqual(r(400, {"erro": "Base64 inválido"}), "recusada")
        self.assertEqual(r(502, "Bad Gateway"), "erro")
        self.assertEqual(r(0, "sem resposta da API (URLError)"), "erro")
        with self.assertRaises(ea.RotaInexistente):
            r(404, {"message": "Not Found"})
        for http in (401, 403):
            with self.subTest(http=http), self.assertRaises(ea.ErroFatal):
                r(http, {"message": "Usuário sem acesso ao CNPJ"})

    def test_upload_nfse(self):
        ch = chave_nfse()

        def ok(status, tipo="ENTRADA", chave=ch, espelho=None):
            item = {"id": 1, "chave": chave, "numero": "7", "tipoNota": tipo, "status": status, "mensagem": "x"}
            notas = [item] + ([{"id": 2, "chave": f"{ch}_SAIDA", "tipoNota": "SAIDA", "status": espelho,
                                "mensagem": "NFS-e (nota espelho) capturada com sucesso."}] if espelho else [])
            return json.dumps({"message": "Upload da NFSe realizado com sucesso!",
                               "data": {"totalProcessadas": len(notas), "notas": notas}})

        def r(http, corpo):
            return ea.ler_resposta_nfse(http, corpo if isinstance(corpo, str) else json.dumps(corpo), ch).situacao
        self.assertEqual(r(200, ok("CAPTURADA")), "enviada")
        self.assertEqual(r(200, ok("JA_EXISTENTE")), "ja_existia")
        # como veio em dev (16/12): a chave com o tipo no fim e a nota espelho do prestador (Make the Way)
        self.assertEqual(r(200, ok("CAPTURADA", chave=f"{ch}_ENTRADA", espelho="CAPTURADA")), "enviada")
        self.assertEqual(r(200, ok("JA_EXISTENTE", chave=f"{ch}_ENTRADA", espelho="JA_EXISTENTE")), "ja_existia")
        self.assertEqual(r(200, ok("CAPTURADA", chave=f"{ch}9_ENTRADA")), "erro")      # outra chave
        self.assertEqual(r(200, ok("CAPTURADA", chave="999")), "erro")          # não veio a chave enviada
        self.assertEqual(r(200, ok("OUTRA")), "erro")
        with self.assertRaises(ea.NfseEmOutraEmpresa) as e:                  # gravou no prestador
            r(200, ok("CAPTURADA", tipo="SAIDA"))
        self.assertEqual(e.exception.resultado.situacao, "enviada")
        self.assertEqual(r(400, {"message": "Erro NFSe Nacional: HTTPConnectionPool(...)"}), "erro")
        self.assertEqual(r(400, {"message": "Erro ao efetuar upload Nota Empresa não cadastrada para o CNPJ: null"}),
                         "recusada")
        self.assertEqual(r(400, {"message": "Não é NFSe Nacional"}), "recusada")
        self.assertEqual(r(500, {"message": "Internal Server Error"}), "erro")
        self.assertEqual(r(0, "sem resposta da API (URLError)"), "erro")
        with self.assertRaises(ea.RotaInexistente):
            r(404, {"message": "Not Found"})
        for http in (401, 403):
            with self.subTest(http=http), self.assertRaises(ea.ErroFatal):
                r(http, {"message": "Usuário sem acesso ao CNPJ"})


# ------------------------------------------------------------------ o que enviar e em que ordem

class TestEnviar(ComSaida):
    def test_notas_primeiro_e_depois_o_cancelamento(self):
        api = ApiFalsa()
        r = self.enviar(api)
        self.assertEqual(sorted(c[:2] for c in api.chamadas[:2]), [("nota", "ENTRADA"), ("nota", "SAIDA")])
        self.assertEqual(api.chamadas[2][:2], ("cancelamento", "CANCELAMENTO"))
        self.assertTrue(all(c[3] == CNPJ for c in api.chamadas))
        self.assertEqual((r["enviada"], r["cancelada"]), (2, 1))

    def test_reexecutar_nao_reenvia(self):
        self.enviar(ApiFalsa())
        api = ApiFalsa()
        r = self.enviar(api)
        self.assertEqual((api.chamadas, r["pendentes"]), ([], 0))

    def test_ja_existia_e_recusada_nao_voltam_erro_volta(self):
        self.enviar(ApiFalsa(por_chave={self.saida_ch: ea.Resultado("ja_existia", 200, "já existe"),
                                        self.entrada_ch: ea.Resultado("erro", 0, "sem resposta")}))
        api = ApiFalsa()
        self.enviar(api)
        self.assertEqual([c[:3] for c in api.chamadas], [("nota", "ENTRADA", self.entrada_ch)])

    def test_limite_de_chamadas(self):
        api = ApiFalsa()
        r = self.enviar(api, limite=1)
        self.assertEqual((len(api.chamadas), r["ficaram_para_depois"]), (1, 2))
        api2 = ApiFalsa()
        self.enviar(api2)
        self.assertEqual([c[0] for c in api2.chamadas], ["nota", "cancelamento"])

    def test_amostra_por_chave_leva_nota_e_cancelamento_juntos(self):
        api = ApiFalsa()
        r = self.enviar(api, chaves={self.saida_ch})
        self.assertEqual([c[:3] for c in api.chamadas],
                         [("nota", "SAIDA", self.saida_ch), ("cancelamento", "CANCELAMENTO", self.saida_ch)])
        self.assertEqual(r["pendentes"], 2)
        api2 = ApiFalsa()                               # sem amostra: só falta a entrada
        self.enviar(api2)
        self.assertEqual([c[:3] for c in api2.chamadas], [("nota", "ENTRADA", self.entrada_ch)])

    def test_cte_vai_por_ultimo_e_o_cancelamento_de_cte_nao(self):
        """O cancelamento de CT-e também é 110111: não pode cair na rota de cancelamento de NF-e."""
        m = self.lote_cte({"cte.xml": cte(), "canc.xml": evento_cte(chave_cte(), autor=TERCEIRO)})
        self.assertEqual(m["resumo"]["ok"], 2)
        api = ApiFalsa()
        r = self.enviar(api)
        self.assertEqual([c[0] for c in api.chamadas], ["nota", "nota", "cancelamento", "cte"])
        self.assertEqual(api.chamadas[-1][2], chave_cte())
        self.assertEqual(sum(1 for c in api.chamadas if c[2] == chave_cte()), 1)
        self.assertEqual((r["pendentes"], r["enviada"], r["cancelada"]), (4, 3, 1))
        api2 = ApiFalsa()                               # reexecutar não reenvia o CT-e
        self.assertEqual((self.enviar(api2)["pendentes"], api2.chamadas), (0, []))

    def lote_nfse(self, arquivos):
        pasta = self.saida.parent / f"nfse_entradas{len(list(self.saida.parent.glob('nfse_entradas*')))}"
        pasta.mkdir()
        for nome, conteudo in arquivos.items():
            (pasta / nome).write_bytes(conteudo)
        return pp.processar_lote(pasta, CNPJ, "2026-11", self.saida, documento="nfse")

    def test_nfse_cancelada_fica_e_o_cancelamento_nao_vai(self):
        """A API ainda não recebe o cancelamento de NFS-e: a nota cancelada entraria como autorizada."""
        self.lote_nfse({"tomada.xml": nfse(numero=1), "cancelada.xml": nfse(numero=2),
                        "canc.xml": evento_nfse(chave_nfse(numero=2))})
        self.assertEqual(self.enviar(None, simular=True),
                         {"simulado": True, "pendentes": 5, "saida": 1, "entrada": 1, "cancelamento": 1, "nfse": 1,
                          "nfse_cancelada": 1})
        api = ApiFalsa()
        r = self.enviar(api)
        self.assertEqual([c[0] for c in api.chamadas], ["nota", "nota", "cancelamento", "nfse"])
        self.assertEqual(api.chamadas[-1][2], chave_nfse(numero=1))
        self.assertEqual(r["nfse_cancelada"], 1)
        api2 = ApiFalsa()                       # não registra: continua segurada nas próximas
        self.assertEqual((self.enviar(api2)["nfse_cancelada"], api2.chamadas), (1, []))

    def test_cancelamento_que_chega_depois_segura_a_nfse(self):
        self.lote_nfse({"tomada.xml": nfse(numero=1)})
        self.lote_nfse({"canc.xml": evento_nfse(chave_nfse(numero=1))})
        api = ApiFalsa()
        r = self.enviar(api)
        self.assertNotIn("nfse", [c[0] for c in api.chamadas])
        self.assertEqual(r["nfse_cancelada"], 1)

    def test_nfse_de_entrada_vai_por_ultimo_e_a_de_saida_fica(self):
        m = self.lote_nfse({"tomada.xml": nfse(numero=1), "prestada.xml": nfse(prest=EMPRESA, toma=TERCEIRO, numero=2)})
        self.assertEqual(m["resumo"]["por_direcao"], {"ENTRADA": 1, "SAIDA": 1, "EVENTO": 0})
        self.assertEqual(self.enviar(None, simular=True),
                         {"simulado": True, "pendentes": 5, "saida": 1, "entrada": 1, "cancelamento": 1,
                          "nfse": 1, "nfse_empresa_e_prestadora": 1})
        api = ApiFalsa()
        r = self.enviar(api)
        self.assertEqual([c[0] for c in api.chamadas], ["nota", "nota", "cancelamento", "nfse"])
        self.assertEqual(api.chamadas[-1][2], chave_nfse(numero=1))
        self.assertEqual((r["enviada"], r["nfse_empresa_e_prestadora"]), (3, 1))
        api2 = ApiFalsa()                               # reexecutar: a de entrada não vai de novo; a de saída
        r2 = self.enviar(api2)                          # continua esperando (não foi registrada)
        self.assertEqual((api2.chamadas, r2["nfse_empresa_e_prestadora"]), ([], 1))

    def test_nfse_gravada_no_prestador_para_as_outras_nfse(self):
        self.lote_nfse({"a.xml": nfse(numero=1), "b.xml": nfse(numero=2)})
        outra = ea.NfseEmOutraEmpresa("gravou como SAIDA", ea.Resultado("enviada", 200, "x"))
        api = ApiFalsa(nfses=[outra])
        r = self.enviar(api)
        self.assertEqual([c[0] for c in api.chamadas].count("nfse"), 1)   # a 2ª nem foi tentada
        self.assertIn("SAIDA", r["nfse_paradas"])
        self.assertEqual(r["ficaram_para_depois"], 1)
        self.assertNotIn("parado", r)                                   # as NF-e seguiram
        self.assertEqual(self.enviar(ApiFalsa(), simular=True)["pendentes"], 1)  # a 1ª ficou registrada

    def test_rota_de_nfse_inexistente_para_so_as_nfse(self):
        self.lote_nfse({"a.xml": nfse(numero=1)})
        api = ApiFalsa(nfses=[ea.RotaInexistente("sem rota de NFS-e")])
        r = self.enviar(api)
        self.assertEqual((r["enviada"], r["nfse_paradas"]), (2, "sem rota de NFS-e"))

    def test_cte_em_que_a_empresa_nao_e_remetente_fica(self):
        """A rota escolhe a empresa pelo remetente: com outro remetente o CT-e iria para outra empresa.
        CT-e OS (67) também fica: a rota não lê."""
        m = self.lote_cte({"toma.xml": cte(rem=TERCEIRO, toma4=EMPRESA, numero=7),
                           "os.xml": cte_os(numero=8)})
        self.assertEqual(m["resumo"]["ok"], 2)
        self.assertEqual(self.enviar(None, simular=True),
                         {"simulado": True, "pendentes": 4, "saida": 1, "entrada": 1, "cancelamento": 1,
                          "cte_empresa_nao_e_remetente": 1})
        api = ApiFalsa()
        r = self.enviar(api)
        self.assertNotIn("cte", [c[0] for c in api.chamadas])
        self.assertEqual(r["cte_empresa_nao_e_remetente"], 1)
        r2 = self.enviar(ApiFalsa())                    # não foi marcado: volta a ser avaliado depois
        self.assertEqual((r2["pendentes"], r2["cte_empresa_nao_e_remetente"]), (1, 1))

    def test_cte_so_depois_que_a_api_aceitou_uma_nfe_da_empresa(self):
        """Sem a empresa cadastrada no Lev Notas, a rota de CT-e cairia no destinatário."""
        self.lote_cte({"cte.xml": cte()})
        recusada = ea.Resultado("recusada", 200, "Empresa não cadastrada para o CNPJ")
        api = ApiFalsa(notas=[recusada, recusada])
        r = self.enviar(api)
        self.assertEqual([c[0] for c in api.chamadas], ["nota", "nota", "cancelamento"])
        self.assertEqual(r["cte_empresa_nao_confirmada"], 1)
        self.lote({"n3.xml": nota(numero=3)})            # nova NF-e aceita: a empresa está cadastrada
        api2 = ApiFalsa()
        self.enviar(api2)
        self.assertEqual([c[0] for c in api2.chamadas], ["nota", "cte"])

    def test_rota_de_cte_inexistente_para_so_os_cte(self):
        self.lote_cte({"a.xml": cte(numero=1), "b.xml": cte(numero=2)})
        api = ApiFalsa(ctes=[ea.RotaInexistente("a API não tem a rota de CT-e (upload-cte)")])
        r = self.enviar(api)
        self.assertEqual((r["enviada"], r["cancelada"], r["ficaram_para_depois"]), (2, 1, 2))
        self.assertIn("cte_parados", r)
        self.assertNotIn("parado", r)
        self.assertEqual([c[0] for c in api.chamadas].count("cte"), 1)

    def lote_cte(self, arquivos):
        pasta = self.saida.parent / f"cte_entradas{len(list(self.saida.parent.glob('cte_entradas*')))}"
        pasta.mkdir()
        for nome, conteudo in arquivos.items():
            (pasta / nome).write_bytes(conteudo)
        return pp.processar_lote(pasta, CNPJ, "2026-11", self.saida, documento="cte")

    def test_simular_nao_chama_a_api(self):
        r = self.enviar(None, simular=True)
        self.assertEqual(r, {"simulado": True, "pendentes": 3, "saida": 1, "entrada": 1, "cancelamento": 1})

    def test_cancelamento_sem_a_nota_na_base_espera_a_nota(self):
        # a saída foi recusada (não está no Lev Notas) e o cancelamento voltou NAO_ENCONTRADA
        self.enviar(ApiFalsa(por_chave={self.saida_ch: ea.Resultado("recusada", 200, "Xml Inválido")},
                             cancelamentos=[ea.Resultado("nao_encontrada", 200, "não encontrada")]))
        api = ApiFalsa()
        r = self.enviar(api)
        self.assertEqual((api.chamadas, r["aguardando_a_nota"]), ([], 1))

    def test_cancelamento_nao_encontrado_volta_quando_a_nota_foi_entregue(self):
        self.enviar(ApiFalsa(cancelamentos=[ea.Resultado("nao_encontrada", 200, "não encontrada")]))
        api = ApiFalsa()
        r = self.enviar(api)
        self.assertEqual([c[0] for c in api.chamadas], ["cancelamento"])
        self.assertEqual(r["cancelada"], 1)

    def test_rota_de_cancelamento_inexistente_nao_para_as_notas(self):
        api = ApiFalsa(cancelamentos=[ea.RotaInexistente("a API ainda não tem a rota de cancelamento")])
        r = self.enviar(api)
        self.assertEqual(r["enviada"], 2)
        self.assertIn("cancelamentos_parados", r)
        self.assertNotIn("parado", r)
        api2 = ApiFalsa()
        self.enviar(api2)                       # o cancelamento fica pendente e vai na próxima
        self.assertEqual([c[0] for c in api2.chamadas], ["cancelamento"])

    def test_acesso_recusado_para_tudo(self):
        api = ApiFalsa(notas=[ea.ErroFatal("a API recusou o acesso (HTTP 403)")])
        r = self.enviar(api)
        self.assertEqual((len(api.chamadas), r["ficaram_para_depois"]), (1, 3))
        self.assertIn("403", r["parado"])
        self.assertEqual(ea.enviar(self.saida, CNPJ, None, simular=True)["pendentes"], 3)

    def test_erros_seguidos_param(self):
        erro = ea.Resultado("erro", 0, "sem resposta da API (URLError)")
        ea_max = mock.patch.object(ea, "ERROS_SEGUIDOS_MAX", 2)
        with ea_max:
            r = self.enviar(ApiFalsa(notas=[erro, erro]))
        self.assertEqual((r["erro"], r["ficaram_para_depois"]), (2, 1))
        self.assertIn("erros seguidos", r["parado"])

    def test_arquivo_alterado_nao_vai(self):
        organizado = next((self.saida / "organizado").rglob("SAIDA/*.xml"))
        organizado.chmod(0o600)
        organizado.write_bytes(organizado.read_bytes() + b" ")
        api = ApiFalsa()
        r = self.enviar(api)
        self.assertNotIn(("nota", "SAIDA"), [c[:2] for c in api.chamadas])
        self.assertEqual(r["recusada"], 1)

    def test_outra_empresa_nao_entra(self):
        r = ea.enviar(self.saida, TERCEIRO, None, simular=True)
        self.assertEqual(r["pendentes"], 0)

    def test_lote_em_conferencia_nao_vai(self):
        self.lote({"n3.xml": nota(numero=3)}, contagem=5)        # 1 arquivo, catálogo dizia 5
        api = ApiFalsa()
        self.enviar(api)
        self.assertNotIn(chave(numero=3), [c[2] for c in api.chamadas])

    def test_log_sem_token(self):
        self.enviar(ApiFalsa())
        log = (self.saida / "logs" / "envio_api.jsonl").read_text()
        self.assertIn('"status": "enviada"', log)
        self.assertNotIn("Bearer", log)


# ------------------------------------------------------------------ HTTP e login

class CognitoFalso:
    def __init__(self):
        self.tokens = iter(["t1", "t2", "t3"])
        self.atual = next(self.tokens)
        self.invalidacoes = 0

    def token(self):
        return self.atual

    def invalidar(self):
        self.invalidacoes += 1
        self.atual = next(self.tokens)


class TestApi(unittest.TestCase):
    def test_post_com_token_e_corpo(self):
        vistos = []

        def abrir(req, timeout):
            vistos.append(req)
            return Corpo(json.dumps({"message": "Upload da nota realizado com sucesso!", "status": 200}).encode())
        api = ea.Api("https://api.exemplo.test/", CognitoFalso(), abrir=abrir)
        r = api.enviar_nota(b"<nfeProc/>", "SAIDA", CNPJ)
        self.assertEqual(r.situacao, "enviada")
        req, = vistos
        self.assertEqual(req.full_url, "https://api.exemplo.test" + ea.ROTA_NOTA)
        self.assertEqual(req.get_header("Authorization"), "Bearer t1")
        self.assertEqual(json.loads(req.data), {"base64_string": base64.b64encode(b"<nfeProc/>").decode(),
                                                "key": "SAIDA", "cnpj": CNPJ})

    def test_401_faz_novo_login_uma_vez(self):
        cog, tokens = CognitoFalso(), []

        def abrir(req, timeout):
            tokens.append(req.get_header("Authorization"))
            if len(tokens) == 1:
                raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"{}"))
            return Corpo(json.dumps({"status": "CANCELADA"}).encode())
        r = ea.Api("https://api.exemplo.test", cog, abrir=abrir).enviar_cancelamento(b"<x/>", CNPJ)
        self.assertEqual((r.situacao, tokens, cog.invalidacoes), ("cancelada", ["Bearer t1", "Bearer t2"], 1))

    def test_sem_rede_vira_erro(self):
        def abrir(req, timeout):
            raise urllib.error.URLError("sem rede")
        r = ea.Api("https://api.exemplo.test", CognitoFalso(), abrir=abrir).enviar_nota(b"<x/>", "ENTRADA", CNPJ)
        self.assertEqual(r.situacao, "erro")

    def test_cte_vai_sem_cnpj_na_rota_de_cte(self):
        vistos = []

        def abrir(req, timeout):
            vistos.append(req)
            return Corpo(json.dumps({"message": "Upload do CTe realizado com sucesso!", "data": {}}).encode())
        r = ea.Api("https://api.exemplo.test", CognitoFalso(), abrir=abrir).enviar_cte(b"<cteProc/>")
        self.assertEqual(r.situacao, "enviada")
        req, = vistos
        self.assertEqual(req.full_url, "https://api.exemplo.test" + ea.ROTA_CTE)
        self.assertEqual(json.loads(req.data), {"base64_string": base64.b64encode(b"<cteProc/>").decode()})

    def test_nfse_vai_sem_cnpj_na_rota_de_nfse(self):
        vistos, ch = [], chave_nfse()

        def abrir(req, timeout):
            vistos.append(req)
            item = {"chave": ch, "tipoNota": "ENTRADA", "status": "CAPTURADA", "mensagem": "NFS-e capturada com sucesso."}
            return Corpo(json.dumps({"message": "Upload da NFSe realizado com sucesso!",
                                     "data": {"notas": [item]}}).encode())
        r = ea.Api("https://api.exemplo.test", CognitoFalso(), abrir=abrir).enviar_nfse(b"<NFSe/>", ch)
        self.assertEqual((r.situacao, r.mensagem), ("enviada", "NFS-e capturada com sucesso."))
        req, = vistos
        self.assertEqual(req.full_url, "https://api.exemplo.test" + ea.ROTA_NFSE)
        self.assertEqual(json.loads(req.data), {"base64_string": base64.b64encode(b"<NFSe/>").decode()})

    def test_remetente_do_cte(self):
        self.assertEqual(ea.remetente_cte(cte()), EMPRESA)
        self.assertEqual(ea.remetente_cte(cte(rem=TERCEIRO)), TERCEIRO)
        self.assertEqual(ea.remetente_cte(cte_os()), "")
        self.assertEqual(ea.remetente_cte(b"nao e xml"), "")
        self.assertEqual(ea.remetente_cte(b'<!DOCTYPE x [<!ENTITY e "y">]><x>&e;</x>'), "")

    def test_so_https(self):
        with self.assertRaises(ValueError):
            ea.Api("http://api.exemplo.test", CognitoFalso())


class CognitoServidorFalso:
    """Faz o papel do Cognito no login SRP, com a conta do lado do servidor (S = (A·v^u)^b)."""

    POOL, USER_ID = "us-east-1_TesteAbc", "uid-123"

    def __init__(self, senha):
        self.N, self.g = int(ea.N_HEX, 16), 2
        self.k = int(ea._hhash("00" + ea.N_HEX + "0" + ea.G_HEX), 16)
        self.sal = secrets.token_hex(16)
        x = int(ea._hhash(ea._pad(self.sal) + hashlib.sha256(
            f"{self.POOL.split('_')[1]}{self.USER_ID}:{senha}".encode()).hexdigest().zfill(64)), 16)
        self.v = pow(self.g, x, self.N)
        self.bloco = base64.b64encode(secrets.token_bytes(32)).decode()
        self.logins = 0

    def __call__(self, req, timeout):
        acao = req.get_header("X-amz-target").split(".")[-1]
        corpo = json.loads(req.data)
        if acao == "InitiateAuth":
            self.A = int(corpo["AuthParameters"]["SRP_A"], 16)
            self.b = secrets.randbits(1024)
            self.B = (self.k * self.v + pow(self.g, self.b, self.N)) % self.N
            return Corpo(json.dumps({"ChallengeName": "PASSWORD_VERIFIER", "ChallengeParameters": {
                "USER_ID_FOR_SRP": self.USER_ID, "SRP_B": ea._hx(self.B), "SALT": self.sal,
                "SECRET_BLOCK": self.bloco}}).encode())
        resp = corpo["ChallengeResponses"]
        u = int(ea._hhash(ea._pad(self.A) + ea._pad(self.B)), 16)
        S = pow(self.A * pow(self.v, u, self.N), self.b, self.N)
        prk = hmac.new(bytes.fromhex(ea._pad(ea._hx(u))), bytes.fromhex(ea._pad(S)), hashlib.sha256).digest()
        chave_ = hmac.new(prk, b"Caldera Derived Key\x01", hashlib.sha256).digest()[:16]
        msg = (self.POOL.split("_")[1] + self.USER_ID).encode() + base64.b64decode(self.bloco) \
            + resp["TIMESTAMP"].encode()
        esperado = base64.b64encode(hmac.new(chave_, msg, hashlib.sha256).digest()).decode()
        if resp["PASSWORD_CLAIM_SIGNATURE"] != esperado:
            erro = json.dumps({"__type": "NotAuthorizedException", "message": "Incorrect username or password."})
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(erro.encode()))
        self.logins += 1
        return Corpo(json.dumps({"AuthenticationResult": {"IdToken": jwt(time.time() + 3600)}}).encode())


class TestLogin(unittest.TestCase):
    def cognito(self, servidor, senha):
        return ea.Cognito("us-east-1", servidor.POOL, "cliente", lambda: ("robo@exemplo.test", senha),
                          abrir=servidor)

    def test_login_srp_com_a_senha_certa(self):
        servidor = CognitoServidorFalso("Senha#Certa1")
        cog = self.cognito(servidor, "Senha#Certa1")
        token = cog.token()
        self.assertEqual(cog.token(), token)            # guarda o token até perto de vencer
        self.assertEqual(servidor.logins, 1)
        cog.invalidar()
        cog.token()
        self.assertEqual(servidor.logins, 2)

    def test_senha_errada_para(self):
        cog = self.cognito(CognitoServidorFalso("Senha#Certa1"), "Senha#Errada")
        with self.assertRaises(ea.ErroFatal) as e:
            cog.token()
        self.assertIn("NotAuthorizedException", str(e.exception))
        self.assertNotIn("Senha#Errada", str(e.exception))

    def test_token_perto_de_vencer_e_renovado(self):
        servidor = CognitoServidorFalso("s")
        cog = self.cognito(servidor, "s")
        cog.token()
        cog._vence = time.time() + 60                   # falta 1 min
        cog.token()
        self.assertEqual(servidor.logins, 2)

    def test_primo_e_o_do_rfc_3526(self):
        n = int(ea.N_HEX, 16)
        self.assertEqual(n.bit_length(), 3072)
        self.assertEqual(n >> 3008, 2 ** 64 - 1)          # começa com 64 bits 1
        self.assertEqual(n & (2 ** 64 - 1), 2 ** 64 - 1)  # termina com 64 bits 1
        self.assertEqual(pow(2, n - 1, n), 1)


# ------------------------------------------------------------------ passo "enviar" do robô

class TestPassoEnviar(ComSaida):
    def args(self, **kw):
        base = dict(empresas=[("644", CNPJ)], de=date(2026, 11, 3), ate=date(2026, 11, 3), direcoes=["saidas"],
                    execucao_id="t1", parar_antes_de=None, anexar=False, sozinho=False, a_partir_de=None)
        return SimpleNamespace(**{**base, **kw})

    def robo(self, **kw):
        cfg = {"dominio": {"pasta_servidor": "C:\\robo"}, "dados": {"pasta": self.saida.parent},
               "tempos": {}, "transferencia": {"modo": "zip"}}
        return robo.Robo(cfg, self.args(**kw))

    def test_so_entra_no_plano_com_enviar(self):
        self.assertNotIn("enviar", [p for p, _ in self.robo().plano()])
        plano = [p for p, _ in self.robo(enviar=True).plano()]
        self.assertEqual(plano[-2:], ["posprocessar", "enviar"])

    def test_a_partir_de_enviar_roda_sem_servidor(self):
        r = self.robo(enviar=True, a_partir_de="enviar")
        r.api = ApiFalsa()
        with mock.patch.object(robo.Sessao, "anexar") as anexar, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(r.rodar(), 0)
        anexar.assert_not_called()
        self.assertEqual(len(r.api.chamadas), 3)
        self.assertEqual(r.por_empresa["644"]["envio"]["enviada"], 2)

    def test_envio_parado_vira_parada(self):
        r = self.robo(enviar=True, a_partir_de="enviar")
        r.api = ApiFalsa(notas=[ea.ErroFatal("a API recusou o acesso (HTTP 403)")])
        with contextlib.redirect_stdout(io.StringIO()) as saida:
            self.assertEqual(r.rodar(), 2)
        self.assertIn("envio parado", saida.getvalue())

    def test_linha_de_comando(self):
        cfg = {"dominio": {"pasta_servidor": "C:\\robo"}, "dados": {"pasta": self.saida.parent},
               "api": {"base_url": "https://x"}}
        comum = ["rodar", "--empresa", "644", "--cnpj", CNPJ, "--de", "2026-11-03", "--ate", "2026-11-03"]
        with mock.patch.object(robo.Robo, "rodar", lambda r: r.args), \
                mock.patch.object(robo, "carregar_config", lambda: cfg):
            a = robo.main(comum + ["--a-partir-de", "enviar", "--limite-envio", "5"])
            self.assertEqual((a.enviar, a.limite_envio), (True, 5))
            sem_api = {k: v for k, v in cfg.items() if k != "api"}
            with mock.patch.object(robo, "carregar_config", lambda: sem_api), \
                    mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                robo.main(comum + ["--enviar"])


if __name__ == "__main__":
    unittest.main()
