#!/usr/bin/env python3
"""Pós-processamento de um lote exportado do Domínio (passos 1 a 4 da spec).

Nunca altera o XML original: só lê, copia e registra.

1. Validar: XML bem-formado de NF-e (nfeProc, NFe), CT-e (cteProc, CTe, cteOSProc,
   CTeOS), NFS-e do padrão nacional (NFSe, chave de 50 dígitos) ou evento (procEventoNFe,
   procEventoCTe, evento da NFS-e nacional). O cancelamento de NFS-e (101101) fica guardado
   junto da nota, em EVENTOS; a API ainda não o recebe.
2. Extrair identificadores e calcular o SHA-256 dos bytes originais.
3. Classificar a direção (ENTRADA/SAIDA) do ponto de vista da empresa do lote.
4. Deduplicar (empresa + chave + tipo de evento + hash), organizar em
   CNPJ/AAAA-MM/<modelo: 55, 57, 67 ou NFSE>/ENTRADA|SAIDA|EVENTOS, conferir a quantidade com o catálogo
   (passo 12 do robô) e gerar o manifesto (JSON e CSV) e o log (uma linha JSON
   por evento).

Uso:
    python pos_processamento.py processar LOTE.zip_ou_PASTA --cnpj 11222333000181 \
        --competencia 2026-11 --saida ~/mda-exportacao-teste/processado \
        --contagem-catalogo 58 --direcao-tela entradas [--documento cte|nfse]
    python pos_processamento.py verificar --saida ~/mda-exportacao-teste/processado

Limitação conhecida: chave de acesso e CNPJ só com números. Nota de empresa com
CNPJ alfanumérico (novo formato) vai para a quarentena até a regra ser ajustada.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import time
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime
from itertools import cycle
from pathlib import Path

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

NS = "{http://www.portalfiscal.inf.br/nfe}"
NS_CTE = "{http://www.portalfiscal.inf.br/cte}"
NS_NFSE = "{http://www.sped.fazenda.gov.br/nfse}"      # NFS-e do padrão nacional (Domínio: "Padrão Nacional")
NOMES = {"nfe": "NF-e", "cte": "CT-e", "nfse": "NFS-e"}
FONTES = {d: f"Domínio Importação API {n}" for d, n in NOMES.items()}
FONTE = FONTES["nfe"]
TIPOS_NOTA = ("NFE", "CTE", "NFSE")
MODELO_NFSE = "NFSE"                     # a NFS-e não tem modelo numérico: é o nome da pasta dela
LIMITE_BYTES_ARQUIVO = 5 * 1024 * 1024
LIMITE_ARQUIVOS = 50_000
VERSAO_INDICE = 2
CSTAT_NOTA_OK = {"100", "150"}           # autorizada (150 = autorizada fora de prazo)
CSTAT_EVENTO_OK = {"135", "136", "155"}  # evento registrado na SEFAZ
DIRECAO_DA_TELA = {"entradas": "ENTRADA", "saidas": "SAIDA", "canceladas": "EVENTO"}
CAMPOS_MANIFESTO = [
    "lote_id", "cnpj_empresa", "competencia", "fonte", "modelo", "direcao", "chave",
    "numero", "serie", "data_emissao", "cnpj_emitente", "cnpj_destinatario",
    "valor_total", "tipo_evento", "arquivo", "sha256", "status", "erro", "aviso",
]


class XmlInvalido(Exception):
    """Arquivo que não é uma NF-e/CT-e/evento válido: vai para a quarentena."""


class LoteInvalido(Exception):
    """O lote inteiro não pode ser lido (zip corrompido, arquivos demais...)."""


@dataclass
class Documento:
    tipo: str                 # "NFE", "CTE", "NFSE" ou "EVENTO"
    chave: str
    modelo: str
    data: str = ""            # dhEmi (nota) ou dhEvento (evento)
    numero: str = ""
    serie: str = ""
    tp_nf: str = ""
    cnpj_emitente: str = ""
    doc_destinatario: str = ""
    valor_total: str = ""
    tipo_evento: str = ""
    seq_evento: str = ""
    cnpj_autor: str = ""      # quem registrou o evento
    tem_protocolo: bool = False
    cstat: str = ""           # situação devolvida pela SEFAZ no protocolo
    participantes: tuple = () # CT-e: CNPJ/CPF de remetente, destinatário, expedidor, recebedor, tomador
                              # NFS-e: prestador, tomador e intermediário
    familia: str = "nfe"      # "nfe", "cte" ou "nfse": de qual tela do Domínio o arquivo pode ter vindo
    datas_extras: tuple = ()  # NFS-e: competência e processamento (o filtro de período do Domínio
                              # pode usar uma delas em vez da emissão)

    @property
    def chave_dedupe(self) -> str:
        """Tipo usado na deduplicação: a nota em si, ou cada evento separado."""
        return self.tipo if self.tipo in TIPOS_NOTA else f"{self.tipo_evento}_{self.seq_evento}"


def sha256(conteudo: bytes) -> str:
    return hashlib.sha256(conteudo).hexdigest()


# ---------------------------------------------------------------- 1. validar

def dv_chave(chave43: str) -> int:
    soma = sum(int(d) * p for d, p in zip(reversed(chave43), cycle(range(2, 10))))
    resto = soma % 11
    return 0 if resto < 2 else 11 - resto


def validar_chave(chave: str, digitos: int = 44) -> None:
    """NF-e/CT-e: 44 dígitos. NFS-e nacional: 50 (o dígito verificador é o mesmo módulo 11:
    conferido nas 9 NFS-e da LevData em 16/12)."""
    if not re.fullmatch(rf"\d{{{digitos}}}", chave or ""):
        raise XmlInvalido(f"chave de acesso inválida: {chave!r}")
    if dv_chave(chave[:-1]) != int(chave[-1]):
        raise XmlInvalido("dígito verificador da chave não confere")


def _txt(el, caminho: str, ns: str = NS) -> str:
    """findtext com o namespace (NF-e, ou CT-e) em cada parte do caminho."""
    if el is None:
        return ""
    return (el.findtext("/".join(ns + p for p in caminho.split("/"))) or "").strip()


def _doc_pessoa(el, ns: str = NS) -> str:
    return _txt(el, "CNPJ", ns) or _txt(el, "CPF", ns)


def _validar_cte(raiz) -> Documento:
    c = NS_CTE
    inf = raiz.find(f".//{c}infCte")
    if inf is None:
        raise XmlInvalido("CT-e sem infCte")
    id_ = inf.get("Id", "")
    if not id_.startswith("CTe"):
        raise XmlInvalido("infCte sem Id 'CTe...'")
    chave = id_[3:]
    validar_chave(chave)
    modelo = _txt(inf, "ide/mod", c)
    if modelo not in ("57", "67") or modelo != chave[20:22]:      # 57 = CT-e, 67 = CT-e OS
        raise XmlInvalido(f"modelo {modelo or '?'} não é CT-e (57) nem CT-e OS (67)")
    pessoas = {papel: _doc_pessoa(inf.find(c + papel), c)
               for papel in ("rem", "dest", "exped", "receb", "toma")}   # toma: só no CT-e OS
    pessoas["toma4"] = _doc_pessoa(inf.find(f"{c}ide/{c}toma4"), c)
    prot = raiz.find(f"{c}protCTe/{c}infProt")
    return Documento(
        tipo="CTE", chave=chave, modelo=modelo,
        data=_txt(inf, "ide/dhEmi", c),
        numero=_txt(inf, "ide/nCT", c), serie=_txt(inf, "ide/serie", c),
        cnpj_emitente=_doc_pessoa(inf.find(c + "emit"), c),
        doc_destinatario=pessoas["dest"] or pessoas["toma"],
        valor_total=_txt(inf, "vPrest/vTPrest", c),
        tem_protocolo=prot is not None, cstat=_txt(prot, "cStat", c),
        participantes=tuple(sorted({v for v in pessoas.values() if v})), familia="cte",
    )


def _validar_nfse(raiz) -> Documento:
    """NFS-e do padrão nacional: NFSe/infNFSe (Id "NFS" + 50 dígitos), com a DPS dentro.

    Prestador = DPS/prest (o emit também é ele quando a própria empresa emite, tpEmit 1);
    tomador = DPS/toma. cStat 100 e 107 vistos em 16/12 (o 107 ainda sem significado confirmado):
    a situação não gera aviso, só fica registrada."""
    n = NS_NFSE
    inf = raiz.find(f"{n}infNFSe")
    if inf is None:
        raise XmlInvalido("NFS-e sem infNFSe")
    id_ = inf.get("Id", "")
    if not id_.startswith("NFS"):
        raise XmlInvalido("infNFSe sem Id 'NFS...'")
    chave = id_[3:]
    validar_chave(chave, 50)
    dps = inf.find(f"{n}DPS/{n}infDPS")
    if dps is None:
        raise XmlInvalido("NFS-e sem DPS/infDPS")
    prestador = _doc_pessoa(dps.find(n + "prest"), n) or _doc_pessoa(inf.find(n + "emit"), n)
    tomador = _doc_pessoa(dps.find(n + "toma"), n)
    interm = _doc_pessoa(dps.find(n + "interm"), n)
    if not prestador:
        raise XmlInvalido("NFS-e sem CNPJ/CPF do prestador")
    cstat = _txt(inf, "cStat", n)
    return Documento(
        tipo="NFSE", chave=chave, modelo=MODELO_NFSE,
        data=_txt(dps, "dhEmi", n),
        numero=_txt(inf, "nNFSe", n), serie=_txt(dps, "serie", n),
        cnpj_emitente=prestador, doc_destinatario=tomador,
        valor_total=_txt(dps, "valores/vServPrest/vServ", n) or _txt(inf, "valores/vLiq", n),
        tem_protocolo=bool(cstat), cstat=cstat,
        participantes=tuple(sorted({v for v in (prestador, tomador, interm) if v})), familia="nfse",
        datas_extras=tuple(d for d in (_txt(dps, "dCompet", n), _txt(inf, "dhProc", n)) if d),
    )


def _validar_evento_nfse(raiz) -> Documento:
    """Evento da NFS-e nacional (1ª amostra 16/12, cancelamento: e101101): evento/infEvento, com o
    pedido em pedRegEvento/infPedReg (chNFSe, dhEvento, CNPJAutor, e<código>). Não tem cStat:
    o registro no sistema nacional é o dhProc. Sequência "001" vira "1", como na NF-e."""
    n = NS_NFSE
    inf = raiz.find(f"{n}infEvento")
    if inf is None:
        raise XmlInvalido("evento de NFS-e sem infEvento")
    ped = inf.find(f"{n}pedRegEvento/{n}infPedReg")
    if ped is None:
        raise XmlInvalido("evento de NFS-e sem pedRegEvento/infPedReg")
    chave = _txt(ped, "chNFSe", n)
    validar_chave(chave, 50)
    codigos = [el.tag[len(n) + 1:] for el in ped
               if el.tag.startswith(n + "e") and el.tag[len(n) + 1:].isdigit()]
    if len(codigos) != 1:
        raise XmlInvalido("evento de NFS-e sem o código do evento (e<código>)")
    seq = _txt(inf, "nSeqEvento", n) or "1"
    return Documento(
        tipo="EVENTO", chave=chave, modelo=MODELO_NFSE,
        data=_txt(ped, "dhEvento", n),
        cnpj_emitente=chave[9:23],
        tipo_evento=codigos[0], seq_evento=str(int(seq)) if seq.isdigit() else seq,
        cnpj_autor=_txt(ped, "CNPJAutor", n) or _txt(ped, "CPFAutor", n),
        tem_protocolo=bool(_txt(inf, "dhProc", n)), familia="nfse",
    )


def _validar_evento(raiz, ns: str, envelope: str, retorno: str, campo_chave: str,
                    familia: str) -> Documento:
    inf = raiz.find(f"{ns}{envelope}/{ns}infEvento")
    if inf is None:
        raise XmlInvalido("evento sem infEvento")
    chave = _txt(inf, campo_chave, ns)
    validar_chave(chave)
    ret = raiz.find(f"{ns}{retorno}/{ns}infEvento")
    return Documento(
        tipo="EVENTO", chave=chave, modelo=chave[20:22],
        data=_txt(inf, "dhEvento", ns),
        cnpj_emitente=chave[6:20],
        tipo_evento=_txt(inf, "tpEvento", ns), seq_evento=_txt(inf, "nSeqEvento", ns) or "1",
        cnpj_autor=_doc_pessoa(inf, ns),
        tem_protocolo=ret is not None, cstat=_txt(ret, "cStat", ns), familia=familia,
    )


def validar(conteudo: bytes) -> Documento:
    try:
        raiz = fromstring(conteudo, forbid_dtd=True)
    except (ParseError, DefusedXmlException) as e:
        raise XmlInvalido(f"XML mal-formado ou não permitido: {e.__class__.__name__}") from None

    if raiz.tag in (NS + "nfeProc", NS + "NFe"):
        inf = raiz.find(f".//{NS}infNFe")
        if inf is None:
            raise XmlInvalido("NF-e sem infNFe")
        id_ = inf.get("Id", "")
        if not id_.startswith("NFe"):
            raise XmlInvalido("infNFe sem Id 'NFe...'")
        chave = id_[3:]
        validar_chave(chave)
        modelo = _txt(inf, "ide/mod")
        if modelo != "55":
            raise XmlInvalido(f"modelo {modelo or '?'} não é NF-e (55)")
        dest = inf.find(NS + "dest")
        prot = raiz.find(f"{NS}protNFe/{NS}infProt")
        return Documento(
            tipo="NFE", chave=chave, modelo=modelo,
            data=_txt(inf, "ide/dhEmi") or _txt(inf, "ide/dEmi"),
            numero=_txt(inf, "ide/nNF"), serie=_txt(inf, "ide/serie"),
            tp_nf=_txt(inf, "ide/tpNF"),
            cnpj_emitente=_txt(inf, "emit/CNPJ") or _txt(inf, "emit/CPF"),
            doc_destinatario=_txt(dest, "CNPJ") or _txt(dest, "CPF") or _txt(dest, "idEstrangeiro"),
            valor_total=_txt(inf, "total/ICMSTot/vNF"),
            tem_protocolo=prot is not None, cstat=_txt(prot, "cStat"),
        )

    if raiz.tag == NS + "procEventoNFe":
        return _validar_evento(raiz, NS, "evento", "retEvento", "chNFe", "nfe")

    if raiz.tag in (NS_CTE + "cteProc", NS_CTE + "CTe", NS_CTE + "cteOSProc", NS_CTE + "CTeOS"):
        return _validar_cte(raiz)

    if raiz.tag == NS_CTE + "procEventoCTe":
        return _validar_evento(raiz, NS_CTE, "eventoCTe", "retEventoCTe", "chCTe", "cte")

    if raiz.tag == NS_NFSE + "NFSe":
        return _validar_nfse(raiz)

    if raiz.tag == NS_NFSE + "evento":
        return _validar_evento_nfse(raiz)

    nome = raiz.tag.split("}")[-1]
    if raiz.tag.startswith(NS_NFSE):
        raise XmlInvalido(f"NFS-e nacional com raiz '{nome}' (ainda sem amostra)")
    raise XmlInvalido(f"não é NF-e, CT-e, NFS-e nacional nem evento deles (raiz '{nome}')")


# ------------------------------------------------------------- 2. classificar

def classificar(doc: Documento, cnpj_empresa: str) -> str | None:
    """Regra da spec, do ponto de vista da empresa do lote. None = quarentena."""
    if doc.tipo == "EVENTO":
        return "EVENTO"
    if doc.tipo == "NFSE":
        if doc.cnpj_emitente == cnpj_empresa:
            return "SAIDA"     # a empresa prestou o serviço
        if doc.doc_destinatario == cnpj_empresa:
            return "ENTRADA"   # a empresa tomou o serviço
        return None            # ex.: a empresa é só a intermediária
    if doc.tipo == "CTE":
        if doc.cnpj_emitente == cnpj_empresa:
            return "SAIDA"     # a empresa prestou o transporte
        if cnpj_empresa in doc.participantes:
            return "ENTRADA"   # a empresa é remetente, destinatário, expedidor, recebedor ou tomador
        return None
    if doc.cnpj_emitente == cnpj_empresa and doc.tp_nf == "1":
        return "SAIDA"
    if doc.cnpj_emitente == cnpj_empresa and doc.tp_nf == "0":
        return "ENTRADA"   # nota de entrada emitida pela própria empresa
    if doc.doc_destinatario == cnpj_empresa and doc.cnpj_emitente != cnpj_empresa:
        return "ENTRADA"
    return None


def avisos(doc: Documento, direcao: str, competencia: str,
           direcao_tela: str | None = None, documento: str | None = None) -> list[str]:
    """Pontos para o contador olhar. Não bloqueiam o arquivo."""
    lista = []
    if documento and doc.familia != documento:
        lista.append(f"exportada na tela de {NOMES[documento]}, mas é {NOMES[doc.familia]}")
    if doc.familia == "nfse":
        if doc.tipo == "NFSE" and not doc.cstat:
            lista.append("NFS-e sem situação (cStat)")
        elif doc.tipo == "EVENTO" and not doc.tem_protocolo:
            lista.append("evento de NFS-e sem processamento (dhProc)")
    elif not doc.tem_protocolo:
        lista.append("sem protocolo da SEFAZ")
    elif doc.cstat not in (CSTAT_NOTA_OK if doc.tipo in TIPOS_NOTA else CSTAT_EVENTO_OK):
        lista.append(f"protocolo da SEFAZ com situação {doc.cstat or '?'}")
    if direcao_tela and DIRECAO_DA_TELA[direcao_tela] != direcao:
        lista.append(f"exportada como {direcao_tela}, mas o conteúdo diz {direcao}")
    if doc.tipo in TIPOS_NOTA and doc.data[:7] != competencia:
        lista.append(f"emitida em {doc.data[:7] or '?'}, fora da competência {competencia}")
    return lista


# ------------------------------------------------------------ 3. deduplicar

class Indice:
    """O que já foi organizado, por empresa e em todos os lotes (SQLite na pasta de saída)."""

    def __init__(self, arquivo: Path):
        self.con = sqlite3.connect(arquivo)
        tabelas = {n for (n,) in self.con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        versao = self.con.execute("PRAGMA user_version").fetchone()[0]
        if tabelas and versao != VERSAO_INDICE:
            self.con.close()
            raise LoteInvalido(f"índice {arquivo} é de outra versão ({versao}); use outra pasta de saída")
        self.con.executescript(f"""
            CREATE TABLE IF NOT EXISTS docs (
                cnpj TEXT, chave TEXT, tipo TEXT, sha256 TEXT, caminho TEXT,
                lote_id TEXT, registrado_em TEXT, PRIMARY KEY (cnpj, chave, tipo, sha256));
            CREATE TABLE IF NOT EXISTS lotes (
                lote_id TEXT PRIMARY KEY, execucao_id TEXT, cnpj TEXT, competencia TEXT,
                direcao_tela TEXT, entrada TEXT, arquivos INTEGER, contagem_catalogo INTEGER,
                status_lote TEXT, iniciado_em TEXT, terminado_em TEXT);
            PRAGMA user_version = {VERSAO_INDICE};
        """)

    def abrir_lote(self, lote_id, execucao_id, cnpj, competencia, direcao_tela, entrada,
                   contagem_catalogo):
        try:
            with self.con:
                self.con.execute(
                    "INSERT INTO lotes VALUES (?, ?, ?, ?, ?, ?, NULL, ?, 'em_andamento', ?, NULL)",
                    (lote_id, execucao_id, cnpj, competencia, direcao_tela, entrada,
                     contagem_catalogo, _agora()))
        except sqlite3.IntegrityError:
            raise LoteInvalido(f"lote_id {lote_id} já foi usado") from None

    def fechar_lote(self, lote_id, arquivos, status_lote):
        with self.con:
            self.con.execute(
                "UPDATE lotes SET arquivos = ?, status_lote = ?, terminado_em = ? WHERE lote_id = ?",
                (arquivos, status_lote, _agora(), lote_id))

    def situacao(self, cnpj: str, chave: str, tipo: str, sha: str) -> str:
        hashes = {h for (h,) in self.con.execute(
            "SELECT sha256 FROM docs WHERE cnpj = ? AND chave = ? AND tipo = ?", (cnpj, chave, tipo))}
        if not hashes:
            return "novo"
        return "duplicado" if sha in hashes else "divergente"

    def nota_conhecida(self, cnpj: str, chave: str) -> bool:
        return self.con.execute("SELECT 1 FROM docs WHERE cnpj = ? AND chave = ? AND tipo IN ('NFE', 'CTE', 'NFSE')",
                                (cnpj, chave)).fetchone() is not None

    def registrar(self, cnpj, chave, tipo, sha, caminho_relativo, lote_id):
        with self.con:
            self.con.execute("INSERT INTO docs VALUES (?, ?, ?, ?, ?, ?, ?)",
                             (cnpj, chave, tipo, sha, str(caminho_relativo), lote_id, _agora()))

    def fechar(self):
        self.con.close()


def _agora() -> str:
    return datetime.now().isoformat(timespec="seconds")


# -------------------------------------------------------------- 4. organizar

def ler_lote(entrada: Path):
    """Gera (nome, bytes, erro) para cada arquivo do lote (pasta ou zip)."""
    if entrada.is_dir():
        arquivos = sorted(p for p in entrada.iterdir() if p.is_file() or p.is_symlink())
        if len(arquivos) > LIMITE_ARQUIVOS:
            raise LoteInvalido(f"lote com arquivos demais: {len(arquivos)}")
        for p in arquivos:
            if p.is_symlink():
                yield p.name, None, "atalho (link) no lugar de arquivo"
            elif p.stat().st_size > LIMITE_BYTES_ARQUIVO:
                yield p.name, None, "arquivo grande demais"
            else:
                yield p.name, p.read_bytes(), None
        return
    try:
        z = zipfile.ZipFile(entrada)
    except zipfile.BadZipFile:
        raise LoteInvalido(f"{entrada.name} não é um zip válido") from None
    with z:
        itens = [i for i in z.infolist() if not i.is_dir()]
        if len(itens) > LIMITE_ARQUIVOS:
            raise LoteInvalido(f"zip com arquivos demais: {len(itens)}")
        for info in itens:
            nome = info.filename
            if "/" in nome or "\\" in nome or nome.startswith(".") or ".." in nome:
                yield nome, None, "nome de arquivo inseguro dentro do zip"
            elif info.file_size > LIMITE_BYTES_ARQUIVO:
                yield nome, None, "arquivo grande demais"
            else:
                yield nome, z.read(info), None


def _nome_seguro(nome: str) -> str:
    return re.sub(r"[^0-9A-Za-z._-]", "_", nome)[:150] or "sem_nome"


def _gravar(destino: Path, conteudo: bytes) -> None:
    """Grava sem nunca sobrescrever (O_EXCL), legível só pelo dono."""
    destino.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(destino, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(conteudo)


def caminho_destino(cnpj: str, competencia: str, doc: Documento, direcao: str) -> Path:
    """Caminho relativo à pasta de saída. O mês é sempre o da emissão da nota:
    o evento (ex.: cancelamento) fica junto da nota, mesmo se for de outro mês.
    A chave de acesso traz o ano e o mês da emissão (AAMM): na NF-e/CT-e nas posições 3 a 6;
    na NFS-e nacional (50 dígitos) nas posições 37 a 40 (bateu com o dhEmi nas 26 da 644, 16/12)."""
    if doc.tipo in TIPOS_NOTA:
        data = doc.data
    else:
        aamm = doc.chave[36:40] if len(doc.chave) == 50 else doc.chave[2:6]
        data = f"20{aamm[:2]}-{aamm[2:]}"
    mes = data[:7] if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", data[:7]) else competencia
    base = Path("organizado", cnpj, mes, doc.modelo)
    if direcao == "EVENTO":
        return base / "EVENTOS" / f"{doc.chave}_{doc.tipo_evento}_{doc.seq_evento}.xml"
    return base / direcao / f"{doc.chave}.xml"


def status_do_lote(arquivos: int, contagem_catalogo: int | None) -> str:
    """Passo 12 da spec: conferir a quantidade exportada com a do catálogo."""
    if contagem_catalogo is None:
        return "nao_conferido"
    if arquivos == 0 and contagem_catalogo > 0:
        return "incompleto"       # exportação sem arquivos: alertar
    if arquivos != contagem_catalogo:
        return "conferencia"      # não enviar até alguém revisar
    return "ok"


class LogJson:
    """Uma linha JSON por evento. Sem senha e sem conteúdo fiscal além dos identificadores."""

    def __init__(self, arquivo: Path, **fixos):
        arquivo.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.arquivo, self.fixos = arquivo, fixos

    def __call__(self, passo: str, status: str, **extra):
        linha = {"ts": datetime.now().isoformat(timespec="milliseconds"), **self.fixos,
                 "passo": passo, "status": status,
                 **{k: v for k, v in extra.items() if v not in (None, "")}}
        fd = os.open(self.arquivo, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(linha, ensure_ascii=False) + "\n")


def processar_lote(entrada: Path, cnpj: str, competencia: str, saida: Path,
                   lote_id: str | None = None, *, execucao_id: str | None = None,
                   contagem_catalogo: int | None = None,
                   direcao_tela: str | None = None, documento: str = "nfe") -> dict:
    """documento: tela de onde veio o lote ("nfe", "cte" ou "nfse"); só muda a fonte e os avisos."""
    inicio = time.monotonic()
    lote_id = lote_id or uuid.uuid4().hex[:8]
    execucao_id = execucao_id or uuid.uuid4().hex[:8]
    if direcao_tela is not None and direcao_tela not in DIRECAO_DA_TELA:
        raise ValueError(f"direcao_tela inválida: {direcao_tela}")
    if documento not in FONTES:
        raise ValueError(f"documento inválido: {documento}")
    fonte = FONTES[documento]
    saida.mkdir(parents=True, exist_ok=True, mode=0o700)
    log = LogJson(saida / "logs" / "pos_processamento.jsonl", execucao_id=execucao_id,
                  lote_id=lote_id, cnpj=cnpj, competencia=competencia)
    indice = Indice(saida / "indice.sqlite")
    linhas = []
    try:
        indice.abrir_lote(lote_id, execucao_id, cnpj, competencia, direcao_tela, entrada.name,
                          contagem_catalogo)
        log("lote", "inicio", entrada=entrada.name, direcao_tela=direcao_tela, documento=documento)

        def quarentena(linha, n, nome, conteudo, passo, motivo):
            pasta = saida / "quarentena" / lote_id
            base = f"{n:05d}_{_nome_seguro(nome)}"
            if conteudo is not None:
                _gravar(pasta / base, conteudo)
            _gravar(pasta / (base + ".motivo.txt"), (motivo + "\n").encode())
            linha.update(status="quarentena", erro=motivo)
            log(passo, "quarentena", arquivo=nome, chave=linha["chave"], erro=motivo,
                evidencia=str((pasta / base).relative_to(saida)))

        try:
            for n, (nome, conteudo, erro) in enumerate(ler_lote(entrada), 1):
                linha = dict.fromkeys(CAMPOS_MANIFESTO, "")
                linha.update(lote_id=lote_id, cnpj_empresa=cnpj, competencia=competencia,
                             fonte=fonte, arquivo=nome)
                linhas.append(linha)
                if erro:
                    quarentena(linha, n, nome, None, "ler", erro)
                    continue
                sha = sha256(conteudo)
                linha["sha256"] = sha
                try:
                    doc = validar(conteudo)
                except XmlInvalido as e:
                    quarentena(linha, n, nome, conteudo, "validar", str(e))
                    continue
                linha.update(modelo=doc.modelo, chave=doc.chave, numero=doc.numero,
                             serie=doc.serie, data_emissao=doc.data,
                             cnpj_emitente=doc.cnpj_emitente,
                             cnpj_destinatario=doc.doc_destinatario,
                             valor_total=doc.valor_total, tipo_evento=doc.tipo_evento)
                direcao = classificar(doc, cnpj)
                if direcao is None:
                    quarentena(linha, n, nome, conteudo, "classificar",
                               "nenhum CNPJ é da empresa do lote (possível mistura de empresas)")
                    continue
                linha["direcao"] = direcao
                lista = avisos(doc, direcao, competencia, direcao_tela, documento)
                if (doc.tipo == "EVENTO" and cnpj not in (doc.cnpj_emitente, doc.cnpj_autor)
                        and not indice.nota_conhecida(cnpj, doc.chave)):
                    lista.append("evento de nota que não é da empresa e não está no índice")
                linha["aviso"] = "; ".join(lista)

                situacao = indice.situacao(cnpj, doc.chave, doc.chave_dedupe, sha)
                if situacao == "duplicado":
                    linha["status"] = "duplicado"
                    continue
                if situacao == "divergente":
                    quarentena(linha, n, nome, conteudo, "deduplicar",
                               "mesma chave já recebida com conteúdo diferente: conferir")
                    continue
                relativo = caminho_destino(cnpj, competencia, doc, direcao)
                destino = saida / relativo
                try:
                    _gravar(destino, conteudo)
                except FileExistsError:
                    pass   # sobra de uma execução interrompida: a conferência abaixo decide
                if sha256(destino.read_bytes()) != sha:
                    quarentena(linha, n, nome, conteudo, "organizar",
                               "arquivo no destino não confere com o original: conferir")
                    continue
                indice.registrar(cnpj, doc.chave, doc.chave_dedupe, sha, relativo, lote_id)
                linha["status"] = "ok"
        except BaseException as e:
            indice.fechar_lote(lote_id, len(linhas), "falhou")
            log("lote", "falhou", erro=f"{e.__class__.__name__}: {e}"[:300])
            raise

        status_lote = status_do_lote(len(linhas), contagem_catalogo)
        indice.fechar_lote(lote_id, len(linhas), status_lote)
    finally:
        indice.fechar()
    log("conferir_contagem", status_lote, arquivos=len(linhas), contagem_catalogo=contagem_catalogo)

    resumo = {
        "total": len(linhas),
        "ok": sum(l["status"] == "ok" for l in linhas),
        "duplicado": sum(l["status"] == "duplicado" for l in linhas),
        "quarentena": sum(l["status"] == "quarentena" for l in linhas),
        "com_aviso": sum(bool(l["aviso"]) for l in linhas),
        "por_direcao": {d: sum(l["direcao"] == d and l["status"] == "ok" for l in linhas)
                        for d in ("ENTRADA", "SAIDA", "EVENTO")},
    }
    manifesto = {"lote_id": lote_id, "execucao_id": execucao_id, "cnpj_empresa": cnpj,
                 "competencia": competencia, "fonte": fonte, "entrada": entrada.name,
                 "direcao_tela": direcao_tela, "contagem_catalogo": contagem_catalogo,
                 "status_lote": status_lote, "pode_enviar": status_lote == "ok",
                 "gerado_em": _agora(), "resumo": resumo, "itens": linhas}
    pasta_m = saida / "manifestos"
    _gravar(pasta_m / f"{lote_id}.json",
            json.dumps(manifesto, ensure_ascii=False, indent=2).encode())
    texto = io.StringIO()
    w = csv.DictWriter(texto, fieldnames=CAMPOS_MANIFESTO, delimiter=";")
    w.writeheader()
    w.writerows(linhas)
    _gravar(pasta_m / f"{lote_id}.csv", texto.getvalue().encode())
    log("lote", "fim", duracao_ms=round((time.monotonic() - inicio) * 1000),
        evidencia=f"manifestos/{lote_id}.json",
        **{k: v for k, v in resumo.items() if k != "por_direcao"})
    return manifesto


# ------------------------------------------------------- conferência (aceite)

def verificar(saida: Path) -> dict:
    """Critério de aceite 'Integridade': todo arquivo organizado abre, o hash
    bate com o índice e o CNPJ da empresa aparece na nota."""
    arquivo = saida / "indice.sqlite"
    if not arquivo.is_file():
        raise LoteInvalido(f"não há índice em {saida}")
    indice = Indice(arquivo)
    problemas, registrados = [], set()
    try:
        docs = indice.con.execute("SELECT cnpj, chave, sha256, caminho FROM docs").fetchall()
    finally:
        indice.fechar()
    for cnpj, chave, sha, caminho in docs:
        registrados.add(caminho)
        p = saida / caminho
        if not p.is_file():
            problemas.append(f"{caminho}: arquivo não encontrado")
            continue
        conteudo = p.read_bytes()
        if sha256(conteudo) != sha:
            problemas.append(f"{caminho}: hash diferente do registrado")
            continue
        try:
            doc = validar(conteudo)
        except XmlInvalido as e:
            problemas.append(f"{caminho}: {e}")
            continue
        if doc.chave != chave:
            problemas.append(f"{caminho}: chave diferente da registrada")
        elif doc.tipo in TIPOS_NOTA and classificar(doc, cnpj) is None:
            problemas.append(f"{caminho}: CNPJ da empresa não aparece na nota")
    pasta = saida / "organizado"
    if pasta.is_dir():
        for p in sorted(pasta.rglob("*")):
            if p.is_file() and str(p.relative_to(saida)) not in registrados:
                problemas.append(f"{p.relative_to(saida)}: arquivo fora do índice")
    return {"arquivos": len(docs), "problemas": problemas}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="comando", required=True)
    p = sub.add_parser("processar", help="processa um lote (zip ou pasta)")
    p.add_argument("entrada", type=Path, help="zip ou pasta do lote exportado")
    p.add_argument("--cnpj", required=True, help="CNPJ (14 dígitos) da empresa do lote")
    p.add_argument("--competencia", required=True, help="AAAA-MM do lote")
    p.add_argument("--saida", required=True, type=Path, help="pasta de saída (fora do código)")
    p.add_argument("--contagem-catalogo", type=int,
                   help="quantas notas o catálogo do Domínio listou (passo 12)")
    p.add_argument("--direcao-tela", choices=sorted(DIRECAO_DA_TELA),
                   help="opção marcada na tela na hora de exportar")
    p.add_argument("--documento", choices=sorted(FONTES), default="nfe",
                   help="tela de onde o lote veio (NF-e, CT-e ou NFS-e)")
    p.add_argument("--lote-id")
    p.add_argument("--execucao-id")
    v = sub.add_parser("verificar", help="confere a integridade de tudo que já foi organizado")
    v.add_argument("--saida", required=True, type=Path)
    a = ap.parse_args(argv)

    try:
        if a.comando == "verificar":
            r = verificar(a.saida.expanduser())
            print(json.dumps({"arquivos": r["arquivos"], "problemas": len(r["problemas"]),
                              "lista": r["problemas"][:50]}, ensure_ascii=False, indent=2))
            return 0 if not r["problemas"] else 1

        if not re.fullmatch(r"\d{14}", a.cnpj):
            ap.error("--cnpj deve ter 14 dígitos")
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", a.competencia):
            ap.error("--competencia deve ser AAAA-MM")
        for nome, valor in (("--lote-id", a.lote_id), ("--execucao-id", a.execucao_id)):
            if valor is not None and not re.fullmatch(r"[0-9A-Za-z_-]{1,40}", valor):
                ap.error(f"{nome} só aceita letras, números, _ e -")
        if a.contagem_catalogo is not None and a.contagem_catalogo < 0:
            ap.error("--contagem-catalogo não pode ser negativa")
        entrada = a.entrada.expanduser()
        if not entrada.exists():
            ap.error(f"não encontrei {entrada}")
        m = processar_lote(entrada, a.cnpj, a.competencia, a.saida.expanduser(), a.lote_id,
                           execucao_id=a.execucao_id, contagem_catalogo=a.contagem_catalogo,
                           direcao_tela=a.direcao_tela, documento=a.documento)
    except LoteInvalido as e:
        print(f"erro: {e}", file=sys.stderr)
        return 3
    print(json.dumps({"lote_id": m["lote_id"], "status_lote": m["status_lote"],
                      "pode_enviar": m["pode_enviar"], **m["resumo"]}, ensure_ascii=False))
    if not m["pode_enviar"]:
        return 2
    return 1 if m["resumo"]["quarentena"] else 0


if __name__ == "__main__":
    sys.exit(main())
