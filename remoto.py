"""Sessão remota no servidor da MDA e conferência de tela por imagem.

A sessão roda numa tela invisível (Xvfb) com o xfreerdp3; o mouse e o teclado
são enviados com o xdotool. Antes de clicar, o robô compara o pedaço da tela
com a imagem de referência do botão (pasta referencias/). Se não bater, ele
para: nunca clica "no escuro".

A comparação usa só o desenho do texto (pixels escuros × claros), para não
depender do realce de quando o mouse passa por cima.
"""
import json
import os
import signal
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import keyring
from PIL import Image, ImageChops

PASTA = Path(__file__).resolve().parent
ESTADO = PASTA / ".sessao.json"          # mesmo formato do sessao.py (dá para continuar à mão)
REFERENCIAS = PASTA / "referencias"
LARGURA, ALTURA = 1280, 800
NEUTRO = (1272, 700)                      # canto sem nada clicável: tira o mouse de cima dos botões
LIMITE_PADRAO = 0.20                      # até 20% do desenho diferente (acerto real <= 11%; botões vizinhos parecidos >= 39%)


class Parada(Exception):
    """Algo inesperado na tela: o robô para sem clicar."""


# ------------------------------------------------------------------ imagens

def mascara(img: Image.Image) -> Image.Image:
    """Desenho da imagem: pixel escuro = 1, claro = 0."""
    return img.convert("L").point(lambda v: 255 if v < 128 else 0).convert("1")


def _contar(img1: Image.Image) -> int:
    return img1.convert("L").histogram()[255]


@dataclass
class Ref:
    """Imagem de referência de um botão/texto, com a posição em que costuma estar."""
    nome: str
    x: int
    y: int
    imagens: list = field(default_factory=list)   # máscaras (uma ou mais variações)
    alvos: dict = field(default_factory=dict)      # nome -> (dx, dy) a partir do canto da referência
    raio: int = 6
    limite: float = LIMITE_PADRAO

    @property
    def largura(self):
        return self.imagens[0].width

    @property
    def altura(self):
        return self.imagens[0].height

    def ponto(self, pos, alvo=None):
        """Onde clicar: o alvo pedido ou o centro da referência."""
        if alvo:
            dx, dy = self.alvos[alvo]
        else:
            dx, dy = self.largura // 2, self.altura // 2
        return pos[0] + dx, pos[1] + dy


def nota(tela_mascara: Image.Image, ref_img: Image.Image, x: int, y: int) -> float:
    """0 = igual; 1 ou mais = nada a ver. Fração do desenho que difere."""
    if x < 0 or y < 0 or x + ref_img.width > tela_mascara.width or y + ref_img.height > tela_mascara.height:
        return 99.0
    recorte = tela_mascara.crop((x, y, x + ref_img.width, y + ref_img.height))
    diferentes = _contar(ImageChops.logical_xor(recorte, ref_img))
    desenho = _contar(ref_img)
    base = min(desenho, ref_img.width * ref_img.height - desenho)
    return diferentes / max(base, 1)


_OFFSETS = {}


def _offsets(raio):
    if raio not in _OFFSETS:
        _OFFSETS[raio] = sorted(((dx, dy) for dx in range(-raio, raio + 1) for dy in range(-raio, raio + 1)),
                                key=lambda p: p[0] * p[0] + p[1] * p[1])
    return _OFFSETS[raio]


def procurar(tela_mascara: Image.Image, ref: Ref, raio: int | None = None, perto=None):
    """Procura a referência perto da posição esperada (ou de `perto`). Devolve (x, y) ou None."""
    cx, cy = perto or (ref.x, ref.y)
    melhor, melhor_pos = 99.0, None
    for img in ref.imagens:
        for dx, dy in _offsets(ref.raio if raio is None else raio):
            n = nota(tela_mascara, img, cx + dx, cy + dy)
            if n < melhor:
                melhor, melhor_pos = n, (cx + dx, cy + dy)
                if n == 0:
                    return melhor_pos
    return melhor_pos if melhor <= ref.limite else None


def procurar_coluna(tela_mascara: Image.Image, ref: Ref, dx: int = 8):
    """Procura a referência na coluna inteira (x perto do esperado, qualquer altura).

    Os menus do Domínio mudam de tamanho conforme a empresa (itens a mais empurram
    os de baixo). Exige UM só lugar parecido: dois lugares parecidos = None (não clica)."""
    achados = []                                  # (nota, x, y)
    for y in range(0, tela_mascara.height - ref.altura + 1):
        melhor = min(((nota(tela_mascara, img, x, y), x) for img in ref.imagens
                      for x in range(ref.x - dx, ref.x + dx + 1)), default=(99.0, 0))
        if melhor[0] <= ref.limite:
            achados.append((melhor[0], melhor[1], y))
    if not achados:
        return None
    grupos = []                                   # linhas seguidas = o mesmo item
    for n, x, y in achados:
        if grupos and y - grupos[-1][-1][2] <= 3:
            grupos[-1].append((n, x, y))
        else:
            grupos.append([(n, x, y)])
    if len(grupos) != 1:
        return None
    n, x, y = min(grupos[0])
    return x, y


def procurar_faixa(tela_mascara: Image.Image, ref: Ref, x0: int, x1: int, dy: int = 2):
    """Procura a referência numa faixa horizontal (x de x0 a x1, altura da ref ± dy).

    Para a barra de tarefas: o ícone muda de lugar conforme os programas abertos."""
    for x in range(x0, x1 + 1):
        for y in range(ref.y - dy, ref.y + dy + 1):
            for img in ref.imagens:
                if nota(tela_mascara, img, x, y) <= ref.limite:
                    return x, y
    return None


def processo_rodando(pid: int) -> bool:
    """O processo está rodando? Um que já caiu mas ainda não foi recolhido (zumbi) conta como
    caído: o os.kill(pid, 0) dizia que estava vivo e o robô esperava à toa (teste 7, 15/12)."""
    try:
        estado = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return estado not in ("Z", "X")


def carregar_refs(pasta: Path = REFERENCIAS) -> dict:
    """Lê referencias/refs.json e as imagens."""
    dados = json.loads((pasta / "refs.json").read_text(encoding="utf-8"))
    refs = {}
    for nome, d in dados.items():
        imagens = [mascara(Image.open(pasta / arq)) for arq in d["arquivos"]]
        for img, arq in zip(imagens, d["arquivos"]):
            escuros = _contar(img)
            if min(escuros, img.width * img.height - escuros) < 12:
                raise ValueError(f"referência {arq} quase sem desenho: não serve para conferir")
        refs[nome] = Ref(nome, d["x"], d["y"], imagens, {k: tuple(v) for k, v in d.get("alvos", {}).items()},
                         d.get("raio", 6), d.get("limite", LIMITE_PADRAO))
    return refs


def ref_fixa(nome: str, arquivo: Path, caixa: tuple, raio: int = 3) -> Ref | None:
    """Referência de um retângulo fixo (ex.: cabeçalho com o nome da empresa)."""
    if not arquivo.exists():
        return None
    return Ref(nome, caixa[0], caixa[1], [mascara(Image.open(arquivo))], raio=raio, limite=0.05)


# ------------------------------------------------------------------ sessão

class Sessao:
    def __init__(self, tela, xvfb, rdp, janela, evidencias: Path):
        self.tela, self.xvfb, self.rdp, self.janela = tela, xvfb, rdp, janela
        self.evidencias = evidencias
        self.env = dict(os.environ, DISPLAY=tela)
        self.env.pop("WAYLAND_DISPLAY", None)
        self.ao_demorar = None        # função(nome, segundos): avisa ações lentas (para achar onde o tempo vai)

    # ---------- abrir / fechar
    @classmethod
    def conectar(cls, servidor, usuario, dominio_ad, servico_cofre, evidencias: Path,
                 logs: Path, pasta_compartilhada: Path | None = None, extra_estado: dict | None = None):
        if ESTADO.exists():
            raise Parada("já existe uma sessão aberta (sessao.py fechar)")
        rota = subprocess.run(["ip", "route", "get", servidor], capture_output=True, text=True).stdout
        if " dev tun" not in rota:
            raise Parada("VPN da MDA desligada")
        senha = keyring.get_password(servico_cofre, usuario)
        if not senha:
            raise Parada("senha do servidor não está no cofre")
        n = next(n for n in range(99, 130)
                 if not Path(f"/tmp/.X{n}-lock").exists() and not Path(f"/tmp/.X11-unix/X{n}").exists())
        tela = f":{n}"
        xvfb = subprocess.Popen(["Xvfb", tela, "-screen", "0", f"{LARGURA}x{ALTURA}x24", "-nolisten", "tcp"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(50):
            if Path(f"/tmp/.X11-unix/X{n}").exists():
                break
            time.sleep(0.2)
        env = dict(os.environ, DISPLAY=tela)
        env.pop("WAYLAND_DISPLAY", None)
        logs.mkdir(parents=True, exist_ok=True, mode=0o700)
        saida = open(logs / f"freerdp-{datetime.now():%Y%m%d-%H%M%S}.log", "w")
        cmd = ["xfreerdp3", f"/v:{servidor}", f"/u:{usuario}", f"/d:{dominio_ad}",
               "/from-stdin", "/cert:tofu", "/auth-pkg-list:!kerberos", "/timeout:60000",
               f"/size:{LARGURA}x{ALTURA}", "/bpp:16", "-clipboard", "-wallpaper"]
        if pasta_compartilhada:
            cmd.append(f"/drive:levdata,{pasta_compartilhada.resolve()}")
        rdp = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=saida,
                               stderr=subprocess.STDOUT, start_new_session=True)
        rdp.stdin.write((senha + "\n").encode())
        rdp.stdin.close()
        senha = None
        janela = None
        for _ in range(60):
            time.sleep(1)
            if rdp.poll() is not None:
                xvfb.terminate()
                raise Parada(f"a conexão fechou (código {rdp.returncode}); ver o log do freerdp")
            r = subprocess.run(["xdotool", "search", "--class", "xfreerdp"], env=env,
                               capture_output=True, text=True)
            if r.stdout.strip():
                janela = int(r.stdout.split()[0])
                break
        if janela is None:
            os.kill(rdp.pid, signal.SIGTERM)
            xvfb.terminate()
            raise Parada("a janela da área de trabalho remota não apareceu")
        ESTADO.write_text(json.dumps({"tela": tela, "xvfb": xvfb.pid, "rdp": rdp.pid, "janela": janela,
                                      **(extra_estado or {})}))
        s = cls(tela, xvfb.pid, rdp.pid, janela, evidencias)
        time.sleep(10)
        s.esperar_parar(60)
        return s

    @staticmethod
    def estado_salvo() -> dict:
        return json.loads(ESTADO.read_text()) if ESTADO.exists() else {}

    @classmethod
    def anexar(cls, evidencias: Path):
        """Continua uma sessão aberta pelo sessao.py ou por uma execução anterior."""
        if not ESTADO.exists():
            raise Parada("nenhuma sessão aberta")
        est = json.loads(ESTADO.read_text())
        s = cls(est["tela"], est["xvfb"], est["rdp"], est["janela"], evidencias)
        if not s.viva():
            raise Parada("a sessão caiu")
        return s

    def viva(self) -> bool:
        return all(processo_rodando(pid) for pid in (self.xvfb, self.rdp))

    def desconectar(self):
        """Só desconecta: nada é encerrado no servidor."""
        for sinal in (signal.SIGTERM, signal.SIGKILL):
            for pid in (self.rdp, self.xvfb):
                try:
                    os.kill(pid, sinal)
                except OSError:
                    pass
            time.sleep(3 if sinal == signal.SIGTERM else 0)
        ESTADO.unlink(missing_ok=True)

    # ---------- olhar
    def imagem(self) -> Image.Image:
        if not self.viva():
            raise Parada("a sessão caiu (área de trabalho remota fechada)")
        from PIL import ImageGrab
        inicio = time.monotonic()
        img = ImageGrab.grab(xdisplay=self.tela)
        self._medir("foto da tela", inicio)
        return img

    def _medir(self, nome: str, inicio: float, limite_s: float = 1.0):
        segundos = time.monotonic() - inicio
        if segundos > limite_s and self.ao_demorar:
            self.ao_demorar(nome, segundos)

    def foto(self, nome: str) -> Path:
        self.evidencias.mkdir(parents=True, exist_ok=True, mode=0o700)
        arq = self.evidencias / f"{datetime.now():%H%M%S}-{nome}.png"
        self.imagem().save(arq)
        os.chmod(arq, 0o600)
        return arq

    def esperar_parar(self, max_s: float = 20):
        """Espera a tela parar de mudar (duas fotos iguais seguidas)."""
        inicio = time.monotonic()
        anterior, fim = None, time.time() + max_s
        while time.time() < fim:
            time.sleep(1.0)
            img = self.imagem()
            if anterior is not None and ImageChops.difference(img, anterior).getbbox() is None:
                return
            anterior = img
        self._medir(f"esperar_parar: a tela não parou em {max_s:g} s", inicio, limite_s=0)

    def ver(self, ref: Ref, tirar_mouse=True):
        """Posição da referência na tela agora, ou None."""
        if tirar_mouse:
            self.tirar_mouse()
        return procurar(mascara(self.imagem()), ref)

    def tirar_mouse(self):
        """Leva o mouse para um canto sem nada clicável e espera os botões perderem o realce."""
        if self.mover(*NEUTRO):
            time.sleep(0.4)

    def esperar(self, refs: list, timeout: float, passo: float = 1.5):
        """Espera aparecer uma das referências. Devolve (ref, pos) ou (None, None)."""
        fim = time.time() + timeout
        primeira = True
        while True:
            self.mover(*NEUTRO)
            if not primeira:
                time.sleep(passo)
            primeira = False
            tela = mascara(self.imagem())
            for ref in refs:
                if ref is None:
                    continue
                pos = procurar(tela, ref)
                if pos:
                    return ref, pos
            if time.time() > fim:
                return None, None

    def esperar_sumir(self, ref: Ref, timeout: float, faixa: tuple) -> bool:
        """Espera a referência sumir da faixa (x0, x1) na altura dela. True se sumiu."""
        fim = time.time() + timeout
        while True:
            if procurar_faixa(mascara(self.imagem()), ref, *faixa) is None:
                return True
            if time.time() > fim:
                return False
            time.sleep(0.3)

    # ---------- agir
    def _xdo(self, *args):
        inicio = time.monotonic()
        subprocess.run(["xdotool", *args], env=self.env, check=True)
        self._medir(f"xdotool {' '.join(args[:2])}", inicio)

    def onde(self) -> tuple[int, int]:
        """Posição do mouse agora."""
        r = subprocess.run(["xdotool", "getmouselocation", "--shell"], env=self.env,
                           capture_output=True, text=True, check=True)
        v = dict(linha.split("=", 1) for linha in r.stdout.split() if "=" in linha)
        return int(v["X"]), int(v["Y"])

    def mover(self, x: int, y: int) -> bool:
        """Leva o mouse até (x, y) e confere que chegou; se não chegar em 2 s, PARA.
        Não usa o --sync do xdotool: com a área de trabalho remota ele às vezes esperava
        ~15 s à toa e depois seguia sem garantir onde o mouse estava.
        Devolve False se o mouse já estava lá (nada a fazer)."""
        inicio = time.monotonic()
        if self.onde() == (x, y):
            return False
        self._xdo("mousemove", str(x), str(y))
        fim = time.time() + 2
        while self.onde() != (x, y):
            if time.time() > fim:
                raise Parada(f"o mouse não chegou em ({x}, {y}): não cliquei")
            time.sleep(0.05)
        self._medir("mover o mouse", inicio)
        return True

    def focar(self):
        self._xdo("windowfocus", "--sync", str(self.janela))

    def clicar_ref(self, ref: Ref, alvo: str | None = None, duplo=False, evitar: tuple = ()):
        """Confere a referência (duas vezes) e clica nela. `evitar`: botões
        parecidos que NÃO podem estar no lugar (ex.: Importar)."""
        pos = self.ver(ref)
        if pos is None:
            raise Parada(f"não encontrei '{ref.nome}' na tela")
        time.sleep(0.3)
        tela = mascara(self.imagem())          # 2ª foto: confere de novo no mesmo lugar
        if procurar(tela, ref, raio=0, perto=pos) is None:
            raise Parada(f"'{ref.nome}' mudou antes do clique")
        for outra in evitar:
            if procurar(tela, outra, raio=6, perto=pos) is not None:
                raise Parada(f"no lugar de '{ref.nome}' parece estar '{outra.nome}': não cliquei")
        x, y = ref.ponto(pos, alvo)
        self.mover(x, y)
        if duplo:
            self._xdo("click", "--repeat", "2", "--delay", "150", "1")
        else:
            self._xdo("click", "1")
        time.sleep(1.0)

    def teclas(self, *teclas):
        self.focar()
        for t in teclas:
            self._xdo("key", "--delay", "120", t)
            time.sleep(0.4)

    def digitar(self, texto: str):
        """Texto comum (nunca senha). Vai pela entrada padrão, não pela linha de comando."""
        self.focar()
        subprocess.run(["xdotool", "type", "--delay", "120", "--file", "-"],
                       input=texto.encode(), env=self.env, check=True)
        time.sleep(0.5)

    def digitar_segredo(self, servico: str, usuario: str):
        senha = keyring.get_password(servico, usuario)
        if not senha:
            raise Parada(f"senha de {servico} não está no cofre")
        self.focar()
        subprocess.run(["xdotool", "type", "--delay", "120", "--file", "-"],
                       input=senha.encode(), env=self.env, check=True)
        senha = None
        time.sleep(0.5)
