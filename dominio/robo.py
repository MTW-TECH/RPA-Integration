#!/usr/bin/env python3
"""Robô de exportação de NF-e (e CT-e e NFS-e) do Domínio (MDA): o caminho inteiro.

    python robo.py rodar --empresa 644 --cnpj 11222333000181 --de 2026-11-03 --ate 2026-11-03
    python robo.py rodar --empresas 644:11222333000181,15:44555666000199 --de ... --ate ...
    python robo.py rodar ... --documentos nfe,cte   # em cada empresa: NF-e e depois CT-e
    python robo.py rodar ... --documentos nfe,nfse,cte   # a ordem da PO (16/12)
    python robo.py preparar-servidor         # cria a pasta do robô no servidor (uma vez)

Passos: conectar → conferir a pasta do robô no servidor → abrir o Domínio → login →
para cada empresa: trocar de empresa → abrir a tela de NF-e → preencher período e
pasta → para cada direção (entradas, saídas, canceladas): exportar, copiar para cá,
conferir e só então apagar no servidor → deixar a tela como estava → fechar a tela
de NF-e → (com --documentos nfe,cte: o mesmo na tela de CT-e, passos com "_cte"; com nfse,
na tela de NFS-e, passos com "_nfse") → depois de todas: fechar o Domínio → organizar as
notas de cada empresa.
NFS-e: o robô marca "Padrão Nacional" no Tipo de Arquivo (e devolve o que estava); entradas =
"NFS-e de serviço tomado", saídas = "prestado", canceladas = "NFS-e cancelada".
Cada empresa tem a sua pasta de troca (compartilhada/<código>): as notas não se misturam.
Os lotes de CT-e e NFS-e têm nome próprio (cte_entradas, nfse_saidas...).

Antes de cada clique o robô confere o botão por imagem (referencias/). Se algo
sair do esperado ele tira foto e PARA, sem tentar adivinhar.
- Acompanhado (padrão): deixa a sessão aberta para olharmos (sessao.py foto/fechar).
- Com --sozinho: desconecta depois da foto.

Opções para acompanhar passo a passo:
    --parar-antes-de PASSO      para (sessão aberta) antes do passo
    --anexar --a-partir-de PASSO  continua numa sessão já aberta
Com várias empresas, --a-partir-de vale para a 1ª da lista; as outras começam do
início (trocar_empresa). Para retomar no meio, passe só as empresas que faltam.
Se a conexão cair no meio de uma transferência: reabrir a sessão (sessao.py abrir) e
    --anexar --a-partir-de transferir --direcoes <a que caiu>,<as que faltam>
    (na tela de CT-e: --a-partir-de transferir_cte; na de NFS-e: transferir_nfse)
"""
import argparse
import dataclasses
import json
import re
import shutil
import sys
import time
import tomllib
import zipfile
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

from PIL import Image

import envio_api
import pos_processamento as pp
from remoto import (Parada, Ref, Sessao, carregar_refs, mascara, nota, procurar, procurar_coluna,
                    ref_fixa)

PASTA = Path(__file__).resolve().parent
DIRECOES = ("entradas", "saidas", "canceladas")
DOCUMENTOS = ("nfe", "cte", "nfse")                    # telas da Importação API que o robô sabe usar
NOME_DOC = {"nfe": "NF-e", "cte": "CT-e", "nfse": "NFS-e"}
MENU_DOC = {"nfe": "menu_nfe", "cte": "menu_cte", "nfse": "menu_nfse"}
PASSOS_ABRIR = ("conectar", "conferir_pasta_servidor", "abrir_dominio", "login")
# passos de cada tela, na ordem (os da NF-e têm os nomes de antes do CT-e)
PASSOS_DOC = {"nfe": ("abrir_nfe", "preencher", "exportar", "restaurar_tela", "fechar_nfe"),
              "cte": ("abrir_cte", "preencher_cte", "exportar_cte", "restaurar_tela_cte", "fechar_cte"),
              "nfse": ("abrir_nfse", "preencher_nfse", "exportar_nfse", "restaurar_tela_nfse", "fechar_nfse")}
DOC_DO_PASSO = {p: doc for doc, passos in PASSOS_DOC.items() for p in passos}
PASSOS_EXPORTAR = ("exportar", "exportar_cte", "exportar_nfse")   # um por direção, cada um seguido de transferir
RETOMAR = {"transferir": "exportar", "transferir_cte": "exportar_cte", "transferir_nfse": "exportar_nfse"}
PASSOS_EMPRESA = ("trocar_empresa",) + PASSOS_DOC["nfe"]   # o padrão (--documentos nfe)
PASSOS_SEM_SERVIDOR = ("posprocessar", "enviar")      # rodam aqui, com a sessão já fechada
PASSOS = (PASSOS_ABRIR + PASSOS_EMPRESA + PASSOS_DOC["cte"] + PASSOS_DOC["nfse"] + ("fechar",)
          + PASSOS_SEM_SERVIDOR)
# telas em que o clique no meio da data cai no ano (16/12: virou 01/11/1611): clica no começo e aperta Home
DATA_NO_COMECO = ("cte", "nfse")
TIPOS_ARQUIVO_NFSE = ("api", "nacional")              # "Tipo de Arquivo" da tela de NFS-e
# Padrão Nacional (decidido pelo Paulo, 16/12): trouxe 9 NFS-e da LevData (nov) contra 2 do Padrão API,
# com chave de 50 dígitos e no layout que a rota upload-nfse-nacional da API lê
TIPO_NFSE = "nacional"
CAIXA_CABECALHO = (980, 70, 1266, 92)     # "NOME - CÓDIGO" no alto, à direita
AREA_LISTA = (412, 289, 850, 690)         # linhas da lista da Troca de empresas
FAIXA_CODIGO = (414, 450)                 # começo da linha, sem texto: todo azul só na linha selecionada
ALTURA_LINHA = 18
AREA_SEM_BARRA = 760                      # altura da tela acima da barra de tarefas do Windows
LIMITE_EXECUTAR = 250                     # a janela Executar aceita até 259 letras
LIMITE_ARQUIVO = 1000                     # comando dentro de um .cmd (o Windows aceita bem mais)
CONFERIR_S = 0.5                          # de quanto em quanto tempo olha se a resposta do servidor chegou
CONFERENCIAS_IGUAIS = 2                   # ... e quantas vezes seguidas ela tem que estar igual (1 s parada)
FAIXA_BARRA = (380, 1040)                 # onde procurar o ícone da janela do comando na barra de tarefas
# só escreve "ok" na nossa pasta compartilhada: confere que o servidor a enxerga
COMANDO_PONTE = "cmd /c echo ok> \\\\tsclient\\levdata\\controle\\ponte.txt"
# modo 'arquivo': confere que o servidor roda um .cmd da nossa pasta (também só escreve "ok" nela)
COMANDO_TESTE_ARQUIVO = "cmd /c echo ok> \\\\tsclient\\levdata\\controle\\arquivo-ok.txt"
TENTATIVAS_PONTE = 2                      # 1 conexão + 1 reconexão
CENTRO_RADIO = (7, 7)                     # do canto da imagem radio_marcado até o centro do círculo


class FotoNova(Parada):
    """Empresa nova: a foto do nome dela no Domínio espera alguém aprovar (aprovar-empresa)."""


def carregar_config(arquivo: Path = PASTA / "config.toml") -> dict:
    cfg = tomllib.loads(arquivo.read_text(encoding="utf-8"))
    cfg["dados"]["pasta"] = Path(cfg["dados"]["pasta"]).expanduser()
    if not re.fullmatch(r"[A-Za-z]:\\[\w.\\-]+", cfg["dominio"]["pasta_servidor"]):
        raise SystemExit("pasta_servidor deve ser um caminho do Windows sem espaços")
    return cfg


def linha_selecionada(img: Image.Image) -> tuple | None:
    """Caixa da linha azul (selecionada) da Troca de empresas, onde ela estiver na lista.

    Código pequeno (ex.: 15) não rola a lista: a linha fica no meio, não no topo.
    Nenhuma, mais de uma ou faixa de altura estranha = None (não dá para conferir)."""
    x0, y0, x1, y1 = AREA_LISTA
    a, b = FAIXA_CODIGO
    px = img.convert("RGB").load()

    def azul(c):
        return c[2] > 180 and c[0] < 60 and 90 < c[1] < 160

    ys = [y for y in range(y0, y1) if sum(azul(px[x, y]) for x in range(a, b)) >= 0.9 * (b - a)]
    if not ys or ys[-1] - ys[0] + 1 != len(ys) or not 16 <= len(ys) <= 20:
        return None
    return (x0, ys[0], x1, ys[0] + ALTURA_LINHA)


def cnpj_das_notas(lotes) -> tuple[list[str], int]:
    """CNPJ(s) que aparecem em TODAS as notas dos lotes (emitente ou destinatário).

    Serve para empresa nova sem CNPJ conhecido: a empresa está em toda nota dela,
    seja vendendo (emitente) ou comprando (destinatário). Devolve (candidatos, nº de notas)."""
    comum, n = None, 0
    eventos = set()
    for doc in documentos(lotes):
        if doc.tipo in pp.TIPOS_NOTA:
            n += 1
            comum = cnpjs_da_nota(doc) if comum is None else comum & cnpjs_da_nota(doc)
        else:
            eventos.add(doc.chave[6:20])               # cancelamento: CNPJ de quem emitiu a nota
    if comum is None:                                  # só eventos (ou nada)
        return sorted(eventos), 0
    return sorted(comum), n


def notas_com_cnpj(lotes, cnpj: str) -> tuple[int, int]:
    """Quantas notas (NF-e e CT-e) dos lotes têm o CNPJ, de quantas.
    Com várias empresas na mesma sessão: confere que as notas são mesmo da empresa."""
    com = n = 0
    for doc in documentos(lotes):
        if doc.tipo in pp.TIPOS_NOTA:
            n += 1
            com += cnpj in cnpjs_da_nota(doc)
    return com, n


def documentos(lotes):
    for lote in lotes:
        for _nome, conteudo, erro in pp.ler_lote(lote):
            if erro or conteudo is None:
                continue
            try:
                doc = pp.validar(conteudo)
            except pp.XmlInvalido:
                continue
            yield doc


def cnpjs_da_nota(doc) -> set:
    """Emitente e destinatário; no CT-e, também remetente, expedidor, recebedor e tomador."""
    return {c for c in (doc.cnpj_emitente, doc.doc_destinatario, *doc.participantes)
            if re.fullmatch(r"\d{14}", c or "")}


def nome_lote(doc: str, direcao: str) -> str:
    """Nome do lote na pasta da empresa: 'entradas' (NF-e, como antes), 'cte_entradas' ou 'nfse_entradas'."""
    return direcao if doc == "nfe" else f"{doc}_{direcao}"


def documento_do_passo(passo: str | None) -> str | None:
    """De qual tela é o passo (ex.: 'exportar_cte:saidas' -> 'cte'); None se não for de tela."""
    if not passo:
        return None
    base = passo.split(":")[0]
    base = RETOMAR.get(base, base)
    return DOC_DO_PASSO.get(base)


def recorte_caminho(img: Image.Image, campo) -> Image.Image:
    x, y = campo
    return img.convert("RGB").crop((x - 201, y - 6, x + 204, y + 7))


def mesmo_caminho(a: Image.Image, b: Image.Image) -> bool:
    """Os dois recortes do Caminho mostram o mesmo texto? (até 1 px de deslocamento)"""
    ma = mascara(a)
    mb = mascara(b.crop((2, 1, b.width - 2, b.height - 1)))
    return min(nota(ma, mb, dx, dy) for dx in range(0, 5) for dy in range(0, 3)) <= 0.05


NOTAS = ("todas", "somente")


def ler_notas(img: Image.Image, refs: dict, doc: str = "nfe") -> str | None:
    """Valor do campo Notas da janela de NF-e (CT-e, NFS-e): 'todas', 'somente' ou None (lista aberta ou ilegível)."""
    m = mascara(img)
    janela = refs[f"{doc}_janela"]
    pos = procurar(m, janela)
    if pos is None:
        return None
    dx, dy = pos[0] - janela.x, pos[1] - janela.y

    def no_lugar(nome):
        r = refs[nome]
        return procurar(m, r, raio=4, perto=(r.x + dx, r.y + dy)) is not None

    if no_lugar(f"{doc}_lista_notas"):
        return None
    achou = [valor for valor in NOTAS if no_lugar(f"{doc}_notas_{valor}")]
    return achou[0] if len(achou) == 1 else None


class Robo:
    doc = "nfe"                                        # tela da vez ("nfe", "cte", "nfse"); muda a cada passo de tela

    def __init__(self, cfg: dict, args):
        self.cfg, self.args = cfg, args
        self.refs = carregar_refs()
        self.dados: Path = cfg["dados"]["pasta"]
        if args.anexar and not args.execucao_id:      # continua a execução que abriu a sessão
            args.execucao_id = Sessao.estado_salvo().get("execucao_id")
        self.execucao_id = args.execucao_id or datetime.now().strftime("%Y%m%d-%H%M%S")
        self.pasta_exec = self.dados / "execucoes" / self.execucao_id
        self.compartilhada = self.pasta_exec / "compartilhada"   # vira \\tsclient\levdata no servidor
        self.controle = self.compartilhada / "controle"
        self.fotos = self.pasta_exec / "fotos"
        self.empresas = self.dados / "referencias-empresas"
        # [(código no Domínio, CNPJ ou None)]: --empresas, ou --empresa/--cnpj (uma só)
        lista = getattr(args, "empresas", None)
        if lista is None and getattr(args, "empresa", None):
            lista = [(args.empresa, getattr(args, "cnpj", None))]
        self.lista_empresas = list(lista or [])
        um = self.lista_empresas[0] if len(self.lista_empresas) == 1 else None
        # o que vai no log nos passos da sessão (conectar, login, fechar), que valem para todas
        self.fixos_sessao = {"empresa": um[0] if um else ",".join(c for c, _ in self.lista_empresas) or None,
                             "cnpj": um[1] if um else None}
        self.log = pp.LogJson(self.dados / "logs-robo" / "robo.jsonl", execucao_id=self.execucao_id,
                              **self.fixos_sessao)
        self.s: Sessao | None = None
        self.api: envio_api.Api | None = None          # criada no 1º envio (login no Cognito)
        self.por_empresa: dict[str, dict] = {}
        self.empresa = self.cnpj = None
        self.resultados = {}
        self.parada: Parada | None = None              # por que parou (rodar devolve 2)
        if self.lista_empresas:
            self.usar_empresa(self.lista_empresas[0])
            self.usar_empresa(None)

    def usar_empresa(self, empresa):
        """Passa a trabalhar na empresa (código, CNPJ). None: passo da sessão, só muda o log."""
        if empresa is None:
            self.log.fixos.update(self.fixos_sessao)
            return
        self.empresa, self.cnpj = empresa
        self.resultados = self.por_empresa.setdefault(self.empresa, {})
        self.log.fixos.update(empresa=self.empresa, cnpj=self.cnpj)

    @property
    def pasta_empresa(self) -> Path:
        """Pasta de troca da empresa: no servidor é \\\\tsclient\\levdata\\<código>."""
        return self.compartilhada / self.empresa

    @property
    def unc_empresa(self) -> str:
        return f"\\\\tsclient\\levdata\\{self.empresa}"

    # ------------------------------------------------------------ apoio
    def r(self, nome) -> Ref:
        return self.refs[nome]

    def rd(self, nome) -> str:
        """Nome da referência na tela da vez: rd('janela') -> 'nfe_janela', 'cte_janela' ou 'nfse_janela'."""
        return f"{self.doc}_{nome}"

    @property
    def nome_doc(self) -> str:
        return NOME_DOC[self.doc]

    def lote(self, direcao) -> str:
        return nome_lote(self.doc, direcao)

    def nome_etapa(self, acao, direcao) -> str:
        """'exportar:entradas' na NF-e (como antes), 'exportar_cte:entradas' no CT-e (_nfse na NFS-e)."""
        return f"{acao}{'' if self.doc == 'nfe' else '_' + self.doc}:{direcao}"

    @contextmanager
    def etapa(self, nome):
        if nome == self.args.parar_antes_de:
            raise Parada(f"parada pedida antes de '{nome}'")
        inicio = time.monotonic()
        self.log(nome, "inicio")
        print(f"→ {nome}", flush=True)
        if self.s:
            self.s.ao_demorar = self.avisar_lento
        yield
        evid = self.s.foto(nome.replace(":", "-")) if self.s and self.s.viva() else None
        self.log(nome, "ok", duracao_ms=round((time.monotonic() - inicio) * 1000),
                 evidencia=str(evid) if evid else None)

    def avisar_lento(self, nome, segundos):
        """Anota no log ações da sessão que demoraram (para achar onde o tempo vai)."""
        self.log("lento", "aviso", erro=nome, segundos=round(segundos, 1))

    def esperar(self, nomes, timeout, erro):
        ref, pos = self.s.esperar([self.r(n) if isinstance(n, str) else n for n in nomes], timeout)
        if ref is None:
            raise Parada(erro)
        return ref, pos

    def clicar(self, nome, **kw):
        evitar = tuple(self.r(n) for n in kw.pop("evitar", ()))
        self.s.clicar_ref(self.r(nome) if isinstance(nome, str) else nome, evitar=evitar, **kw)

    def clicar_alvo(self, nome, alvo):
        """Clica num alvo (campo, rádio) ao lado de um texto conferido."""
        ref = self.r(nome)
        pos = self.s.ver(ref)
        if pos is None:
            raise Parada(f"não encontrei '{nome}' na tela")
        x, y = ref.ponto(pos, alvo)
        self.s.mover(x, y)
        self.s._xdo("click", "1")
        time.sleep(0.8)
        return x, y

    def modo_comandos(self) -> str:
        return self.cfg.get("transferencia", {}).get("comandos", "digitar")

    def comando_windows(self, comando: str, digitar: bool = False):
        """Win+R, confere a janela Executar, digita e Enter.

        Modo 'arquivo' (config): o comando vai inteiro para um .cmd novo na nossa pasta (o servidor
        o lê por \\\\tsclient) e no Executar só se digita 'cmd /c' + o caminho dele: ~44 letras em
        vez de ~200 (cada letra leva 120 ms), e o comando chega exato, sem letra comida.
        digitar=True (ou modo 'digitar'): digita o comando como está."""
        texto = comando
        if not digitar and self.modo_comandos() == "arquivo":
            if len(comando) > LIMITE_ARQUIVO:
                raise Parada(f"comando com {len(comando)} letras passa do limite do arquivo de comandos")
            texto = self.arquivo_comando(comando)
        if len(texto) > LIMITE_EXECUTAR:
            # a janela Executar corta o texto: um comando cortado pode fazer outra coisa
            raise Parada(f"comando com {len(texto)} letras passa do limite da janela Executar")
        self.s.teclas("super+r")
        ref, _ = self.s.esperar([self.r("executar_titulo")], 15)
        if ref is None:              # às vezes o Win+R se perde logo depois de outro comando: tenta 1 vez
            self.log("executar", "aviso", erro="a janela Executar não abriu: tentando de novo")
            self.s.teclas("super+r")
            self.esperar(["executar_titulo"], 15, "a janela Executar não abriu")
        self.s.teclas("Home", "shift+End")
        self.s.digitar(texto)
        self.s.foto("executar")
        self.esperar(["executar_titulo"], 2, "a janela Executar sumiu antes do Enter")
        self.s.teclas("Return")
        time.sleep(2)

    def arquivo_comando(self, comando: str) -> str:
        """Grava o comando num .cmd novo em controle/ e devolve o que digitar no Executar.

        Nunca reaproveita um arquivo: um .cmd que ainda está rodando é relido pelo Windows, e
        trocar o conteúdo no meio faria ele rodar um pedaço do comando novo."""
        if not comando.startswith("cmd /c "):
            raise Parada("comando fora do padrão 'cmd /c ...': não rodei")
        if "\r" in comando or "\n" in comando:
            raise Parada("comando com quebra de linha: não rodei")
        linha = comando[len("cmd /c "):].replace("%", "%%")   # num .cmd, o %f do for vira %%f
        try:
            dados = f"@echo off\r\n{linha}\r\n".encode("ascii")
        except UnicodeEncodeError:
            raise Parada("comando com acento ou letra especial: não rodei") from None
        self.controle.mkdir(parents=True, exist_ok=True, mode=0o700)
        feitos = [int(p.stem[1:]) for p in self.controle.glob("c[0-9][0-9][0-9][0-9].cmd")]
        n = max(feitos, default=0) + 1
        if n > 9999:
            raise Parada("arquivos de comando demais na pasta controle: conferir")
        arq = self.controle / f"c{n:04d}.cmd"
        try:
            with open(arq, "xb") as f:                         # x: nunca sobrescreve
                f.write(dados)
        except FileExistsError:
            raise Parada(f"{arq.name} já existia: não rodei") from None
        self.log("comando", "arquivo", arquivo=arq.name, comando=comando)
        return f"cmd /c \\\\tsclient\\levdata\\controle\\{arq.name}"

    def esperar_arquivo(self, arq: Path, timeout: float) -> str:
        """Espera um arquivo de controle chegar do servidor e parar de crescer.

        Confere a cada 0,5 s e só aceita depois de 2 conferências iguais seguidas (1 s parado):
        o servidor cria o arquivo e só depois escreve nele."""
        fim, tamanho, iguais = time.time() + timeout, -1, 0
        while time.time() < fim:
            self.conferir_conexao()
            if arq.exists():
                atual = arq.stat().st_size
                iguais = iguais + 1 if atual == tamanho else 0
                tamanho = atual
                if iguais >= CONFERENCIAS_IGUAIS:
                    return arq.read_text(encoding="cp850", errors="replace")
            time.sleep(CONFERIR_S)
        raise Parada(f"o servidor não respondeu ({arq.name} não chegou)")

    def conferir_conexao(self):
        """A conexão caiu (VPN, servidor)? A spec manda parar e avisar, sem reconectar com senha."""
        if self.s and not self.s.viva():
            raise Parada("a conexão com o servidor caiu: parei e não reconecto sozinho; antes de retomar, "
                         "conferir a pasta do robô no servidor")

    def esperar_console(self):
        """A janela preta do comando fica aberta um instante depois da resposta e cobre o Domínio
        (15/12: o robô não achou o botão de saídas). Espera o ícone dela sumir da barra de tarefas."""
        if self.s and not self.s.esperar_sumir(self.r("console_barra"), 20, FAIXA_BARRA):
            raise Parada("a janela do comando (cmd) não fechou no servidor: conferir a foto")

    def referencia_empresa(self, tipo: str, caixa: tuple) -> Ref | None:
        return ref_fixa(f"{self.empresa}-{tipo}", self.empresas / f"{self.empresa}-{tipo}.png", caixa)

    def candidata(self, tipo: str, caixa: tuple):
        """Guarda o recorte atual como referência candidata e para para alguém aprovar."""
        pasta = self.empresas / "candidatas"
        pasta.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.s.tirar_mouse()
        arq = pasta / f"{self.empresa}-{tipo}.png"
        self.s.imagem().crop(caixa).save(arq)
        raise FotoNova(f"referência nova da empresa ({arq}): conferir a imagem e aprovar com "
                       f"'python robo.py aprovar-empresa {self.empresa}'")

    # ------------------------------------------------------------ passos
    def conectar(self):
        sv = self.cfg["servidor"]
        if self.args.anexar:
            self.s = Sessao.anexar(self.fotos)
            return
        for p in (self.compartilhada, self.controle):
            p.mkdir(parents=True, exist_ok=True, mode=0o700)
        for tentativa in range(1, TENTATIVAS_PONTE + 1):
            self.s = Sessao.conectar(sv["endereco"], sv["usuario"], sv["dominio_ad"], sv["cofre"],
                                     self.fotos, self.dados / "logs-robo", self.compartilhada,
                                     extra_estado={"execucao_id": self.execucao_id})
            ref, _ = self.esperar(["desktop_dominio_contabil", "dominio_menu"], 90,
                                  "a área de trabalho do servidor não apareceu")
            if ref.nome == "dominio_menu":
                raise Parada("o Domínio já estava aberto no servidor (execução anterior?): conferir antes")
            if self.ponte_ok():
                self.conferir_arquivo_comando()
                return
            # às vezes a pasta compartilhada não sobe na conexão: desconecta e tenta de novo
            evid = self.s.foto("sem-pasta-compartilhada")
            self.log("conectar", "aviso", erro="o servidor não enxergou a pasta compartilhada",
                     tentativa=tentativa, evidencia=str(evid))
            print(f"  o servidor não enxergou a pasta compartilhada (tentativa {tentativa})", flush=True)
            if tentativa == TENTATIVAS_PONTE:
                break
            self.s.desconectar()
            self.s = None
            time.sleep(10)
        raise Parada("o servidor não enxergou a pasta compartilhada (\\\\tsclient\\levdata), "
                     "nem reconectando: conferir antes de seguir")

    def ponte_ok(self) -> bool:
        """O servidor enxerga a nossa pasta? Só grava um arquivo nela; nada muda no servidor."""
        arq = self.controle / "ponte.txt"
        arq.unlink(missing_ok=True)
        self.comando_windows(COMANDO_PONTE, digitar=True)    # sempre digitado: confere a pasta em si
        try:
            ok = "ok" in self.esperar_arquivo(arq, self.cfg["tempos"].get("ponte_s", 45))
        except Parada:
            return False
        self.esperar_console()
        return ok

    def conferir_arquivo_comando(self):
        """Modo 'arquivo': o servidor roda um .cmd da nossa pasta? Se não, para antes de tudo."""
        if self.modo_comandos() != "arquivo":
            return
        arq = self.controle / "arquivo-ok.txt"
        arq.unlink(missing_ok=True)
        self.comando_windows(COMANDO_TESTE_ARQUIVO)
        try:
            ok = "ok" in self.esperar_arquivo(arq, self.cfg["tempos"].get("ponte_s", 45))
        except Parada:
            ok = False
        if not ok:
            raise Parada("o servidor não rodou o arquivo de comandos da nossa pasta: conferir a foto "
                         "(janela de aviso?); para voltar a digitar tudo: comandos = \"digitar\" no config.toml")
        self.esperar_console()

    def conferir_pasta_servidor(self):
        """A pasta do robô no servidor tem que existir e estar vazia."""
        pasta = self.cfg["dominio"]["pasta_servidor"]
        arq = self.controle / "antes.txt"
        arq.unlink(missing_ok=True)
        tar = self.controle / "tar.txt"
        tar.unlink(missing_ok=True)
        self.comando_windows(f"cmd /c cd /d {pasta} && dir /b > \\\\tsclient\\levdata\\controle\\antes.txt"
                             f" & where tar > \\\\tsclient\\levdata\\controle\\tar.txt")
        try:
            conteudo = self.esperar_arquivo(arq, 60)
        except Parada:
            raise Parada(f"a pasta do robô ({pasta}) não existe no servidor: rodar 'preparar-servidor'") from None
        sobras = [l for l in conteudo.splitlines() if l.strip()]
        if sobras:
            raise Parada(f"a pasta do robô no servidor não está vazia ({len(sobras)} arquivo(s)): conferir")
        if self.modo_transferencia() == "zip":
            onde = self.esperar_arquivo(tar, 30).strip()
            if "tar" not in onde.lower():
                raise Parada("o servidor não tem o compactador (tar): usar modo 'arquivos' no config.toml")
            self.log("conferir_pasta_servidor", "ok", erro=None, evidencia=f"tar: {onde.splitlines()[0]}")
        self.esperar_console()

    def abrir_dominio(self):
        self.clicar("desktop_dominio_contabil", alvo="icone", duplo=True)
        self.esperar(["explorer_escrita_fiscal"], 30, "a pasta Domínio Contábil não abriu")
        self.clicar("explorer_escrita_fiscal", duplo=True)
        ref, _ = self.esperar(["login_rotulo_usuario", "dominio_menu"], 90, "a tela de login do Domínio não apareceu")
        if ref.nome == "dominio_menu":
            raise Parada("o Domínio abriu sem pedir login: conferir")

    def login(self):
        dm = self.cfg["dominio"]
        self.clicar_alvo("login_rotulo_usuario", "usuario")
        self.s.teclas("Home", "shift+End")
        self.s.digitar(dm["usuario"])
        self.clicar_alvo("login_rotulo_usuario", "senha")
        self.s.digitar_segredo(dm["cofre"], dm["usuario"])
        self.clicar("login_ok")
        # o aviso do plano de energia chega uns 20-30 s depois do login (15/12): espera pelo menos isso
        self.tratar_avisos(self.cfg["tempos"]["login_s"], minimo_s=self.cfg["tempos"].get("avisos_login_s", 45))

    def tratar_avisos(self, timeout, minimo_s=0):
        """Responde os avisos de abertura (OK / Não / Fechar) até sobrar só a janela principal.
        Só dá por terminado com duas olhadas seguidas sem aviso E depois de minimo_s segundos."""
        inicio = time.time()
        fim, calmo, respondidos = inicio + timeout, 0, 0
        while True:
            restante = max(fim - time.time(), 1)
            ref, _ = self.esperar(["login_erro", "pergunta_copiar", "aviso_parametros", "aviso_energia",
                                   "novidades_fechar", "dominio_menu"], restante, "o Domínio não terminou de abrir")
            if ref.nome != "dominio_menu":
                respondidos += 1
                if respondidos > 20:
                    raise Parada("avisos demais ao abrir o Domínio")
            if ref.nome == "login_erro":
                raise Parada("o Domínio recusou usuário/senha: não tentei de novo (evitar bloqueio)")
            if ref.nome == "pergunta_copiar":
                self.clicar("pergunta_copiar_nao", evitar=("pergunta_copiar_sim",))
            elif ref.nome == "aviso_parametros":
                self.clicar("aviso_parametros_ok")
            elif ref.nome == "aviso_energia":           # não muda o plano de energia do servidor
                self.clicar("aviso_energia_nao", evitar=("aviso_energia_sim",))
            elif ref.nome == "novidades_fechar":
                self.clicar("novidades_fechar")
            else:
                calmo += 1
                if calmo >= 2 and time.time() - inicio >= min(minimo_s, timeout):
                    return              # duas olhadas seguidas sem aviso nenhum, e já passou o mínimo
                self.s.esperar_parar(8)
                continue
            calmo = 0
            self.s.esperar_parar(10)

    def trocar_empresa(self):
        # um aviso atrasado (ex.: plano de energia) pode cobrir a janela e receber o que o robô digitar
        self.tratar_avisos(60)
        cab = self.referencia_empresa("cabecalho", CAIXA_CABECALHO)
        if cab and self.s.ver(cab):
            return                                   # já está na empresa certa
        if self.s.ver(self.r("troca_busca")) is None:    # com --anexar a janela pode já estar aberta
            self.clicar("troca_empresa_icone")
            self.esperar(["troca_busca"], 20, "a janela Troca de empresas não abriu")
        self.clicar_alvo("troca_busca", "radio_codigo")
        self.clicar_alvo("troca_busca", "campo")
        self.s.teclas("Home", "shift+End")
        self.s.digitar(str(self.empresa))
        self.s.esperar_parar(5)
        self.s.tirar_mouse()
        caixa = linha_selecionada(self.s.imagem())
        if caixa is None:
            raise Parada("não achei uma única linha selecionada na Troca de empresas: não acessei")
        linha = self.referencia_empresa("lista", caixa)
        if linha is None:
            self.candidata("lista", caixa)
        if not self.s.ver(linha):
            raise Parada(f"a linha selecionada na lista não é a empresa {self.empresa}: não acessei")
        self.clicar("troca_acessar")
        self.s.esperar_parar(10)
        self.tratar_avisos(90)
        if cab is None:
            self.candidata("cabecalho", CAIXA_CABECALHO)
        if not self.s.ver(cab):
            raise Parada(f"o cabeçalho não mostra a empresa {self.empresa} depois da troca")

    def achar_no_menu(self, nome, timeout=10):
        """Procura o item na coluna do menu (o tamanho do menu muda conforme a empresa)."""
        ref, fim = self.r(nome), time.time() + timeout
        while True:
            self.s.tirar_mouse()
            pos = procurar_coluna(mascara(self.s.imagem()), ref)
            if pos or time.time() > fim:
                return pos
            time.sleep(1)

    def clicar_menu(self, nome, erro, evitar=()):
        pos = self.achar_no_menu(nome)
        if pos is None:
            raise Parada(erro)
        aqui = dataclasses.replace(self.r(nome), x=pos[0], y=pos[1], raio=2)
        self.s.clicar_ref(aqui, evitar=tuple(self.r(n) for n in evitar))

    # ---------- passos de cada tela (NF-e com os nomes de sempre; CT-e com "_cte"; NFS-e com "_nfse")
    def abrir_nfe(self):
        self.abrir_tela("nfe")

    def abrir_cte(self):
        self.abrir_tela("cte")

    def abrir_nfse(self):
        self.abrir_tela("nfse")

    def preencher(self):
        self.preencher_tela("nfe")

    def preencher_cte(self):
        self.preencher_tela("cte")

    def preencher_nfse(self):
        self.preencher_tela("nfse")

    def exportar(self, direcao):
        self.exportar_direcao("nfe", direcao)

    def exportar_cte(self, direcao):
        self.exportar_direcao("cte", direcao)

    def exportar_nfse(self, direcao):
        self.exportar_direcao("nfse", direcao)

    def restaurar_tela(self):
        self.restaurar("nfe")

    def restaurar_tela_cte(self):
        self.restaurar("cte")

    def restaurar_tela_nfse(self):
        self.restaurar("nfse")

    def fechar_nfe(self):
        self.fechar_tela("nfe")

    def fechar_cte(self):
        self.fechar_tela("cte")

    def fechar_nfse(self):
        self.fechar_tela("nfse")

    # ---------- o trabalho, igual nas três telas (as referências mudam pelo prefixo nfe_/cte_/nfse_)
    def abrir_tela(self, doc):
        self.doc = doc
        self.s.teclas("alt+u")
        if self.achar_no_menu("menu_importacao") is None:
            if self.achar_no_menu("menu_exportacao", timeout=0) is not None:
                raise Parada("o menu Utilitários abriu, mas não achei um só 'Importação' nele")
            # um aviso pode ter aparecido depois do login: trata e tenta 1 vez
            self.tratar_avisos(30)
            self.s.teclas("alt+u")
        self.clicar_menu("menu_importacao", "o menu Utilitários não abriu", evitar=("menu_exportacao",))
        self.clicar_menu("menu_importacao_padrao", "o submenu Importação não abriu")
        self.clicar_menu("menu_importacao_api", "o submenu Importação Padrão não abriu")
        self.clicar_menu(MENU_DOC[doc], "o submenu Importação API não abriu")
        self.esperar([self.rd("janela")], 60, f"a janela Importação {self.nome_doc} API não abriu")
        # a janela certa? (as telas têm os mesmos botões; os textos das opções são diferentes)
        if self.s.ver(self.r(self.rd("radio_saidas"))) is None:
            raise Parada(f"a janela que abriu não parece a de {self.nome_doc}: não mexi nela")

    def preencher_tela(self, doc):
        """A janela lembra a última opção usada: com 'canceladas' as datas ficam travadas
        e o foco fica em Notas. Por isso marca 'entradas' e clica em cada data antes de digitar.
        No CT-e e na NFS-e o clique cai no ano (16/12: virou 01/11/1611): clica no começo e aperta Home.
        NFS-e: marca também o Tipo de Arquivo (TIPO_NFSE)."""
        self.doc = doc
        de, ate = self.args.de, self.args.ate
        self.lembrar_tela()
        self.escolher_notas("todas")
        if doc == "nfse":
            self.marcar_tipo(TIPO_NFSE)
        self.marcar_direcao("entradas")
        self.clicar_alvo(self.rd("janela"), "data_inicial")
        if doc in DATA_NO_COMECO:
            self.s.teclas("Home")
        self.s.digitar(de.strftime("%d%m%Y"))
        self.clicar_alvo(self.rd("final"), "campo")
        if doc in DATA_NO_COMECO:
            self.s.teclas("Home")
        self.s.digitar(ate.strftime("%d%m%Y"))
        self.clicar_alvo(self.rd("caminho"), "campo")
        self.s.teclas("Home", "shift+End")
        self.s.digitar(self.cfg["dominio"]["pasta_servidor"])
        self.esperar([self.rd("notas_todas")], 5, "o campo Notas não está em 'Todas'")

    # ---------- a janela lembra a última opção: deixar como estava (Paulo, 14/12)
    @property
    def arq_tela(self) -> Path:            # fica fora da pasta compartilhada (o servidor não vê)
        return self.pasta_exec / f"tela_{self.doc}_original-{self.empresa}.json"

    @property
    def arq_caminho(self) -> Path:
        meio = "" if self.doc == "nfe" else f"{self.doc}_"
        return self.pasta_exec / f"caminho_{meio}original-{self.empresa}.png"

    def notas_atual(self):
        self.s.tirar_mouse()
        return ler_notas(self.s.imagem(), self.refs, self.doc)

    def escolher_notas(self, valor):
        atual = self.notas_atual()
        if atual == valor:
            return
        if atual is None:
            raise Parada(f"não consegui ler o campo Notas da janela de {self.nome_doc}")
        self.clicar_alvo(self.rd(f"notas_{atual}"), "seta")     # abre a lista (confere o campo antes)
        lista = self.r(self.rd("lista_notas"))
        _, pos = self.esperar([lista], 5, "a lista do campo Notas não abriu")
        x, y = lista.ponto(pos, valor)
        self.s.mover(x, y)
        self.s._xdo("click", "1")
        time.sleep(0.8)
        if self.notas_atual() != valor:
            raise Parada(f"o campo Notas não ficou em '{valor}'")
        self.log("notas", "ok", evidencia=f"{atual} -> {valor}")

    def opcao_marcada(self, prefixo, valores):
        """Qual opção do grupo está marcada (ex.: 'radio_' + direções); None se não for uma só."""
        self.s.tirar_mouse()
        m = mascara(self.s.imagem())
        marcado, achou = self.r("radio_marcado"), []
        for v in valores:
            ref = self.r(self.rd(f"{prefixo}{v}"))
            pos = procurar(m, ref)
            if pos is None:
                continue
            x, y = ref.ponto(pos, "radio")
            if procurar(m, marcado, raio=2, perto=(x - CENTRO_RADIO[0], y - CENTRO_RADIO[1])):
                achou.append(v)
        return achou[0] if len(achou) == 1 else None

    def direcao_marcada(self):
        return self.opcao_marcada("radio_", DIRECOES)

    def tipo_marcado(self):
        """NFS-e: 'api' ou 'nacional' (Tipo de Arquivo); None se não deu para ler."""
        return self.opcao_marcada("tipo_", TIPOS_ARQUIVO_NFSE)

    def caminho_recorte(self):
        """Recorte do campo Caminho (para comparar com o que estava antes do robô)."""
        ref = self.r(self.rd("caminho"))
        pos = self.s.ver(ref)
        if pos is None:
            return None
        return recorte_caminho(self.s.imagem(), ref.ponto(pos, "campo"))

    def caminho_vazio(self):
        ref = self.r(self.rd("caminho"))
        pos = self.s.ver(ref)
        if pos is None:
            return None
        x, y = ref.ponto(pos, "campo")
        faixa = self.s.imagem().convert("L").crop((x - 195, y - 4, x + 200, y + 5))
        return min(faixa.getdata()) > 200

    def lembrar_tela(self):
        if self.arq_tela.exists():          # --anexar: vale o que foi visto da 1ª vez
            return
        orig = {"notas": self.notas_atual(), "direcao": self.direcao_marcada(),
                "caminho_vazio": self.caminho_vazio()}
        if orig["notas"] is None:
            raise Parada(f"não consegui ler o campo Notas da janela de {self.nome_doc}")
        if self.doc == "nfse":
            orig["tipo"] = self.tipo_marcado()
            if orig["tipo"] is None:       # o robô troca o tipo: sem saber o de antes, não devolveria
                raise Parada("não consegui ler o Tipo de Arquivo da janela de NFS-e: não mexi nela")
        if orig["caminho_vazio"] is False:      # outro texto (ex.: pasta de alguém da MDA): guarda o print
            recorte = self.caminho_recorte()
            if recorte is not None:
                recorte.save(self.arq_caminho)
        self.arq_tela.write_text(json.dumps(orig))
        self.log("lembrar_tela", "ok", evidencia=json.dumps(orig))

    def restaurar(self, doc):
        """Deixa a janela (NF-e, CT-e, NFS-e) como estava antes do robô: caminho, Notas, Tipo de
        Arquivo (NFS-e) e opção marcada."""
        self.doc = doc
        if not self.arq_tela.exists():
            return
        orig = json.loads(self.arq_tela.read_text())
        self.esperar([self.rd("janela")], 10, f"a janela de {self.nome_doc} não está aberta para deixar como estava")
        if orig.get("caminho_vazio"):
            self.clicar_alvo(self.rd("caminho"), "campo")
            self.s.teclas("Home", "shift+End", "BackSpace")
        if orig.get("notas") in NOTAS:
            self.escolher_notas(orig["notas"])
        if orig.get("tipo") in TIPOS_ARQUIVO_NFSE:
            self.marcar_tipo(orig["tipo"])
        if orig.get("direcao") in DIRECOES:
            self.marcar_direcao(orig["direcao"])
        agora = {"notas": self.notas_atual(), "direcao": self.direcao_marcada(),
                 "caminho_vazio": self.caminho_vazio()}
        if "tipo" in orig:
            agora["tipo"] = self.tipo_marcado()
        diferente = [k for k, v in orig.items() if v is not None and agora.get(k) != v]
        if orig.get("caminho_vazio") is False and self.arq_caminho.exists():
            atual = self.caminho_recorte()
            if atual is None or not mesmo_caminho(atual, Image.open(self.arq_caminho)):
                raise Parada(f"o Caminho tinha outro texto antes do robô (ver {self.arq_caminho}): "
                             "devolver à mão e rodar de novo a partir de restaurar_tela")
        if diferente:
            raise Parada(f"a janela de {self.nome_doc} não voltou como estava: {', '.join(diferente)}")
        self.log("restaurar_tela" if doc == "nfe" else f"restaurar_tela_{doc}", "ok", evidencia=json.dumps(agora))

    def marcar_opcao(self, nome, valor):
        x, y = self.clicar_alvo(self.rd(nome), "radio")
        marcado = self.r("radio_marcado")
        if procurar(mascara(self.s.imagem()), marcado, raio=2,
                    perto=(x - CENTRO_RADIO[0], y - CENTRO_RADIO[1])) is None:
            raise Parada(f"a opção '{valor}' não ficou marcada")

    def marcar_direcao(self, direcao):
        self.marcar_opcao(f"radio_{direcao}", direcao)

    def marcar_tipo(self, tipo):
        self.marcar_opcao(f"tipo_{tipo}", f"Padrão {'API' if tipo == 'api' else 'Nacional'}")

    def exportar_direcao(self, doc, direcao):
        self.doc = doc
        self.marcar_direcao(direcao)
        self.esperar([self.rd("notas_todas")], 5, "o campo Notas não está em 'Todas'")
        if doc == "nfse" and self.tipo_marcado() != TIPO_NFSE:
            raise Parada(f"o Tipo de Arquivo da NFS-e não está em '{TIPO_NFSE}': não exportei")
        self.clicar(self.rd("exportar"), evitar=(self.rd("importar"), self.rd("fechar")))   # NUNCA Importar
        if self.aguardar_fim_exportacao() == "vazio":
            self.log(self.nome_etapa("exportar", direcao), "aviso",
                     erro="Domínio: não há arquivos para exportar no período")
            print(f"  {self.lote(direcao)}: nenhuma nota no período", flush=True)

    def aguardar_fim_exportacao(self):
        t = self.cfg["tempos"]
        fim, ultima_mudanca, anterior = time.time() + t["exportacao_s"], time.time(), None
        sucesso, invalido = self.r("exportado_sucesso"), self.r("aviso_caminho_invalido")
        sem_arquivos = self.r("aviso_sem_arquivos")
        while time.time() < fim:
            img = self.s.imagem()
            m = mascara(img)
            if procurar(m, sucesso):
                self.clicar("exportado_ok")
                self.esperar([self.rd("janela")], 15, f"a janela de {self.nome_doc} não voltou depois do OK")
                return "ok"
            if procurar(m, sem_arquivos):        # nenhuma nota no período: não é erro
                self.clicar("aviso_sem_arquivos_ok")
                self.esperar([self.rd("janela")], 15, f"a janela de {self.nome_doc} não voltou depois do OK")
                return "vazio"
            if procurar(m, invalido):
                raise Parada("o Domínio disse que a pasta de exportação não é válida")
            # sem a barra de tarefas: o relógio muda todo minuto e escondia a tela parada
            atual = img.crop((0, 0, img.width, AREA_SEM_BARRA)).tobytes()
            if anterior is not None and atual != anterior:
                ultima_mudanca = time.time()
            anterior = atual
            if time.time() - ultima_mudanca > t["tela_parada_s"]:
                raise Parada("a tela parou sem a mensagem de exportação concluída")
            time.sleep(2)
        raise Parada("a exportação não terminou no tempo limite")

    def transferir(self, direcao):
        """Traz para cá, confere e só então apaga no servidor. Os arquivos daqui levam o nome do
        lote (entradas na NF-e, cte_entradas no CT-e)."""
        lote = self.lote(direcao)
        self.pasta_empresa.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.modo_transferencia() == "zip":
            conteudos = self.trazer_zip(lote)
        else:
            conteudos = self.trazer_arquivos(lote)
        self.conferir_conteudo(direcao, conteudos)
        self.apagar_no_servidor(lote, tem_xml=bool(conteudos))
        self.resultados[lote] = len(conteudos)
        self.log(self.nome_etapa("transferir", direcao), "ok", arquivos=len(conteudos))

    def modo_transferencia(self) -> str:
        return self.cfg.get("transferencia", {}).get("modo", "arquivos")

    @staticmethod
    def ler_lista(texto: str) -> dict:
        """Linhas 'nome;tamanho' que o servidor gerou."""
        esperados = {}
        for linha in texto.splitlines():
            if linha.strip():
                nome, _, tam = linha.strip().rpartition(";")
                esperados[nome] = int(tam)
        return esperados

    def trazer_arquivos(self, direcao) -> dict:
        """Modo antigo: copia arquivo por arquivo (~1 s cada)."""
        pasta, unc = self.cfg["dominio"]["pasta_servidor"], self.unc_empresa
        local = self.pasta_empresa / direcao
        local.mkdir(parents=True, exist_ok=True, mode=0o700)
        if any(local.iterdir()):
            raise Parada(f"a pasta local {local} já tinha arquivos")
        lista = self.pasta_empresa / f"{direcao}-lista.txt"
        self.comando_windows(
            f"cmd /c cd /d {pasta} && (for %f in (*.xml) do @echo %~nxf;%~zf) > "
            f"{unc}\\{direcao}-lista.txt && copy /y *.xml {unc}\\{direcao}\\")
        esperados = self.ler_lista(self.esperar_arquivo(lista, 120))
        self.esperar_copia(local, esperados, direcao)
        self.esperar_console()
        recebidos = {p.name: p.stat().st_size for p in local.iterdir() if p.is_file()}
        if recebidos != esperados:
            raise Parada(f"{direcao}: chegaram {len(recebidos)} de {len(esperados)} (ou tamanhos diferentes): "
                         "NÃO apaguei no servidor")
        return {p.name: p.read_bytes() for p in local.iterdir() if p.is_file()}

    def trazer_zip(self, direcao) -> dict:
        """Compacta no servidor (tar do Windows), traz 1 arquivo e confere o zip aqui.

        1º comando (só no servidor): lista nome;tamanho e cria lote.zip na pasta do robô;
           no fim avisa aqui com {direcao}-zipado.txt.
        2º comando: copia a lista e depois o zip; no fim avisa com {direcao}-zip.txt.
        Os avisos chegam por último, então quando chegam o resto já está completo.
        Tudo na pasta da empresa (compartilhada/<código>), para não misturar empresas.
        Modo de comandos 'arquivo' (sem o limite de 250 letras do Executar): os dois num comando
        só, na mesma ordem, e só o aviso {direcao}-zip.txt no fim."""
        pasta, unc, aqui = self.cfg["dominio"]["pasta_servidor"], self.unc_empresa, self.pasta_empresa
        zip_local = aqui / f"{direcao}.zip"
        nomes = (f"{direcao}-zipado.txt", f"{direcao}-lista.txt", f"{direcao}-zip.txt")
        for arq in (zip_local, *(aqui / n for n in nomes)):
            if arq.exists():
                raise Parada(f"{arq} já existia aqui: conferir")
        listar = f"cd /d {pasta} && (for %f in (*.xml) do @echo %~nxf;%~zf) > lista.txt && "
        copiar = (f"copy /y lista.txt {unc}\\{direcao}-lista.txt && "
                  f"(copy /y lote.zip {unc}\\{direcao}.zip & echo ok> {unc}\\{direcao}-zip.txt)")
        t = self.cfg["tempos"]
        if self.modo_comandos() == "arquivo":
            self.comando_windows(f"cmd /c {listar}(tar -a -cf lote.zip *.xml & {copiar})")
            self.esperar_arquivo(aqui / nomes[2], t["exportacao_s"] + t["transferencia_s"])
        else:
            self.comando_windows(f"cmd /c {listar}tar -a -cf lote.zip *.xml & echo fim> {unc}\\{direcao}-zipado.txt")
            self.esperar_arquivo(aqui / nomes[0], t["exportacao_s"])
            self.comando_windows(f"cmd /c cd /d {pasta} && {copiar}")
            self.esperar_arquivo(aqui / nomes[2], t["transferencia_s"])
        self.esperar_console()
        return self.ler_zip(direcao)

    def ler_zip(self, direcao) -> dict:
        """Confere o zip que chegou contra a lista do servidor e devolve {nome: conteúdo}."""
        aqui = self.pasta_empresa
        zip_local = aqui / f"{direcao}.zip"
        esperados = self.ler_lista((aqui / f"{direcao}-lista.txt").read_text(encoding="cp850", errors="replace"))
        if not esperados:
            return {}
        if not zip_local.exists():
            raise Parada(f"{direcao}: o zip não chegou (o servidor não compactou?): NÃO apaguei no servidor")
        try:
            z = zipfile.ZipFile(zip_local)
        except zipfile.BadZipFile:
            raise Parada(f"{direcao}: o zip chegou estragado: NÃO apaguei no servidor") from None
        with z:
            if z.testzip() is not None:
                raise Parada(f"{direcao}: o zip chegou com arquivo corrompido: NÃO apaguei no servidor")
            itens = {i.filename: i.file_size for i in z.infolist() if not i.is_dir()}
            if itens != esperados:
                raise Parada(f"{direcao}: o zip tem {len(itens)} arquivo(s), o servidor listou {len(esperados)} "
                             "(ou tamanhos diferentes): NÃO apaguei no servidor")
            return {nome: z.read(nome) for nome in itens}

    def retomar_transferencia(self, direcao):
        """--a-partir-de transferir: a conexão caiu no meio da transferência desta direção.

        A exportação tinha terminado e o apagar só roda depois da conferência aqui, então os XMLs
        continuam na pasta do robô no servidor. Nada é apagado aqui: o que sobrou é renomeado
        (falha-HHMMSS-<nome>).
        - O aviso de fim ({direcao}-zip.txt) tinha chegado: o zip está completo; só confere e apaga.
        - Não tinha: guarda o que veio pela metade e transfere de novo do servidor."""
        aqui, lote = self.pasta_empresa, self.lote(direcao)
        aqui.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.guardar_restos(lote, [f"{lote}-depois.txt"])           # o apagar vai rodar de novo
        if self.modo_transferencia() == "zip" and (aqui / f"{lote}-zip.txt").exists():
            conteudos = self.ler_zip(lote)
            self.conferir_conteudo(direcao, conteudos)
            self.apagar_no_servidor(lote, tem_xml=bool(conteudos))
            self.resultados[lote] = len(conteudos)
            self.log(self.nome_etapa("transferir", direcao), "ok", arquivos=len(conteudos),
                     erro="retomada: o zip já tinha chegado")
            return
        self.guardar_restos(lote)
        self.transferir(direcao)

    def guardar_restos(self, direcao, nomes=None):
        """Renomeia (não apaga) o que uma tentativa anterior desta direção deixou aqui."""
        marca = datetime.now().strftime("%H%M%S")
        for p in sorted(self.pasta_empresa.iterdir()):
            if nomes is not None and p.name not in nomes:
                continue
            if p.name == direcao or p.name.startswith((f"{direcao}.", f"{direcao}-")):
                novo = p.with_name(f"falha-{marca}-{p.name}")
                p.rename(novo)
                self.log(f"transferir:{direcao}", "aviso", erro="sobra da tentativa anterior guardada",
                         evidencia=str(novo))
                print(f"  {direcao}: guardei {p.name} como {novo.name}", flush=True)

    def conferir_conteudo(self, direcao, conteudos: dict):
        """Antes de apagar: todo XML abre, é da tela da vez (NF-e, CT-e, NFS-e) e (entradas/saídas)
        está no período pedido. NFS-e: vale a emissão, a competência ou o processamento (não se sabe
        qual delas o filtro do Domínio usa)."""
        fora = 0
        for nome, dados in conteudos.items():
            try:
                doc = pp.validar(dados)
            except pp.XmlInvalido as e:
                raise Parada(f"{nome} não abre ({e}): NÃO apaguei no servidor") from None
            if doc.familia != self.doc:
                raise Parada(f"{nome} é {NOME_DOC[doc.familia]}, mas veio da tela de {self.nome_doc}: "
                             "NÃO apaguei no servidor")
            if direcao != "canceladas" and doc.tipo in pp.TIPOS_NOTA:
                datas = [d[:10] for d in (doc.data, *doc.datas_extras) if d]
                if not any(self.args.de.isoformat() <= d <= self.args.ate.isoformat() for d in datas):
                    fora += 1
        if fora:
            raise Parada(f"{self.lote(direcao)}: {fora} nota(s) fora do período pedido (data digitada errada?): "
                         "NÃO apaguei no servidor")

    def apagar_no_servidor(self, direcao, tem_xml: bool):
        """Apaga só na pasta do robô (se o cd falhar, nada é apagado) e confere que ficou vazia."""
        pasta = self.cfg["dominio"]["pasta_servidor"]
        if self.modo_transferencia() == "zip":
            alvo = "*.xml lote.zip lista.txt"      # a lista fica lá mesmo sem notas
        elif tem_xml:
            alvo = "*.xml"
        else:
            return
        depois = self.pasta_empresa / f"{direcao}-depois.txt"
        self.comando_windows(f"cmd /c cd /d {pasta} && del /q {alvo} & "
                             f"dir /b > {self.unc_empresa}\\{direcao}-depois.txt")
        sobras = [l for l in self.esperar_arquivo(depois, 60).splitlines() if l.strip()]
        self.esperar_console()
        if sobras:
            raise Parada(f"{direcao}: a pasta do robô no servidor não ficou vazia ({len(sobras)} arquivo(s))")

    def esperar_copia(self, local: Path, esperados: dict, direcao: str = ""):
        fim = time.time() + self.cfg["tempos"]["transferencia_s"]
        anterior, proximo_aviso = None, time.time() + 60
        while time.time() < fim:
            self.conferir_conexao()
            atual = {p.name: p.stat().st_size for p in local.iterdir() if p.is_file()}
            if time.time() >= proximo_aviso:      # andamento a cada minuto, para acompanhar
                self.log(f"transferir:{direcao}", "andamento", arquivos=len(atual), esperados=len(esperados))
                print(f"  {direcao}: {len(atual)} de {len(esperados)} arquivos", flush=True)
                proximo_aviso = time.time() + 60
            if atual == esperados:
                return
            if atual == anterior and set(atual) == set(esperados):
                return                       # tamanhos parados: a conferência decide
            anterior = atual
            time.sleep(3)
        raise Parada("a cópia para cá não terminou no tempo limite: NÃO apaguei no servidor")

    def fechar_tela(self, doc):
        """Fecha só a janela de NF-e (CT-e, NFS-e): o Domínio fica aberto para a próxima tela/empresa."""
        self.doc = doc
        janela = self.r(self.rd("janela"))
        if self.s.ver(janela) is None:
            self.log(f"fechar_{doc}", "aviso", erro=f"a janela de {self.nome_doc} já não estava aberta")
            return
        self.clicar(self.rd("fechar"), evitar=(self.rd("exportar"), self.rd("importar")))
        fim = time.time() + 15
        while self.s.ver(janela):
            if time.time() > fim:
                raise Parada(f"a janela de {self.nome_doc} não fechou")
            time.sleep(1)
        self.esperar(["dominio_menu"], 15,
                     f"a janela principal do Domínio não apareceu depois de fechar a {self.nome_doc}")

    def fechar(self):
        for doc in DOCUMENTOS:                          # alguma tela de importação ficou aberta?
            if self.s.ver(self.r(f"{doc}_janela")):
                self.clicar(f"{doc}_fechar", evitar=(f"{doc}_exportar", f"{doc}_importar"))
                self.s.esperar_parar(5)
        self.clicar("dominio_fechar_x")
        self.esperar(["sair_texto"], 15, "a pergunta de sair do Domínio não apareceu")
        self.clicar("sair_ok")
        fim = time.time() + 60
        while self.s.ver(self.r("dominio_menu")):
            if time.time() > fim:
                raise Parada("o Domínio não fechou")
            time.sleep(2)
        # a pasta "Domínio Contábil" do Explorer: só fecha se o título dela estiver visível e ativo
        ref = self.r("explorer_titulo_dominio_contabil")
        if self.s.ver(ref):
            self.clicar("explorer_titulo_dominio_contabil")   # 1 clique no título só dá foco
            self.s.teclas("ctrl+w")                           # fecha a janela do Explorer em foco
            time.sleep(2)
            if self.s.ver(ref):
                raise Parada("a pasta Domínio Contábil não fechou")
        else:
            self.log("fechar", "aviso", erro="pasta Domínio Contábil não encontrada ativa: ficou aberta")

    def lotes(self):
        """(tela, direção, nome do lote, zip ou pasta) de tudo o que foi trazido desta empresa nesta
        execução. Execuções de antes de 14/12 (uma empresa só) guardavam direto na pasta compartilhada."""
        base = self.pasta_empresa if self.pasta_empresa.exists() else self.compartilhada
        for doc in DOCUMENTOS:
            for direcao in DIRECOES:
                nome = nome_lote(doc, direcao)
                pasta = base / f"{nome}.zip"
                if not pasta.exists():
                    pasta = base / nome
                if pasta.exists():
                    yield doc, direcao, nome, pasta

    def lotes_trazidos(self):
        return [(nome, pasta) for _, _, nome, pasta in self.lotes()]

    def posprocessar(self):
        lotes = [p for _, p in self.lotes_trazidos()]
        if not self.cnpj:                        # empresa nova: descobre pelas notas e para para conferir
            candidatos, n = cnpj_das_notas(lotes)
            self.resultados["cnpj_das_notas"] = candidatos
            self.log("posprocessar", "aviso", erro="CNPJ não informado", evidencia=f"{n} notas: {candidatos}")
            if len(candidatos) == 1:
                raise Parada(f"CNPJ não informado: as {n} notas da empresa {self.empresa} indicam {candidatos[0]}. "
                             f"Conferir e organizar com --empresa {self.empresa} --cnpj {candidatos[0]} "
                             f"--execucao-id {self.execucao_id} --a-partir-de posprocessar")
            raise Parada(f"CNPJ não informado e as notas da empresa {self.empresa} não indicam um só "
                         f"({n} notas; candidatos: {', '.join(candidatos) or 'nenhum'}): conferir")
        com, n = notas_com_cnpj(lotes, self.cnpj)
        if n and not com:                        # nenhuma nota é da empresa: empresa trocada?
            raise Parada(f"nenhuma das {n} notas trazidas da empresa {self.empresa} tem o CNPJ {self.cnpj}: "
                         "não organizei (conferir se a empresa ou o CNPJ estão trocados)")
        if com < n:
            self.log("posprocessar", "aviso", erro=f"{n - com} de {n} notas sem o CNPJ {self.cnpj}")
        competencia = self.args.de.strftime("%Y-%m")
        for doc, direcao, nome, pasta in self.lotes():
            m = pp.processar_lote(pasta, self.cnpj, competencia, self.dados / "processado",
                                  execucao_id=self.execucao_id, direcao_tela=direcao, documento=doc)
            self.resultados[f"{nome}_lote"] = {"lote_id": m["lote_id"], **m["resumo"]}
            print(f"  {self.empresa} {nome}: {json.dumps(m['resumo'], ensure_ascii=False)}")

    def enviar(self):
        """Manda as notas organizadas desta empresa para a API do Lev Notas (envio_api). Só com --enviar."""
        if not self.cnpj:
            raise Parada(f"empresa {self.empresa} sem CNPJ: não envio")
        if self.api is None:
            self.api = envio_api.criar_api(self.cfg)
        r = envio_api.enviar(self.dados / "processado", self.cnpj, self.api,
                             limite=getattr(self.args, "limite_envio", None), execucao_id=self.execucao_id)
        self.resultados["envio"] = r
        print(f"  {self.empresa} envio: {json.dumps(r, ensure_ascii=False)}")
        if "parado" in r:
            raise Parada(f"envio parado: {r['parado']}")

    # ------------------------------------------------------------ rodar
    def plano(self) -> list[tuple[str, tuple | None]]:
        """(passo, empresa) na ordem: abrir a sessão, os passos de cada empresa, fechar o Domínio,
        organizar as notas de cada empresa e, com --enviar, mandá-las para a API.
        --a-partir-de corta a lista no 1º passo com o nome."""
        itens = [(p, None) for p in PASSOS_ABRIR]
        documentos = getattr(self.args, "documentos", None) or ("nfe",)
        for emp in self.lista_empresas:
            itens.append(("trocar_empresa", emp))
            for doc in documentos:                   # em cada empresa, as telas na ordem pedida (PO, 16/12)
                itens += [(p, emp) for p in PASSOS_DOC[doc]]
        itens.append(("fechar", None))
        itens += [("posprocessar", emp) for emp in self.lista_empresas]
        if getattr(self.args, "enviar", False):
            itens += [("enviar", emp) for emp in self.lista_empresas]
        inicio = self.args.a_partir_de or PASSOS[0]
        inicio = RETOMAR.get(inicio, inicio)        # retomada: começa na exportação, sem exportar a 1ª direção
        return itens[next(i for i, (p, _) in enumerate(itens) if p == inicio):]

    def rodar(self) -> int:
        plano = self.plano()
        passos = [p for p, _ in plano]
        so_aqui = set(passos) <= set(PASSOS_SEM_SERVIDOR)   # organizar/enviar o que já foi trazido: sem servidor
        if self.args.a_partir_de and not self.args.anexar and passos[0] != "conectar" and not so_aqui:
            raise SystemExit("--a-partir-de precisa de --anexar")
        retomar = self.args.a_partir_de in RETOMAR
        try:
            if "conectar" not in passos and not so_aqui:
                self.s = Sessao.anexar(self.fotos)
            for passo, empresa in plano:
                self.usar_empresa(empresa)
                self.doc = DOC_DO_PASSO.get(passo, self.doc)
                if empresa and passo == PASSOS_EMPRESA[0] and len(self.lista_empresas) > 1:
                    print(f"== empresa {self.empresa}", flush=True)
                if passo in PASSOS_EXPORTAR:
                    for direcao in self.args.direcoes:
                        if retomar:                 # a 1ª direção já tinha sido exportada
                            retomar = False
                            with self.etapa(self.nome_etapa("transferir", direcao)):
                                self.retomar_transferencia(direcao)
                            continue
                        with self.etapa(self.nome_etapa("exportar", direcao)):
                            getattr(self, passo)(direcao)
                        with self.etapa(self.nome_etapa("transferir", direcao)):
                            self.transferir(direcao)
                    continue
                with self.etapa(passo):
                    getattr(self, passo)()
                if passo == "fechar":
                    self.s.desconectar()
                    self.s = None
        except Parada as e:
            self.parada = e
            evid = None
            if self.s and self.s.viva():
                evid = self.s.foto("parada")
            self.log("robo", "parado", erro=str(e), evidencia=str(evid) if evid else None)
            print(f"\nPAREI{f' (empresa {self.empresa})' if len(self.lista_empresas) > 1 else ''}: {e}"
                  f"\nfoto: {evid}")
            if self.s and not self.s.viva():        # a conexão caiu: limpa o que sobrou aqui (tela invisível)
                self.s.desconectar()
                print("a conexão caiu: para retomar, conferir antes a pasta do robô no servidor")
            elif self.s and self.args.sozinho:
                self.s.desconectar()
                print("sessão desconectada")
            elif self.s:
                print("sessão deixada aberta (python sessao.py foto / python sessao.py fechar)")
            return 2
        self.usar_empresa(None)
        resumo = {e: {k: v for k, v in r.items() if not isinstance(v, dict)} for e, r in self.por_empresa.items()}
        self.log("robo", "fim", evidencia=json.dumps(resumo))
        print(json.dumps(self.por_empresa if len(self.lista_empresas) > 1 else self.resultados,
                         ensure_ascii=False, indent=1))
        return 0


def preparar_servidor(cfg, args) -> int:
    """Cria a pasta do robô no servidor (uma vez) e confere que ficou vazia."""
    args.parar_antes_de = None
    robo = Robo(cfg, args)
    pasta = cfg["dominio"]["pasta_servidor"]
    try:
        with robo.etapa("conectar"):
            robo.conectar()
        with robo.etapa("criar_pasta_servidor"):
            robo.comando_windows(f"cmd /c mkdir {pasta}")
            time.sleep(3)
        with robo.etapa("conferir_pasta_servidor"):
            robo.conferir_pasta_servidor()
    except Parada as e:
        print(f"PAREI: {e}")
        if robo.s:
            robo.s.foto("parada")
            print("sessão deixada aberta (python sessao.py fechar)")
        return 2
    robo.s.desconectar()
    print(f"pasta do robô pronta no servidor: {pasta}")
    return 0


def aprovar_empresa(cfg, codigo: str) -> int:
    pasta = cfg["dados"]["pasta"] / "referencias-empresas"
    feitas = 0
    for arq in sorted((pasta / "candidatas").glob(f"{codigo}-*.png")):
        shutil.move(arq, pasta / arq.name)
        print("aprovada:", pasta / arq.name)
        feitas += 1
    return 0 if feitas else 1


def data(texto: str) -> date:
    return date.fromisoformat(texto)


def criar_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="comando", required=True)
    r = sub.add_parser("rodar")
    qual = r.add_mutually_exclusive_group(required=True)
    qual.add_argument("--empresa", help="código da empresa no Domínio (ex.: 644)")
    qual.add_argument("--empresas", help="várias na mesma sessão, em ordem: CÓDIGO:CNPJ,CÓDIGO:CNPJ "
                                         "(ex.: 644:11222333000181,15:44555666000199)")
    r.add_argument("--cnpj", help="sem ele (empresa nova), o robô para antes de organizar e mostra o CNPJ das notas")
    r.add_argument("--de", required=True, type=data, help="AAAA-MM-DD")
    r.add_argument("--ate", required=True, type=data, help="AAAA-MM-DD")
    r.add_argument("--direcoes", default=",".join(DIRECOES))
    r.add_argument("--documentos", default="nfe",
                   help="telas exportadas em cada empresa, nesta ordem (ex.: nfe,nfse,cte). Padrão: nfe")
    r.add_argument("--sozinho", action="store_true", help="em caso de parada, desconecta")
    r.add_argument("--parar-antes-de", choices=PASSOS + tuple(f"{a}:{d}" for a in ("exportar", "transferir",
                   "exportar_cte", "transferir_cte", "exportar_nfse", "transferir_nfse") for d in DIRECOES))
    r.add_argument("--anexar", action="store_true", help="usa a sessão já aberta")
    r.add_argument("--a-partir-de", choices=PASSOS + tuple(RETOMAR),
                   help="transferir (transferir_cte / transferir_nfse nas outras telas): retoma a transferência da 1ª direção "
                        "de --direcoes, sem exportar de novo")
    r.add_argument("--execucao-id")
    r.add_argument("--enviar", action="store_true",
                   help="no fim, manda as notas organizadas para a API do Lev Notas ([api] do config.toml)")
    r.add_argument("--limite-envio", type=int, help="no máximo N chamadas à API por empresa nesta execução")
    p = sub.add_parser("preparar-servidor")
    p.add_argument("--execucao-id")
    p.add_argument("--anexar", action="store_true")
    a = sub.add_parser("aprovar-empresa")
    a.add_argument("codigo")
    return ap


def conferir_rodar(ap: argparse.ArgumentParser, args, cfg: dict):
    """Confere e completa os argumentos do "rodar" (também usado pela fila.py). Erro: ap.error."""
    if args.empresas is not None:
        if args.cnpj is not None:
            ap.error("com --empresas, o CNPJ vai junto de cada código (CÓDIGO:CNPJ)")
        args.empresas = [tuple(item.strip().partition(":")[::2]) for item in args.empresas.split(",")]
        args.empresas = [(cod, cnpj or None) for cod, cnpj in args.empresas]
    else:
        args.empresas = [(args.empresa, args.cnpj)]
    codigos = [cod for cod, _ in args.empresas]
    if any(not re.fullmatch(r"\d{1,6}", cod) for cod in codigos):
        ap.error("código da empresa deve ser numérico (até 6 dígitos)")
    if len(set(codigos)) != len(codigos):
        ap.error("empresa repetida na lista")
    if any(cnpj is not None and not re.fullmatch(r"\d{14}", cnpj) for _, cnpj in args.empresas):
        ap.error("CNPJ deve ter 14 dígitos")
    if args.ate < args.de or args.de.strftime("%Y-%m") != args.ate.strftime("%Y-%m"):
        ap.error("--de e --ate devem estar no mesmo mês, com --de antes de --ate")
    args.direcoes = [d.strip() for d in args.direcoes.split(",") if d.strip()]
    if not args.direcoes or any(d not in DIRECOES for d in args.direcoes):
        ap.error(f"--direcoes: use {','.join(DIRECOES)}")
    args.documentos = [d.strip() for d in args.documentos.split(",") if d.strip()]
    if (not args.documentos or any(d not in DOCUMENTOS for d in args.documentos)
            or len(set(args.documentos)) != len(args.documentos)):
        ap.error(f"--documentos: use {','.join(DOCUMENTOS)} (sem repetir)")
    for opcao, passo in (("--a-partir-de", args.a_partir_de), ("--parar-antes-de", args.parar_antes_de)):
        doc = documento_do_passo(passo)
        if doc and doc not in args.documentos:
            ap.error(f"{opcao} {passo} é da tela de {NOME_DOC[doc]}, que não está em --documentos")
    if args.execucao_id and not re.fullmatch(r"[0-9A-Za-z_-]{1,40}", args.execucao_id):
        ap.error("--execucao-id só aceita letras, números, _ e -")
    if args.a_partir_de == "enviar":
        args.enviar = True
    if args.enviar and "api" not in cfg:
        ap.error("--enviar precisa da seção [api] no config.toml")
    if args.limite_envio is not None and args.limite_envio < 1:
        ap.error("--limite-envio deve ser 1 ou mais")


def main(argv=None) -> int:
    ap = criar_parser()
    args = ap.parse_args(argv)
    cfg = carregar_config()

    if args.comando == "aprovar-empresa":
        return aprovar_empresa(cfg, args.codigo)
    if args.comando == "preparar-servidor":
        return preparar_servidor(cfg, args)

    conferir_rodar(ap, args, cfg)
    return Robo(cfg, args).rodar()


if __name__ == "__main__":
    sys.exit(main())
