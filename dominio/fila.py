#!/usr/bin/env python3
"""Fila da tela "Robô do Domínio" (Gestão de Cadastros): o robô roda os pedidos feitos lá.

    python fila.py                 # uma passada: os pedidos em aberto, do mais antigo ao mais novo
    python fila.py --simular       # só mostra a fila e o que faria: não avisa a tela nem conecta
    python fila.py --pedido 12     # só esse pedido
    python fila.py --destravar     # depois de conferir o motivo da trava (ver abaixo)

Cada pedido: avisa "rodando" -> exporta e organiza (robo.py rodar --sozinho) -> envia ao Lev Notas
só as notas do período pedido -> avisa "concluido" com quantas notas, ou "erro" / "aguardando_foto"
com o motivo. Período que passa de um mês vira um pedaço por mês (o robô organiza por mês), cada
um na sua sessão.

Cuidado: qualquer coisa fora do normal faz a fila TRAVAR e esperar alguém.
- O robô parou: o pedido fica "erro" (ou "aguardando_foto", empresa nova) e as próximas passadas
  não conectam no servidor (o Domínio pode ter ficado aberto lá) até alguém conferir e destravar.
- Pedido "rodando" no começo da passada: a execução anterior morreu no meio (ex.: a EC2 desligou).
  Vira "erro" e a fila trava.
- Empresa nova com foto esperando aprovação: nem conecta; avisa "aguardando_foto" e trava.
- Envio que parou no meio (API fora do ar, login recusado): "erro" e trava.
- Pedido cancelado na tela no meio: o robô termina o pedaço que está no servidor e não envia nada.
- Uma passada por vez (trava de arquivo) e nenhuma com sessão aberta (sessao.py / robo.py à mão).

Login: o mesmo do envio ([api] do config.toml). A API só aceita estas rotas do e-mail do robô.
"""
import argparse
import fcntl
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import envio_api
import robo
from remoto import Sessao

ROTA_FILA = "/gestaocadastros/robo-dominio/fila"
ROTA_SITUACAO = "/gestaocadastros/robo-dominio/pedidos/{id}/situacao"
DOCUMENTOS = ("nfe", "nfse", "cte")              # os da tela (a ordem vem do pedido: a da PO)
EM_ABERTO = ("aguardando", "rodando", "aguardando_foto")
DIAS_NO_MAXIMO = 31                              # o mesmo limite da tela
TAMANHO_MENSAGEM = 480                           # a API guarda até 500
ARQ_TRAVA = "fila-travada.json"
ARQ_UMA_POR_VEZ = "fila.lock"
MSG_FOTO = ("Empresa nova no robô: a foto do nome dela no Domínio precisa ser aprovada pela equipe. "
            "Depois disso o robô tenta de novo.")
MSG_ORFAO = ("A execução anterior parou no meio (ex.: servidor desligado). A equipe confere; "
             "depois é só pedir de novo.")


class ErroDaFila(Exception):
    """As rotas da fila não responderam como esperado: a passada para."""


class PedidoEncerrado(Exception):
    """O pedido foi cancelado (ou já terminou) na tela."""


@dataclass
class Pedido:
    id: int
    cnpj: str
    codigo: str                                  # código da empresa no Domínio
    de: date
    ate: date
    documentos: list
    situacao: str


def ler_pedido(d: dict) -> Pedido:
    """Pedido da fila, conferido de novo aqui (o robô só roda o que entende). Erro: ValueError."""
    def inteiro(valor):
        return valor if isinstance(valor, int) and not isinstance(valor, bool) else None

    cnpj, codigo = d.get("cnpj"), inteiro(d.get("codigoDominio"))
    if not isinstance(cnpj, str) or not re.fullmatch(r"\d{14}", cnpj):
        raise ValueError("CNPJ inválido")
    if codigo is None or not 1 <= codigo <= 999999:
        raise ValueError("código da empresa no Domínio inválido")
    try:
        de, ate = date.fromisoformat(d.get("de")), date.fromisoformat(d.get("ate"))
    except (TypeError, ValueError):
        raise ValueError("período inválido") from None
    if de > ate or (ate - de).days + 1 > DIAS_NO_MAXIMO:
        raise ValueError("período inválido")
    docs = d.get("documentos")
    if (not isinstance(docs, list) or not docs or len(set(docs)) != len(docs)
            or any(x not in DOCUMENTOS for x in docs)):
        raise ValueError("documentos inválidos")
    if d.get("situacao") not in EM_ABERTO:
        raise ValueError("situação inesperada")
    return Pedido(d["id"], cnpj, str(codigo), de, ate, list(docs), d["situacao"])


def pedacos_por_mes(de: date, ate: date) -> list[tuple[date, date]]:
    """[(de, ate)] dentro de um mês cada: 25/11-05/12 -> 25/11-30/11 e 01/12-05/12."""
    pedacos, inicio = [], de
    while inicio <= ate:
        proximo = date(inicio.year + inicio.month // 12, inicio.month % 12 + 1, 1)
        fim = min(ate, date.fromordinal(proximo.toordinal() - 1))
        pedacos.append((inicio, fim))
        inicio = proximo
    return pedacos


def _codigo_do_erro(texto: str) -> str | None:
    erro = envio_api._json(texto).get("error")
    return erro.get("code") if isinstance(erro, dict) else None


class Tela:
    """As rotas do robô na API: a fila e a situação de cada pedido."""

    def __init__(self, api: envio_api.Api):
        self.api = api

    def fila(self) -> list:
        http, texto = self.api.chamar("GET", ROTA_FILA)
        pedidos = envio_api._json(texto).get("pedidos")
        if http != 200 or not isinstance(pedidos, list):
            raise ErroDaFila(f"fila: HTTP {http} {_codigo_do_erro(texto) or envio_api._curta(texto, 120)}")
        return pedidos

    def em_aberto(self, id_pedido: int) -> bool:
        return any(isinstance(p, dict) and p.get("id") == id_pedido for p in self.fila())

    def avisar(self, id_pedido: int, situacao: str, **campos):
        corpo = {"situacao": situacao, **{k: v for k, v in campos.items() if v is not None}}
        if isinstance(corpo.get("mensagem"), str):
            corpo["mensagem"] = corpo["mensagem"][:TAMANHO_MENSAGEM]
        http, texto = self.api.chamar("PUT", ROTA_SITUACAO.format(id=id_pedido), corpo)
        if http == 200:
            return
        codigo = _codigo_do_erro(texto)
        if codigo in ("exportacao_encerrada", "exportacao_nao_encontrada"):
            raise PedidoEncerrado(codigo)
        raise ErroDaFila(f"situação '{situacao}' do pedido {id_pedido}: HTTP {http} "
                         f"{codigo or envio_api._curta(texto, 120)}")


def rodar_robo(cfg: dict, pedido: Pedido, de: date, ate: date, execucao_id: str) -> robo.Robo:
    """Um pedaço do pedido no robô, com as mesmas conferências do robo.py rodar. Sem envio."""
    ap = robo.criar_parser()
    args = ap.parse_args(["rodar", "--empresa", pedido.codigo, "--cnpj", pedido.cnpj,
                          "--de", de.isoformat(), "--ate", ate.isoformat(),
                          "--documentos", ",".join(pedido.documentos),
                          "--sozinho", "--execucao-id", execucao_id])
    robo.conferir_rodar(ap, args, cfg)
    r = robo.Robo(cfg, args)
    try:
        r.rodar()
    except BaseException:
        if r.s:                                 # erro fora do previsto: não deixa a conexão pendurada
            try:
                r.s.desconectar()
            except Exception:
                pass
        raise
    return r


def chaves_do_lote(processado: Path, lote_id: str) -> set:
    """Chaves das notas de um lote (inclusive as que já vieram antes: duplicadas)."""
    manifesto = json.loads((processado / "manifestos" / f"{lote_id}.json").read_text(encoding="utf-8"))
    return {item["chave"] for item in manifesto["itens"] if item.get("chave")}


def texto_do_envio(resumo: dict) -> str | None:
    """O que a tela mostra além dos números: o que não entrou agora."""
    enviadas = resumo.get("enviada", 0) + resumo.get("cancelada", 0)
    partes = [(resumo.get("ja_existia", 0), "já estavam no Lev Notas"),
              (resumo.get("recusada", 0), "recusadas pela API"),
              (resumo.get("erro", 0), "com erro na API")]
    resto = resumo.get("pendentes", 0) - enviadas - sum(n for n, _ in partes)
    partes.append((resto, "não enviadas agora (regras do envio: ex. CT-e e NFS-e de saída)"))
    return "; ".join(f"{n} {o_que}" for n, o_que in partes if n > 0) or None


class Fila:
    def __init__(self, cfg: dict, tela: Tela, *, rodar=rodar_robo, enviar=envio_api.enviar):
        self.cfg, self.tela = cfg, tela
        self.rodar, self.enviar = rodar, enviar
        self.dados: Path = cfg["dados"]["pasta"]
        self.processado = self.dados / "processado"
        self.log = robo.pp.LogJson(self.dados / "logs-robo" / "fila.jsonl")

    # ---------------------------------------------------------------- trava
    def trava(self) -> dict | None:
        arq = self.dados / ARQ_TRAVA
        return json.loads(arq.read_text(encoding="utf-8")) if arq.exists() else None

    def travar(self, motivo: str, pedido: int | None = None):
        self.dados.mkdir(parents=True, exist_ok=True, mode=0o700)
        conteudo = {"motivo": motivo, "pedido": pedido, "quando": datetime.now().isoformat(timespec="seconds")}
        fd = os.open(self.dados / ARQ_TRAVA, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(conteudo, f, ensure_ascii=False, indent=1)
        self.log("fila", "travada", pedido=pedido, erro=motivo)
        print(f"FILA TRAVADA: {motivo}\n(depois de conferir: python fila.py --destravar)", flush=True)

    def foto_esperando(self, codigo: str) -> list:
        return sorted((self.dados / "referencias-empresas" / "candidatas").glob(f"{codigo}-*.png"))

    # ---------------------------------------------------------------- passada
    def passada(self, *, so_pedido: int | None = None, simular: bool = False) -> int:
        """0: tudo certo (mesmo sem pedidos); 1: não rodou (travada, sessão aberta); 2: travou agora."""
        trava = self.trava()
        if trava and not simular:
            print(f"fila travada desde {trava.get('quando')}: {trava.get('motivo')}\n"
                  "(depois de conferir: python fila.py --destravar)")
            return 1
        if Sessao.estado_salvo() and not simular:
            print("há uma sessão do robô aberta (sessao.py ou robo.py à mão): a fila não conecta. "
                  "Fechar com 'python sessao.py fechar' quando terminar.")
            return 1
        pedidos = self.tela.fila()
        if so_pedido is not None:
            pedidos = [p for p in pedidos if isinstance(p, dict) and p.get("id") == so_pedido]
            if not pedidos:
                print(f"o pedido {so_pedido} não está em aberto na fila")
                return 1
        if simular:
            return self.mostrar(pedidos)
        self.log("passada", "inicio", pedidos=len(pedidos))
        for bruto in pedidos:
            if not self.atender(bruto):
                self.log("passada", "fim", erro="fila travada")
                return 2
        self.log("passada", "fim")
        return 0

    def mostrar(self, pedidos: list) -> int:
        if not pedidos:
            print("fila vazia")
        trava = self.trava()
        if trava:
            print(f"(a fila está travada: {trava.get('motivo')})")
        for bruto in pedidos:
            try:
                p = ler_pedido(bruto)
            except ValueError as e:
                print(f"pedido {bruto.get('id')}: {e} (viraria erro)")
                continue
            pedacos = pedacos_por_mes(p.de, p.ate)
            if p.situacao == "rodando":
                plano = "estava rodando: viraria erro e a fila travaria"
            elif self.foto_esperando(p.codigo):
                plano = "foto da empresa esperando aprovação: aguardando_foto, sem conectar"
            else:
                plano = " + ".join(f"{a:%d/%m}-{b:%d/%m}" for a, b in pedacos)
                plano = f"rodaria {len(pedacos)} pedaço(s): {plano}, depois enviaria só esse período"
            print(f"pedido {p.id}: empresa {p.codigo} ({p.cnpj}) {p.de:%d/%m/%Y}-{p.ate:%d/%m/%Y} "
                  f"{','.join(p.documentos)} [{p.situacao}] -> {plano}")
        return 0

    def atender(self, bruto) -> bool:
        """Um pedido. False: a fila travou (a passada para)."""
        id_pedido = bruto.get("id") if isinstance(bruto, dict) else None
        if not isinstance(id_pedido, int) or isinstance(id_pedido, bool):
            raise ErroDaFila(f"pedido sem número na fila: {str(bruto)[:80]}")
        try:
            p = ler_pedido(bruto)
        except ValueError as e:                      # dado estranho: não roda; nada mudou no servidor
            self.log("pedido", "invalido", pedido=id_pedido, erro=str(e))
            return self.encerrar_sem_rodar(id_pedido, bruto.get("situacao"), f"Pedido inválido para o robô: {e}.")
        self.log("pedido", "inicio", pedido=p.id, empresa=p.codigo, cnpj=p.cnpj, de=p.de.isoformat(),
                 ate=p.ate.isoformat(), documentos=",".join(p.documentos), situacao=p.situacao)
        print(f"== pedido {p.id}: empresa {p.codigo} {p.de:%d/%m/%Y}-{p.ate:%d/%m/%Y} {','.join(p.documentos)}",
              flush=True)

        if p.situacao == "rodando":                  # ninguém está rodando agora (uma passada por vez)
            self.travar(f"o pedido {p.id} estava 'rodando' no começo da passada (execução anterior morreu "
                        "no meio?): conferir a sessão no servidor (Domínio aberto?) e a pasta do robô lá", p.id)
            self.avisar_fim(p.id, "erro", mensagem=MSG_ORFAO)
            return False

        execucao = f"p{p.id}-{datetime.now():%Y%m%d-%H%M%S}"
        try:
            self.tela.avisar(p.id, "rodando", execucao=execucao)
        except PedidoEncerrado:
            self.log("pedido", "cancelado", pedido=p.id, erro="encerrado antes de começar")
            return True

        if self.foto_esperando(p.codigo):            # não adianta conectar: pararia na troca de empresa
            self.travar(f"a foto da empresa {p.codigo} espera aprovação: conferir e "
                        f"'python robo.py aprovar-empresa {p.codigo}'", p.id)
            self.avisar_fim(p.id, "aguardando_foto", mensagem=MSG_FOTO)
            return False

        try:
            return self.executar(p, execucao)
        except (ErroDaFila, envio_api.ErroFatal):     # a API da fila caiu: o pedido fica "rodando" e a
            raise                                    # próxima passada trava a fila por ele
        except (Exception, SystemExit) as e:          # fora do previsto: não deixa o pedido "rodando"
            self.travar(f"falha inesperada no pedido {p.id} (execução {execucao}): {type(e).__name__}: {e}", p.id)
            self.avisar_fim(p.id, "erro", mensagem=f"Falha inesperada do robô: {type(e).__name__}: {e}")
            return False

    def executar(self, p: Pedido, execucao: str) -> bool:
        """Exporta (um pedaço por mês), confere se não foi cancelado, envia e avisa o fim."""
        pedacos = pedacos_por_mes(p.de, p.ate)
        exportadas, chaves = 0, set()
        for n, (de, ate) in enumerate(pedacos, 1):
            if n > 1 and not self.tela.em_aberto(p.id):
                self.log("pedido", "cancelado", pedido=p.id, erro=f"cancelado antes do pedaço {n}: nada enviado")
                print(f"pedido {p.id} cancelado na tela: parei antes do pedaço {n}, sem enviar")
                return True
            execucao_n = execucao if len(pedacos) == 1 else f"{execucao}-m{n}"
            r = self.rodar(self.cfg, p, de, ate, execucao_n)
            if r.parada is not None:
                foto = isinstance(r.parada, robo.FotoNova)
                self.travar(f"o robô parou no pedido {p.id} (execução {execucao_n}): {r.parada}", p.id)
                self.avisar_fim(p.id, "aguardando_foto" if foto else "erro",
                                mensagem=MSG_FOTO if foto else f"O robô parou: {r.parada}",
                                notasExportadas=exportadas or None)
                return False
            for nome, res in r.por_empresa.get(p.codigo, {}).items():
                if nome.endswith("_lote"):
                    exportadas += res.get("total", 0)
                    chaves |= chaves_do_lote(self.processado, res["lote_id"])

        if not self.tela.em_aberto(p.id):
            self.log("pedido", "cancelado", pedido=p.id, erro="cancelado durante a exportação: nada enviado",
                     exportadas=exportadas)
            print(f"pedido {p.id} cancelado na tela durante a exportação: notas organizadas, nada enviado")
            return True

        resumo = {}
        if chaves:
            resumo = self.enviar(self.processado, p.cnpj, self.tela.api, execucao_id=execucao, chaves=chaves)
        enviadas = resumo.get("enviada", 0) + resumo.get("cancelada", 0)
        self.log("pedido", "enviado", pedido=p.id, exportadas=exportadas, envio=json.dumps(resumo))
        print(f"pedido {p.id}: {exportadas} notas exportadas; envio {json.dumps(resumo, ensure_ascii=False)}")
        if "parado" in resumo:
            self.travar(f"o envio do pedido {p.id} parou: {resumo['parado']}", p.id)
            self.avisar_fim(p.id, "erro", notasExportadas=exportadas, notasEnviadas=enviadas,
                            mensagem=f"Notas exportadas, mas o envio parou: {resumo['parado']}")
            return False
        self.avisar_fim(p.id, "concluido", notasExportadas=exportadas, notasEnviadas=enviadas,
                        mensagem=texto_do_envio(resumo) if exportadas else "Nenhuma nota no período.")
        self.log("pedido", "concluido", pedido=p.id)
        return True

    def avisar_fim(self, id_pedido: int, situacao: str, **campos):
        try:
            self.tela.avisar(id_pedido, situacao, **campos)
        except PedidoEncerrado:                      # cancelado na tela enquanto rodava
            self.log("pedido", "cancelado", pedido=id_pedido, erro=f"encerrado na tela; não avisei {situacao}")

    def encerrar_sem_rodar(self, id_pedido: int, situacao, mensagem: str) -> bool:
        try:
            if situacao != "rodando":
                self.tela.avisar(id_pedido, "rodando")
            self.tela.avisar(id_pedido, "erro", mensagem=mensagem)
        except PedidoEncerrado:
            pass
        return True


def destravar(dados: Path) -> int:
    arq = dados / ARQ_TRAVA
    if not arq.exists():
        print("a fila não está travada")
        return 0
    trava = json.loads(arq.read_text(encoding="utf-8"))
    arq.unlink()
    print(f"fila destravada (estava: {trava.get('motivo')})")
    robo.pp.LogJson(dados / "logs-robo" / "fila.jsonl")("fila", "destravada", erro=trava.get("motivo"))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    qual = ap.add_mutually_exclusive_group()
    qual.add_argument("--simular", action="store_true", help="só mostra a fila e o que faria")
    qual.add_argument("--destravar", action="store_true", help="tira a trava (depois de conferir o motivo)")
    ap.add_argument("--pedido", type=int, help="só esse pedido")
    args = ap.parse_args(argv)
    cfg = robo.carregar_config()
    if "api" not in cfg:
        ap.error("a fila precisa da seção [api] no config.toml")
    dados: Path = cfg["dados"]["pasta"]
    if args.destravar:
        return destravar(dados)
    if args.simular:
        return Fila(cfg, Tela(envio_api.criar_api(cfg))).passada(so_pedido=args.pedido, simular=True)
    dados.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(dados / ARQ_UMA_POR_VEZ, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("outra passada da fila está rodando: saí sem fazer nada")
            return 1
        fila = Fila(cfg, Tela(envio_api.criar_api(cfg)))
        try:
            return fila.passada(so_pedido=args.pedido)
        except (ErroDaFila, envio_api.ErroFatal) as e:
            fila.log("passada", "parado", erro=str(e))
            print(f"PAREI: {e}")
            return 2
    finally:
        os.close(fd)


if __name__ == "__main__":
    sys.exit(main())
