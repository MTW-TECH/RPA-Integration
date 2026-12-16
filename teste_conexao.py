#!/usr/bin/env python3
"""Teste 1 do robô do Domínio.

Entra no servidor da MDA numa tela invisível (Xvfb), espera a área de
trabalho carregar, tira uma foto e sai. NÃO abre o Domínio.

A senha vem do cofre de senhas da máquina (serviço "rpa-dominio-mda").
Para guardar a senha uma vez:
    .venv/bin/python -m keyring set rpa-dominio-mda paulo.almeida
"""
import logging
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import keyring
from PIL import ImageChops, ImageGrab

PASTA = Path(__file__).resolve().parent
SERVIDOR = "192.168.0.251"
DOMINIO_AD = "mdafapcontabil.local"
USUARIO = "paulo.almeida"
SERVICO_COFRE = "rpa-dominio-mda"
LARGURA, ALTURA = 1280, 800
ESPERA_MAX_S = 150      # tempo máximo para a área de trabalho aparecer
INTERVALO_S = 5         # intervalo entre fotos de conferência

agora = datetime.now().strftime("%Y%m%d-%H%M%S")
(PASTA / "logs").mkdir(exist_ok=True)
(PASTA / "fotos").mkdir(exist_ok=True)
ARQ_LOG = PASTA / "logs" / f"teste_conexao-{agora}.log"
ARQ_RDP = PASTA / "logs" / f"teste_conexao-{agora}-freerdp.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(ARQ_LOG), logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("teste_conexao")


def tela_livre() -> str:
    for n in range(99, 130):
        if not Path(f"/tmp/.X{n}-lock").exists() and not Path(f"/tmp/.X11-unix/X{n}").exists():
            return f":{n}"
    raise RuntimeError("nenhuma tela virtual livre entre :99 e :129")


def foto(tela: str):
    return ImageGrab.grab(xdisplay=tela)


def parar(proc, nome, espera=10):
    if proc is None or proc.poll() is not None:
        return
    log.info("encerrando %s", nome)
    proc.terminate()
    try:
        proc.wait(timeout=espera)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def main() -> int:
    for prog in ("Xvfb", "xfreerdp3"):
        if not shutil.which(prog):
            log.error("programa não encontrado: %s", prog)
            return 2

    rota = subprocess.run(["ip", "route", "get", SERVIDOR], capture_output=True, text=True).stdout
    if " dev tun" not in rota:
        log.error("VPN da MDA desligada: o caminho até %s não passa pela VPN. Ligue a VPN e rode de novo.", SERVIDOR)
        return 2

    senha = keyring.get_password(SERVICO_COFRE, USUARIO)
    if not senha:
        log.error("senha não está no cofre. Rode: .venv/bin/python -m keyring set %s %s",
                  SERVICO_COFRE, USUARIO)
        return 2

    tela = tela_livre()
    xvfb = rdp = None
    try:
        log.info("abrindo tela invisível %s (%dx%d)", tela, LARGURA, ALTURA)
        xvfb = subprocess.Popen(
            ["Xvfb", tela, "-screen", "0", f"{LARGURA}x{ALTURA}x24", "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        sock = Path(f"/tmp/.X11-unix/X{tela[1:]}")
        for _ in range(50):
            if sock.exists():
                break
            time.sleep(0.2)
        else:
            log.error("a tela invisível não subiu")
            return 1

        env = {k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}
        env["DISPLAY"] = tela
        cmd = [
            "xfreerdp3",
            f"/v:{SERVIDOR}", f"/u:{USUARIO}", f"/d:{DOMINIO_AD}",
            "/from-stdin", "/cert:tofu", "/auth-pkg-list:!kerberos",
            "/timeout:60000", f"/size:{LARGURA}x{ALTURA}", "/bpp:16",
            "-clipboard", "-wallpaper",
        ] + sys.argv[1:]  # opções extras do FreeRDP, só para diagnóstico
        log.info("conectando em %s como %s\\%s", SERVIDOR, DOMINIO_AD, USUARIO)
        with open(ARQ_RDP, "w") as saida:
            rdp = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE,
                                   stdout=saida, stderr=subprocess.STDOUT)
            rdp.stdin.write((senha + "\n").encode())
            rdp.stdin.close()
        senha = None

        inicio = time.time()
        anterior = None
        estavel = 0
        while time.time() - inicio < ESPERA_MAX_S:
            time.sleep(INTERVALO_S)
            if rdp.poll() is not None:
                log.error("a conexão fechou sozinha (código %s). Ver %s", rdp.returncode, ARQ_RDP.name)
                return 1
            img = foto(tela)
            if img.convert("L").getbbox() is None:
                log.info("tela ainda preta (%ds)", time.time() - inicio)
                anterior, estavel = None, 0
                continue
            if anterior is not None and ImageChops.difference(img, anterior).getbbox() is None:
                estavel += 1
            else:
                estavel = 0
            anterior = img
            log.info("tela com imagem, sem mudar há %d conferências (%ds)", estavel, time.time() - inicio)
            if estavel >= 2 and time.time() - inicio >= 25:
                break
        else:
            log.warning("tempo máximo atingido; tirando a foto assim mesmo")

        arq = PASTA / "fotos" / f"conexao-{agora}.png"
        foto(tela).save(arq)
        log.info("foto salva: %s", arq)
        return 0
    finally:
        parar(rdp, "conexão")
        parar(xvfb, "tela invisível", espera=5)
        log.info("fim")


if __name__ == "__main__":
    sys.exit(main())
