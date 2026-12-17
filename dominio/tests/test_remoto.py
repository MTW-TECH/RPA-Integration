"""Conferência por imagem testada nas fotos reais do mapeamento (11/12).

As fotos ficam fora do git (mostram dados do cliente); sem elas os testes são pulados.
"""
import sys
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import remoto  # noqa: E402

FOTOS = remoto.PASTA / "fotos" / "sessao"


def tela(nome):
    return remoto.mascara(Image.open(FOTOS / nome).convert("RGB"))


@unittest.skipUnless(FOTOS.is_dir(), "sem as fotos do mapeamento")
class TestConferencia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.refs = remoto.carregar_refs()
        cls.nfe = tela("160229-digitar.png")

    def achar(self, nome_ref, foto, **kw):
        t = self.nfe if foto == "160229-digitar.png" else tela(foto)
        return remoto.procurar(t, self.refs[nome_ref], **kw)

    def test_cada_referencia_se_acha_na_propria_foto(self):
        dados = __import__("json").loads((remoto.REFERENCIAS / "refs.json").read_text())
        for nome, ref in self.refs.items():
            origem = dados[nome]["origem"]
            dx, dy = dados[nome].get("deslocar", (0, 0))       # recorte de foto de outra tela (NFS-e, 16/12)
            with self.subTest(nome):
                self.assertEqual(self.achar(nome, origem), (ref.x + dx, ref.y + dy))

    def test_exportar_nao_e_confundido_com_importar(self):
        imp = self.refs["nfe_importar"]
        self.assertIsNone(self.achar("nfe_exportar", "160229-digitar.png", raio=6, perto=(imp.x, imp.y)))
        exp = self.refs["nfe_exportar"]
        self.assertIsNone(self.achar("nfe_importar", "160229-digitar.png", raio=6, perto=(exp.x, exp.y)))

    def test_exportar_com_e_sem_letra_sublinhada(self):
        for foto in ("160229-digitar.png", "160242-clicar-aqui.png", "160118-digitar.png"):
            with self.subTest(foto):
                self.assertIsNotNone(self.achar("nfe_exportar", foto))

    def test_radio_marcado_so_onde_esta_marcado(self):
        r = self.refs["radio_marcado"]
        self.assertIsNotNone(self.achar("radio_marcado", "160229-digitar.png", raio=1, perto=(r.x, r.y)))
        self.assertIsNone(self.achar("radio_marcado", "160229-digitar.png", raio=1, perto=(r.x, r.y + 21)))
        self.assertIsNone(self.achar("radio_marcado", "160229-digitar.png", raio=1, perto=(r.x, r.y + 42)))

    def test_menu_com_realce_do_mouse(self):
        # em 160050 o item Importação está realçado (fundo amarelo)
        self.assertIsNotNone(self.achar("menu_importacao", "160050-clique-1072-604.png"))
        self.assertIsNone(self.achar("menu_exportacao", "160050-clique-1072-604.png", raio=8,
                                     perto=(self.refs["menu_importacao"].x, self.refs["menu_importacao"].y)))

    def test_nao_e_sim(self):
        nao = self.refs["pergunta_copiar_nao"]
        self.assertIsNone(self.achar("pergunta_copiar_sim", "145836-clique-699-458.png", raio=6,
                                     perto=(nao.x, nao.y)))

    def test_telas_que_nao_tem_o_elemento(self):
        self.assertIsNone(self.achar("login_erro", "155937-clique-537-401-duplo.png"))
        self.assertIsNone(self.achar("exportado_sucesso", "160229-digitar.png"))
        self.assertIsNone(self.achar("nfe_exportar", "155937-clique-537-401-duplo.png"))
        self.assertIsNone(self.achar("dominio_menu", "155907-digitar.png"))
        self.assertIsNone(self.achar("sair_texto", "160242-clicar-aqui.png"))

    def test_janela_que_lembrou_canceladas(self):
        # 14/12: a janela abriu com 'canceladas' marcado e o campo Notas com foco (azul)
        foto = "081937-nfe-lembrou-canceladas.png"
        self.assertIsNotNone(self.achar("nfe_notas_todas", foto))
        r = self.refs["radio_marcado"]
        self.assertIsNone(self.achar("radio_marcado", foto, raio=1, perto=(r.x, r.y)))        # entradas
        self.assertIsNotNone(self.achar("radio_marcado", foto, raio=1, perto=(r.x, r.y + 42)))  # canceladas

    def test_escrita_fiscal_em_outra_posicao_da_janela(self):
        # na 1ª sessão a janela do Explorer estava 26 px mais para cima e para a esquerda
        self.assertEqual(self.achar("explorer_escrita_fiscal", "144353-clique-36-136-duplo.png"),
                         (self.refs["explorer_escrita_fiscal"].x - 26, self.refs["explorer_escrita_fiscal"].y - 26))


class TestProcessoRodando(unittest.TestCase):
    """Teste 7 (15/12): a conexão caiu, o processo virou zumbi e o robô achava que estava viva."""

    def test_zumbi_conta_como_caido(self):
        import os
        import subprocess
        import time
        caiu = subprocess.Popen(["true"])                # termina e fica sem ser recolhido (zumbi)
        for _ in range(50):
            if Path(f"/proc/{caiu.pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z":
                break
            time.sleep(0.05)
        os.kill(caiu.pid, 0)                             # o jeito antigo: "vivo" (não dá erro)
        self.assertFalse(remoto.processo_rodando(caiu.pid))
        caiu.wait()
        self.assertFalse(remoto.processo_rodando(caiu.pid))   # recolhido: não existe mais
        vivo = subprocess.Popen(["sleep", "5"])
        try:
            self.assertTrue(remoto.processo_rodando(vivo.pid))
            s = remoto.Sessao.__new__(remoto.Sessao)
            s.xvfb, s.rdp = vivo.pid, caiu.pid
            self.assertFalse(s.viva())
        finally:
            vivo.kill()
            vivo.wait()


class TestMover(unittest.TestCase):
    """O mouse vai até o ponto e o robô confere que chegou (sem o --sync do xdotool)."""

    def sessao(self, mouse_anda=True):
        from types import SimpleNamespace
        from unittest import mock
        s = remoto.Sessao(":99", 1, 2, 3, Path("."))
        self.mouse = [640, 400]
        self.comandos = []

        def rodar(cmd, **kw):
            self.comandos.append(cmd[1:])
            if cmd[1] == "getmouselocation":
                return SimpleNamespace(stdout=f"X={self.mouse[0]}\nY={self.mouse[1]}\nSCREEN=0\nWINDOW=1\n")
            if cmd[1] == "mousemove" and mouse_anda:
                self.mouse[:] = [int(cmd[-2]), int(cmd[-1])]
            return SimpleNamespace(stdout="")
        for alvo, nome, valor in ((remoto.subprocess, "run", rodar), (remoto.time, "sleep", lambda s: None)):
            p = mock.patch.object(alvo, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        return s

    def movimentos(self):
        return [c for c in self.comandos if c[0] == "mousemove"]

    def test_vai_e_confere_que_chegou(self):
        s = self.sessao()
        self.assertTrue(s.mover(100, 200))
        self.assertEqual(self.mouse, [100, 200])
        self.assertEqual(self.movimentos(), [["mousemove", "100", "200"]])   # sem --sync

    def test_ja_estava_la_nao_mexe(self):
        s = self.sessao()
        self.mouse[:] = list(remoto.NEUTRO)
        self.assertFalse(s.mover(*remoto.NEUTRO))
        s.tirar_mouse()
        self.assertEqual(self.movimentos(), [])

    def test_mouse_que_nao_chega_para_sem_clicar(self):
        from unittest import mock
        s = self.sessao(mouse_anda=False)
        relogio = iter(range(0, 1000))
        with mock.patch.object(remoto.time, "time", lambda: next(relogio)):
            with self.assertRaisesRegex(remoto.Parada, "não chegou"):
                s.mover(100, 200)
        self.assertNotIn("click", [c[0] for c in self.comandos])

    def test_acao_lenta_e_avisada(self):
        from unittest import mock
        s = self.sessao()
        avisos = []
        s.ao_demorar = lambda nome, seg: avisos.append((nome, seg))
        relogio = iter([0.0, 16.0])
        with mock.patch.object(remoto.time, "monotonic", lambda: next(relogio)):
            s._xdo("windowfocus", "--sync", "3")
        self.assertEqual(avisos, [("xdotool windowfocus --sync", 16.0)])


if __name__ == "__main__":
    unittest.main()
