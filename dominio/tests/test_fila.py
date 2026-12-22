"""Fila da tela "Robô do Domínio": API e robô simulados (sem conexão, sem servidor)."""
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fila  # noqa: E402
import robo  # noqa: E402
from remoto import Parada  # noqa: E402

CNPJ = "11222333000181"


def pedido(id_, situacao="aguardando", de="2026-12-01", ate="2026-12-05", docs=("nfe",), codigo=644):
    return {"id": id_, "cnpj": CNPJ, "codigoDominio": codigo, "de": de, "ate": ate,
            "documentos": list(docs), "situacao": situacao}


class ApiFalsa:
    """As rotas da fila, com os pedidos em memória (as mesmas regras de situação da API)."""

    def __init__(self, *pedidos, status_put=None):
        self.pedidos = {p["id"]: dict(p) for p in pedidos}
        self.chamadas = []
        self.status_put = status_put          # força uma resposta (http, texto) no PUT

    def chamar(self, metodo, rota, corpo=None):
        self.chamadas.append((metodo, rota, corpo))
        if metodo == "GET":
            assert rota == fila.ROTA_FILA
            abertos = [dict(p) for p in self.pedidos.values() if p["situacao"] in fila.EM_ABERTO]
            return 200, json.dumps({"pedidos": abertos})
        assert metodo == "PUT"
        if self.status_put:
            return self.status_put
        p = self.pedidos[int(rota.split("/")[-2])]
        if p["situacao"] not in fila.EM_ABERTO:
            return 409, json.dumps({"error": {"code": "exportacao_encerrada", "message": "x"}})
        if corpo["situacao"] != "rodando" and p["situacao"] != "rodando":
            return 400, json.dumps({"error": {"code": "dados_invalidos", "message": "x"}})
        p.update(corpo)
        return 200, json.dumps({"pedido": p})

    def puts(self):
        return [(int(r.split("/")[-2]), c["situacao"], c) for m, r, c in self.chamadas if m == "PUT"]

    def cancelar(self, id_):
        self.pedidos[id_]["situacao"] = "cancelado"


class FilaTeste(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dados = Path(self.tmp.name)
        self.cfg = {"dados": {"pasta": self.dados}, "api": {}}
        self.rodadas, self.envios = [], []
        self.ao_rodar = None                  # (pedido, nº da rodada) -> parada, exceção ou None
        for p in (mock.patch.object(fila.Sessao, "estado_salvo", return_value={}),
                  mock.patch("builtins.print")):                       # sem as mensagens na saída do teste
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def rodar_falso(self, cfg, p, de, ate, execucao):
        self.rodadas.append((p.id, de, ate, execucao))
        n = len(self.rodadas)
        if self.ao_rodar:
            efeito = self.ao_rodar(p, n)
            if isinstance(efeito, Exception) and not isinstance(efeito, Parada):
                raise efeito
            if isinstance(efeito, Parada):
                return SimpleNamespace(parada=efeito, por_empresa={})
        lote = f"lote{n}"
        pasta = self.dados / "processado" / "manifestos"
        pasta.mkdir(parents=True, exist_ok=True)
        itens = [{"chave": f"{n}" * 44}, {"chave": f"{n + 1}" * 44}, {"chave": ""}]
        (pasta / f"{lote}.json").write_text(json.dumps({"itens": itens}))
        return SimpleNamespace(parada=None, por_empresa={p.codigo: {
            "entradas_lote": {"lote_id": lote, "total": 3}, "envio": {"x": 1}}})

    def enviar_falso(self, saida, cnpj, api, *, execucao_id=None, chaves=None, **kw):
        self.envios.append((cnpj, execucao_id, set(chaves)))
        return getattr(self, "resumo_envio", {"pendentes": 4, "enviada": 2, "ja_existia": 1, "cancelada": 1})

    def fila(self, api):
        return fila.Fila(self.cfg, fila.Tela(api), rodar=self.rodar_falso, enviar=self.enviar_falso)

    def travada(self):
        return fila.Fila(self.cfg, fila.Tela(ApiFalsa())).trava()

    # ------------------------------------------------------------ caminho normal
    def test_pedido_normal_roda_envia_so_o_periodo_e_conclui(self):
        api = ApiFalsa(pedido(7))
        self.assertEqual(self.fila(api).passada(), 0)
        self.assertEqual(len(self.rodadas), 1)
        _, de, ate, execucao = self.rodadas[0]
        self.assertEqual((de, ate), (date(2026, 12, 1), date(2026, 12, 5)))
        self.assertRegex(execucao, r"^p7-\d{8}-\d{6}$")
        self.assertEqual(self.envios, [(CNPJ, execucao, {"1" * 44, "2" * 44})])
        puts = api.puts()
        self.assertEqual([s for _, s, _ in puts], ["rodando", "concluido"])
        self.assertEqual(puts[0][2]["execucao"], execucao)
        fim = puts[1][2]
        self.assertEqual((fim["notasExportadas"], fim["notasEnviadas"]), (3, 3))
        self.assertIn("1 já estavam no Lev Notas", fim["mensagem"])
        self.assertIsNone(self.travada())

    def test_periodo_que_passa_do_mes_roda_um_mes_de_cada_vez(self):
        api = ApiFalsa(pedido(8, de="2026-11-25", ate="2026-12-05", docs=["nfe", "nfse", "cte"]))
        self.assertEqual(self.fila(api).passada(), 0)
        self.assertEqual([(de, ate) for _, de, ate, _ in self.rodadas],
                         [(date(2026, 11, 25), date(2026, 11, 30)), (date(2026, 12, 1), date(2026, 12, 5))])
        e1, e2 = self.rodadas[0][3], self.rodadas[1][3]
        self.assertTrue(e1.endswith("-m1") and e2.endswith("-m2") and e1[:-3] == e2[:-3])
        self.assertEqual(self.envios[0][2], {"1" * 44, "2" * 44, "3" * 44})
        self.assertEqual(api.puts()[-1][2]["notasExportadas"], 6)

    def test_varios_pedidos_na_ordem_da_fila(self):
        api = ApiFalsa(pedido(1), pedido(2, codigo=15))
        self.assertEqual(self.fila(api).passada(), 0)
        self.assertEqual([r[0] for r in self.rodadas], [1, 2])
        self.assertEqual([(i, s) for i, s, _ in api.puts()],
                         [(1, "rodando"), (1, "concluido"), (2, "rodando"), (2, "concluido")])

    def test_periodo_sem_notas(self):
        api = ApiFalsa(pedido(3))
        f = self.fila(api)
        f.rodar = lambda cfg, p, de, ate, e: SimpleNamespace(parada=None, por_empresa={})
        self.assertEqual(f.passada(), 0)
        self.assertEqual(self.envios, [])
        fim = api.puts()[-1][2]
        self.assertEqual((fim["situacao"], fim["notasExportadas"], fim["notasEnviadas"]), ("concluido", 0, 0))
        self.assertEqual(fim["mensagem"], "Nenhuma nota no período.")

    # ------------------------------------------------------------ cuidado: trava
    def test_robo_parou_vira_erro_e_trava_a_fila(self):
        api = ApiFalsa(pedido(1), pedido(2))
        self.ao_rodar = lambda p, n: Parada("o Domínio já estava aberto no servidor")
        self.assertEqual(self.fila(api).passada(), 2)
        self.assertEqual([r[0] for r in self.rodadas], [1])            # o 2º nem começou
        self.assertEqual([(i, s) for i, s, _ in api.puts()], [(1, "rodando"), (1, "erro")])
        self.assertIn("Domínio já estava aberto", api.puts()[-1][2]["mensagem"])
        self.assertIn("pedido 1", self.travada()["motivo"])
        # a próxima passada não faz nada (nem lê a fila) até destravar
        api.chamadas.clear()
        self.assertEqual(self.fila(api).passada(), 1)
        self.assertEqual(api.chamadas, [])
        fila.destravar(self.dados)
        self.assertIsNone(self.travada())
        self.ao_rodar = None                                            # conferido: agora roda
        self.assertEqual(self.fila(api).passada(), 0)
        self.assertEqual([r[0] for r in self.rodadas], [1, 2])

    def test_empresa_nova_aguarda_foto_e_trava(self):
        api = ApiFalsa(pedido(4, codigo=99))
        self.ao_rodar = lambda p, n: robo.FotoNova("referência nova da empresa")
        self.assertEqual(self.fila(api).passada(), 2)
        fim = api.puts()[-1]
        self.assertEqual(fim[1], "aguardando_foto")
        self.assertEqual(fim[2]["mensagem"], fila.MSG_FOTO)
        self.assertIsNotNone(self.travada())

    def test_foto_esperando_aprovacao_nem_conecta(self):
        candidatas = self.dados / "referencias-empresas" / "candidatas"
        candidatas.mkdir(parents=True)
        (candidatas / "99-cabecalho.png").write_bytes(b"x")
        (candidatas / "990-lista.png").write_bytes(b"x")              # outra empresa: não conta
        api = ApiFalsa(pedido(5, codigo=99, situacao="aguardando_foto"))
        self.assertEqual(self.fila(api).passada(), 2)
        self.assertEqual(self.rodadas, [])
        self.assertEqual([s for _, s, _ in api.puts()], ["rodando", "aguardando_foto"])
        self.assertIn("aprovar-empresa 99", self.travada()["motivo"])

    def test_pedido_rodando_no_comeco_e_execucao_que_morreu(self):
        api = ApiFalsa(pedido(6, situacao="rodando"), pedido(7))
        self.assertEqual(self.fila(api).passada(), 2)
        self.assertEqual(self.rodadas, [])
        self.assertEqual([(i, s) for i, s, _ in api.puts()], [(6, "erro")])
        self.assertEqual(api.puts()[0][2]["mensagem"], fila.MSG_ORFAO)
        self.assertIn("pedido 6", self.travada()["motivo"])

    def test_envio_parado_vira_erro_e_trava(self):
        api = ApiFalsa(pedido(1))
        self.resumo_envio = {"pendentes": 2, "enviada": 1, "ficaram_para_depois": 1, "parado": "API fora do ar"}
        self.assertEqual(self.fila(api).passada(), 2)
        fim = api.puts()[-1][2]
        self.assertEqual((fim["situacao"], fim["notasExportadas"], fim["notasEnviadas"]), ("erro", 3, 1))
        self.assertIn("API fora do ar", fim["mensagem"])
        self.assertIsNotNone(self.travada())

    def test_falha_inesperada_nao_deixa_o_pedido_rodando(self):
        api = ApiFalsa(pedido(1))
        self.ao_rodar = lambda p, n: KeyError("lote")
        self.assertEqual(self.fila(api).passada(), 2)
        self.assertEqual(api.puts()[-1][1], "erro")
        self.assertIn("KeyError", api.puts()[-1][2]["mensagem"])
        self.assertIsNotNone(self.travada())

    def test_sessao_aberta_a_fila_nao_conecta(self):
        api = ApiFalsa(pedido(1))
        with mock.patch.object(fila.Sessao, "estado_salvo", return_value={"execucao_id": "x"}):
            self.assertEqual(self.fila(api).passada(), 1)
        self.assertEqual(api.chamadas, [])

    def test_pedido_invalido_vira_erro_sem_rodar(self):
        api = ApiFalsa(pedido(1, de="2026-11-01", ate="2026-12-15"), pedido(2))   # 45 dias
        self.assertEqual(self.fila(api).passada(), 0)
        self.assertEqual([r[0] for r in self.rodadas], [2])
        self.assertEqual([(i, s) for i, s, _ in api.puts()][:2], [(1, "rodando"), (1, "erro")])
        self.assertIsNone(self.travada())

    # ------------------------------------------------------------ cancelado na tela
    def test_cancelado_antes_de_comecar(self):
        api = ApiFalsa(pedido(1), pedido(2))
        f = self.fila(api)
        original = f.tela.fila

        def fila_e_cancela():
            pedidos = original()
            api.cancelar(1)                                       # cancelado logo depois da leitura
            return pedidos
        f.tela.fila = fila_e_cancela
        self.assertEqual(f.passada(), 0)
        self.assertEqual([r[0] for r in self.rodadas], [2])

    def test_cancelado_durante_a_exportacao_nao_envia(self):
        api = ApiFalsa(pedido(1))
        self.ao_rodar = lambda p, n: api.cancelar(1)
        self.assertEqual(self.fila(api).passada(), 0)
        self.assertEqual(self.envios, [])
        self.assertEqual([s for _, s, _ in api.puts()], ["rodando"])
        self.assertIsNone(self.travada())

    def test_cancelado_entre_os_meses_para_antes_do_segundo(self):
        api = ApiFalsa(pedido(1, de="2026-11-25", ate="2026-12-05"))
        self.ao_rodar = lambda p, n: api.cancelar(1)
        self.assertEqual(self.fila(api).passada(), 0)
        self.assertEqual(len(self.rodadas), 1)
        self.assertEqual(self.envios, [])

    # ------------------------------------------------------------ outros
    def test_simular_nao_avisa_nem_roda(self):
        api = ApiFalsa(pedido(1, de="2026-11-25", ate="2026-12-05"), pedido(2, situacao="rodando"))
        with mock.patch("builtins.print") as saida:
            self.assertEqual(self.fila(api).passada(simular=True), 0)
        self.assertEqual((self.rodadas, api.puts()), ([], []))
        texto = " ".join(str(c.args[0]) for c in saida.call_args_list)
        self.assertIn("2 pedaço(s)", texto)
        self.assertIn("viraria erro", texto)

    def test_so_um_pedido(self):
        api = ApiFalsa(pedido(1), pedido(2))
        self.assertEqual(self.fila(api).passada(so_pedido=2), 0)
        self.assertEqual([r[0] for r in self.rodadas], [2])
        self.assertEqual(self.fila(api).passada(so_pedido=99), 1)

    def test_api_recusa_o_robo(self):
        api = ApiFalsa(pedido(1), status_put=(403, json.dumps({"error": {"code": "sem_permissao"}})))
        with self.assertRaises(fila.ErroDaFila):
            self.fila(api).passada()
        self.assertEqual(self.rodadas, [])

    def test_mensagem_cortada(self):
        api = ApiFalsa(pedido(1, situacao="rodando"))
        fila.Tela(api).avisar(1, "erro", mensagem="x" * 900)
        self.assertEqual(len(api.puts()[0][2]["mensagem"]), fila.TAMANHO_MENSAGEM)


class PedidoTeste(unittest.TestCase):
    def test_pedacos_por_mes(self):
        d = date
        self.assertEqual(fila.pedacos_por_mes(d(2026, 12, 1), d(2026, 12, 31)), [(d(2026, 12, 1), d(2026, 12, 31))])
        self.assertEqual(fila.pedacos_por_mes(d(2026, 12, 20), d(2027, 1, 10)),
                         [(d(2026, 12, 20), d(2026, 12, 31)), (d(2027, 1, 1), d(2027, 1, 10))])
        self.assertEqual(fila.pedacos_por_mes(d(2028, 2, 15), d(2028, 3, 1)),
                         [(d(2028, 2, 15), d(2028, 2, 29)), (d(2028, 3, 1), d(2028, 3, 1))])

    def test_ler_pedido(self):
        p = fila.ler_pedido(pedido(1, docs=["nfe", "cte"]))
        self.assertEqual((p.codigo, p.de, p.documentos), ("644", date(2026, 12, 1), ["nfe", "cte"]))
        for errado in ({"cnpj": "123"}, {"codigoDominio": True}, {"codigoDominio": 0}, {"de": "2026-13-01"},
                       {"de": "2026-12-06"}, {"documentos": []}, {"documentos": ["nfe", "nfe"]},
                       {"documentos": ["mdfe"]}, {"situacao": "cancelado"}, {"ate": "2027-01-01"}):
            with self.subTest(errado=errado), self.assertRaises(ValueError):
                fila.ler_pedido({**pedido(1), **errado})

    def test_rodar_robo_monta_o_mesmo_rodar_sem_envio(self):
        capturado = {}

        class RoboFalso:
            def __init__(self, cfg, args):
                capturado["args"] = args
                self.s, self.parada = None, None

            def rodar(self):
                return 0

        cfg = {"dados": {"pasta": Path("/tmp/x")}}
        p = fila.ler_pedido(pedido(1, docs=["nfe", "nfse", "cte"]))
        with mock.patch.object(robo, "Robo", RoboFalso):
            fila.rodar_robo(cfg, p, date(2026, 12, 1), date(2026, 12, 5), "p1-20261222-101500")
        a = capturado["args"]
        self.assertEqual(a.empresas, [("644", CNPJ)])
        self.assertEqual(a.documentos, ["nfe", "nfse", "cte"])
        self.assertEqual(a.direcoes, list(robo.DIRECOES))
        self.assertTrue(a.sozinho)
        self.assertFalse(a.enviar)
        self.assertEqual(a.execucao_id, "p1-20261222-101500")

    def test_rodar_robo_desconecta_em_falha_inesperada(self):
        sessao = mock.Mock()

        class RoboFalso:
            def __init__(self, cfg, args):
                self.s = sessao

            def rodar(self):
                raise KeyError("x")

        p = fila.ler_pedido(pedido(1))
        with mock.patch.object(robo, "Robo", RoboFalso), self.assertRaises(KeyError):
            fila.rodar_robo({"dados": {"pasta": Path("/tmp/x")}}, p, date(2026, 12, 1), date(2026, 12, 1), "p1-x")
        sessao.desconectar.assert_called_once()

    def test_foto_nova_e_uma_parada(self):
        self.assertTrue(issubclass(robo.FotoNova, Parada))

    def test_texto_do_envio(self):
        self.assertIsNone(fila.texto_do_envio({"pendentes": 2, "enviada": 2}))
        self.assertEqual(fila.texto_do_envio({"pendentes": 5, "enviada": 1, "recusada": 1, "cte_nao_remetente": 3}),
                         "1 recusadas pela API; 3 não enviadas agora (regras do envio: ex. CT-e e NFS-e de saída)")


if __name__ == "__main__":
    unittest.main()
