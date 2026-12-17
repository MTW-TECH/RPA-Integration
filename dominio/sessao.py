#!/usr/bin/env python3
"""Sessão manual passo a passo no servidor da MDA (para mapear as telas).

Cada ação tira uma foto depois, para conferir antes da próxima.

    python sessao.py abrir [PASTA]         # conecta numa tela invisível e tira foto;
                                           # com PASTA, ela aparece no servidor como tsclient/levdata
    python sessao.py foto NOME             # só tira foto
    python sessao.py clique X Y [duplo]    # clica (ou clica duas vezes) e tira foto
    python sessao.py tecla TECLAS...       # ex.: alt+u  Return  Escape  e tira foto
    python sessao.py fechar                # desconecta e fecha a tela invisível

Não abre nada sozinho: quem decide cada ação é quem roda o comando.
"""
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import keyring
from PIL import ImageChops, ImageGrab

PASTA = Path(__file__).resolve().parent
SERVIDOR = "192.168.0.251"   # SRV-TS (confirmado pelo TI da MDA em 11/12)
DOMINIO_AD = "mdafapcontabil.local"
USUARIO = "paulo.almeida"
SERVICO_COFRE = "rpa-dominio-mda"
LARGURA, ALTURA = 1280, 800
ESTADO = PASTA / ".sessao.json"
FOTOS = PASTA / "fotos" / "sessao"
LOGS = PASTA / "logs"


def ler_estado():
    if not ESTADO.exists():
        sys.exit("nenhuma sessão aberta (rode: python sessao.py abrir)")
    est = json.loads(ESTADO.read_text())
    for nome in ("xvfb", "rdp"):
        try:
            os.kill(est[nome], 0)
        except OSError:
            sys.exit(f"a sessão caiu ({nome} não está rodando). Rode: python sessao.py fechar")
    return est


def foto(tela, nome):
    FOTOS.mkdir(parents=True, exist_ok=True)
    arq = FOTOS / f"{datetime.now():%H%M%S}-{nome}.png"
    ImageGrab.grab(xdisplay=tela).save(arq)
    print("foto:", arq)
    return arq


def esperar_parar(tela, max_s=20):
    """Espera a tela parar de mudar (2 fotos iguais seguidas), até max_s."""
    anterior = None
    fim = time.time() + max_s
    while time.time() < fim:
        time.sleep(1.5)
        img = ImageGrab.grab(xdisplay=tela)
        if anterior is not None and ImageChops.difference(img, anterior).getbbox() is None:
            return
        anterior = img


def xdo(tela, *args):
    env = dict(os.environ, DISPLAY=tela)
    env.pop("WAYLAND_DISPLAY", None)
    subprocess.run(["xdotool", *args], env=env, check=True)


def focar(tela, est):
    xdo(tela, "windowfocus", "--sync", str(est["janela"]))


def abrir(pasta=None):
    if ESTADO.exists():
        sys.exit("já existe uma sessão aberta (rode: python sessao.py fechar)")
    rota = subprocess.run(["ip", "route", "get", SERVIDOR], capture_output=True, text=True).stdout
    if " dev tun" not in rota:
        sys.exit("VPN da MDA desligada. Ligue a VPN e rode de novo.")
    senha = keyring.get_password(SERVICO_COFRE, USUARIO)
    if not senha:
        sys.exit("senha não está no cofre")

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
    LOGS.mkdir(exist_ok=True)
    saida = open(LOGS / f"sessao-{datetime.now():%Y%m%d-%H%M%S}-freerdp.log", "w")
    rdp = subprocess.Popen(
        ["xfreerdp3", f"/v:{SERVIDOR}", f"/u:{USUARIO}", f"/d:{DOMINIO_AD}",
         "/from-stdin", "/cert:tofu", "/auth-pkg-list:!kerberos", "/timeout:60000",
         f"/size:{LARGURA}x{ALTURA}", "/bpp:16", "-clipboard", "-wallpaper"]
        + ([f"/drive:levdata,{Path(pasta).resolve()}"] if pasta else []),
        env=env, stdin=subprocess.PIPE, stdout=saida, stderr=subprocess.STDOUT, start_new_session=True)
    rdp.stdin.write((senha + "\n").encode())
    rdp.stdin.close()
    senha = None

    janela = None
    for _ in range(60):
        time.sleep(1)
        if rdp.poll() is not None:
            xvfb.terminate()
            sys.exit(f"a conexão fechou (código {rdp.returncode}); ver o log em logs/")
        r = subprocess.run(["xdotool", "search", "--class", "xfreerdp"], env=env,
                           capture_output=True, text=True)
        if r.stdout.strip():
            janela = int(r.stdout.split()[0])
            break
    ESTADO.write_text(json.dumps({"tela": tela, "xvfb": xvfb.pid, "rdp": rdp.pid, "janela": janela}))
    # espera a área de trabalho aparecer e parar de mudar
    time.sleep(10)
    esperar_parar(tela, max_s=60)
    foto(tela, "abrir")


def fechar():
    if not ESTADO.exists():
        print("nenhuma sessão aberta")
        return
    est = json.loads(ESTADO.read_text())
    for nome in ("rdp", "xvfb"):
        try:
            os.kill(est[nome], signal.SIGTERM)
        except OSError:
            pass
    time.sleep(3)
    for nome in ("rdp", "xvfb"):
        try:
            os.kill(est[nome], signal.SIGKILL)
        except OSError:
            pass
    ESTADO.unlink()
    print("sessão fechada (desconectada; nada foi encerrado no servidor)")


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "abrir":
        return abrir(args[0] if args else None)
    if cmd == "fechar":
        return fechar()
    est = ler_estado()
    tela = est["tela"]
    if cmd == "foto":
        foto(tela, args[0] if args else "foto")
    elif cmd == "clique":
        x, y = int(args[0]), int(args[1])
        duplo = len(args) > 2 and args[2] == "duplo"
        xdo(tela, "mousemove", "--sync", str(x), str(y))
        if duplo:
            xdo(tela, "click", "--repeat", "2", "--delay", "150", "1")
        else:
            xdo(tela, "click", "1")
        time.sleep(2)
        esperar_parar(tela)
        foto(tela, f"clique-{x}-{y}{'-duplo' if duplo else ''}")
    elif cmd == "mover":
        # só posiciona o mouse e tira foto ampliada do ponto (não clica)
        x, y = int(args[0]), int(args[1])
        xdo(tela, "mousemove", "--sync", str(x), str(y))
        time.sleep(1.5)
        img = ImageGrab.grab(xdisplay=tela)
        caixa = (max(x - 120, 0), max(y - 40, 0), min(x + 120, LARGURA), min(y + 40, ALTURA))
        zoom = img.crop(caixa).resize(((caixa[2] - caixa[0]) * 3, (caixa[3] - caixa[1]) * 3))
        FOTOS.mkdir(parents=True, exist_ok=True)
        arq = FOTOS / f"{datetime.now():%H%M%S}-mover-{x}-{y}-zoom.png"
        zoom.save(arq)
        print("foto ampliada:", arq)
    elif cmd == "clicar-aqui":
        # clica onde o mouse já está (depois de conferir com "mover")
        xdo(tela, "click", "1")
        time.sleep(2)
        esperar_parar(tela)
        foto(tela, "clicar-aqui")
    elif cmd == "digitar":
        # texto comum (nunca senha)
        focar(tela, est)
        env = dict(os.environ, DISPLAY=tela)
        env.pop("WAYLAND_DISPLAY", None)
        subprocess.run(["xdotool", "type", "--delay", "120", "--file", "-"],
                       input=args[0].encode(), env=env, check=True)
        time.sleep(1)
        foto(tela, "digitar")
    elif cmd == "digitar-senha":
        # digita a senha do cofre: python sessao.py digitar-senha SERVICO USUARIO
        senha = keyring.get_password(args[0], args[1])
        if not senha:
            sys.exit("senha não está no cofre")
        focar(tela, est)
        env = dict(os.environ, DISPLAY=tela)
        env.pop("WAYLAND_DISPLAY", None)
        subprocess.run(["xdotool", "type", "--delay", "120", "--file", "-"],
                       input=senha.encode(), env=env, check=True)
        senha = None
        time.sleep(1)
        foto(tela, "digitar-senha")
    elif cmd == "tecla":
        focar(tela, est)
        for t in args:
            xdo(tela, "key", "--delay", "120", t)
            time.sleep(0.5)
        time.sleep(1.5)
        esperar_parar(tela)
        foto(tela, "tecla-" + "_".join(a.replace("+", "-") for a in args))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
