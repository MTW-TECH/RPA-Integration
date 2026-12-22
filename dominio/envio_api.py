#!/usr/bin/env python3
"""Envio das notas organizadas para a API do MakethePrice (Lev Notas): passo "enviar" do robô.

- Nota (entrada ou saída): POST /stored_files/mtw-integration/upload-nota {base64_string, key, cnpj}
- Cancelamento (evento 110111): POST /stored_files/mtw-integration/upload-cancelamento {base64_string, cnpj}
- CT-e (modelo 57): POST /stored_files/mtw-integration/upload-cte {base64_string}. Essa rota não recebe o
  CNPJ: escolhe a empresa pelo remetente e, se ele não estiver cadastrado, pelo destinatário. Por isso só
  vai o CT-e em que a empresa é a remetente, e só depois que a API já aceitou uma NF-e dela (prova de que
  ela está cadastrada lá); os outros ficam no índice até a rota receber o CNPJ. Cancelamento de CT-e e
  CT-e OS (67) não vão: a API ainda não tem rota para eles.
- NFS-e do padrão nacional: POST /stored_files/mtw-integration/upload-nfse-nacional {base64_string}. Também
  sem CNPJ: a rota escolhe a empresa pelo tomador e, se ele não estiver cadastrado, pelo prestador. Por
  isso só vai a NFS-e em que a empresa é a tomadora (entrada); as de saída ficam no índice. Se a API
  disser que gravou como SAIDA (a empresa não está cadastrada lá e a nota foi para o prestador), as
  outras NFS-e da empresa param. Cancelamento de NFS-e ainda não é organizado (sem amostra).

Login no Cognito por SRP, o mesmo do portal (o app client só aceita SRP). E-mail e senha ficam no
keyring (serviço [api] cofre do config.toml). Senha e token nunca vão para a tela nem para o log.
O que já foi enviado fica em <saida>/envios.sqlite: reexecutar não reenvia. A ordem é notas primeiro,
cancelamentos depois; cancelamento de nota que não estava na base é tentado de novo quando a nota for
entregue por nós. Os CT-e e as NFS-e vão por último, para um problema neles não atrasar as NF-e.

Uso (fora do robô):
    python envio_api.py --cnpj 11222333000181 --simular
    python envio_api.py --cnpj 11222333000181 --limite 5
"""
import argparse
import base64
import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pos_processamento as pp

ROTA_NOTA = "/stored_files/mtw-integration/upload-nota"
ROTA_CANCELAMENTO = "/stored_files/mtw-integration/upload-cancelamento"
ROTA_CTE = "/stored_files/mtw-integration/upload-cte"
ROTA_NFSE = "/stored_files/mtw-integration/upload-nfse-nacional"
EVENTO_CANCELAMENTO = "110111"
EVENTO_CANCELAMENTO_NFSE = "101101"      # NFS-e nacional (1ª amostra: 644, 16/12)
MODELO_NFE = "55"   # upload-nota e upload-cancelamento são só de NF-e (o cancelamento de CT-e também é 110111)
MODELO_CTE = "57"   # upload-cte: CT-e normal; CT-e OS (67) não tem remetente nem destinatário e a rota recusa
# lotes que podem ir: "ok" (contagem conferida) e "nao_conferido" (o robô ainda não lê a contagem do
# catálogo). "conferencia", "incompleto", "falhou" e "em_andamento" ficam para alguém olhar.
STATUS_LOTE_ENVIAVEL = ("ok", "nao_conferido")
FINAIS = ("enviada", "ja_existia", "cancelada", "recusada")   # não reenviar
TEMPO_LIMITE_S = 40                  # o API Gateway corta em ~30 s
ERROS_SEGUIDOS_MAX = 3               # API fora do ar: para e deixa o resto para a próxima execução
RENOVAR_TOKEN_S = 300                # renova o login 5 min antes de o token vencer

# Grupo de 3072 bits do RFC 3526 (o mesmo do Amplify/Cognito); conferido com o openssl (modp_3072).
N_HEX = (
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74"
    "020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B302B0A6DF25F1437"
    "4FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF05"
    "98DA48361C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB"
    "9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF695581718"
    "3995497CEA956AE515D2261898FA051015728E5A8AAAC42DAD33170D04507A33"
    "A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7"
    "ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864"
    "D87602733EC86A64521F2B18177B200CBBE117577A615D6C770988C0BAD946E2"
    "08E24FA074E5AB3143DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF"
)
G_HEX = "2"


class ErroFatal(Exception):
    """Não adianta continuar enviando (login ou acesso recusado, API fora do ar)."""


class RotaInexistente(ErroFatal):
    """A API ainda não tem a rota (ex.: cancelamento antes de publicada): para só esse tipo."""


class NfseEmOutraEmpresa(ErroFatal):
    """A API gravou a NFS-e como SAIDA: a empresa não está cadastrada lá. Para só as NFS-e."""

    def __init__(self, msg: str, resultado: "Resultado"):
        super().__init__(msg)
        self.resultado = resultado


@dataclass
class Resultado:
    situacao: str          # enviada, ja_existia, cancelada, nao_encontrada, recusada, erro
    http: int
    mensagem: str


# ------------------------------------------------------------------ login (SRP)

def _hx(n: int) -> str:
    return "%x" % n


def _pad(v) -> str:
    s = v if isinstance(v, str) else _hx(v)
    if len(s) % 2:
        return "0" + s
    return "00" + s if s[0] in "89abcdefABCDEF" else s


def _hhash(hexstr: str) -> str:
    return hashlib.sha256(bytes.fromhex(hexstr)).hexdigest().zfill(64)


def _validade(token: str) -> float:
    corpo = token.split(".")[1]
    return float(json.loads(base64.urlsafe_b64decode(corpo + "=" * (-len(corpo) % 4)))["exp"])


class Cognito:
    def __init__(self, regiao: str, pool_id: str, cliente_id: str, credenciais, abrir=None):
        """credenciais() -> (email, senha): lida só na hora do login, nunca guardada."""
        self.url = f"https://cognito-idp.{regiao}.amazonaws.com/"
        self.pool_id, self.cliente_id = pool_id, cliente_id
        self.credenciais = credenciais
        self.abrir = abrir or urllib.request.urlopen
        self._token, self._vence = None, 0.0

    def token(self) -> str:
        if not self._token or time.time() > self._vence - RENOVAR_TOKEN_S:
            self._token = self._login()
            self._vence = _validade(self._token)
        return self._token

    def invalidar(self):
        self._token, self._vence = None, 0.0

    def _chamar(self, acao: str, corpo: dict) -> dict:
        req = urllib.request.Request(
            self.url, data=json.dumps(corpo).encode(),
            headers={"Content-Type": "application/x-amz-json-1.1",
                     "X-Amz-Target": f"AWSCognitoIdentityProviderService.{acao}"})
        try:
            with self.abrir(req, timeout=TEMPO_LIMITE_S) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            erro = json.loads(e.read() or b"{}")
            raise ErroFatal(f"login recusado pelo Cognito: {erro.get('__type')} - {erro.get('message')}") from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise ErroFatal(f"sem resposta do Cognito ({type(e).__name__})") from None

    def _login(self) -> str:
        email, senha = self.credenciais()
        N, g = int(N_HEX, 16), int(G_HEX, 16)
        k = int(_hhash("00" + N_HEX + "0" + G_HEX), 16)
        a = int.from_bytes(secrets.token_bytes(128), "big") % N
        A = pow(g, a, N)
        r1 = self._chamar("InitiateAuth", {"AuthFlow": "USER_SRP_AUTH", "ClientId": self.cliente_id,
                                           "AuthParameters": {"USERNAME": email, "SRP_A": _hx(A)}})
        if r1.get("ChallengeName") != "PASSWORD_VERIFIER":
            raise ErroFatal(f"login pediu uma etapa inesperada: {r1.get('ChallengeName')}")
        p = r1["ChallengeParameters"]
        user_id, B, bloco = p["USER_ID_FOR_SRP"], int(p["SRP_B"], 16), p["SECRET_BLOCK"]
        if B % N == 0:
            raise ErroFatal("resposta inválida do Cognito")
        u = int(_hhash(_pad(A) + _pad(B)), 16)
        pool = self.pool_id.split("_")[1]
        x = int(_hhash(_pad(p["SALT"]) + hashlib.sha256(f"{pool}{user_id}:{senha}".encode())
                       .hexdigest().zfill(64)), 16)
        senha = None
        S = pow(B - k * pow(g, x, N), a + u * x, N)
        prk = hmac.new(bytes.fromhex(_pad(_hx(u))), bytes.fromhex(_pad(S)), hashlib.sha256).digest()
        chave = hmac.new(prk, b"Caldera Derived Key\x01", hashlib.sha256).digest()[:16]
        agora = re.sub(r" 0(\d) ", r" \1 ",
                       dt.datetime.now(dt.timezone.utc).strftime("%a %b %d %H:%M:%S UTC %Y"))
        msg = pool.encode() + user_id.encode() + base64.b64decode(bloco) + agora.encode()
        assinatura = base64.b64encode(hmac.new(chave, msg, hashlib.sha256).digest()).decode()
        r2 = self._chamar("RespondToAuthChallenge", {
            "ChallengeName": "PASSWORD_VERIFIER", "ClientId": self.cliente_id,
            "ChallengeResponses": {"USERNAME": user_id, "TIMESTAMP": agora,
                                   "PASSWORD_CLAIM_SECRET_BLOCK": bloco, "PASSWORD_CLAIM_SIGNATURE": assinatura}})
        if "AuthenticationResult" not in r2:
            raise ErroFatal(f"login pediu outra etapa: {r2.get('ChallengeName')}")
        return r2["AuthenticationResult"]["IdToken"]


# ------------------------------------------------------------------ API

def _json(texto: str) -> dict:
    try:
        corpo = json.loads(texto)
        return corpo if isinstance(corpo, dict) else {}
    except ValueError:
        return {}


def _curta(texto: str, n: int = 300) -> str:
    return " ".join(str(texto).split())[:n]


def ler_resposta_nota(http: int, texto: str) -> Resultado:
    """upload-nota responde HTTP 200 até no erro: o resultado real vem no corpo ({message, status})."""
    corpo = _json(texto)
    msg = _curta(corpo.get("message") or corpo.get("erro") or texto)
    if http in (401, 403):
        raise ErroFatal(f"a API recusou o acesso (HTTP {http}): {msg}")
    if http == 0 or http >= 500:
        return Resultado("erro", http, msg)
    if http != 200:
        return Resultado("recusada", http, msg)
    status = corpo.get("status")
    if status == 200:
        return Resultado("enviada", http, msg)
    if "já existe" in msg.lower():
        return Resultado("ja_existia", http, msg)
    if "falha no upload" in msg.lower():           # exceção dentro da API: tenta de novo depois
        return Resultado("erro", http, msg)
    if isinstance(status, int) and 400 <= status < 500:
        return Resultado("recusada", http, msg)
    return Resultado("erro", http, msg)


def ler_resposta_cancelamento(http: int, texto: str) -> Resultado:
    """upload-cancelamento responde com o status HTTP real."""
    corpo = _json(texto)
    msg = _curta(corpo.get("mensagem") or corpo.get("message") or corpo.get("erro") or texto)
    if http in (401, 403):
        raise ErroFatal(f"a API recusou o acesso (HTTP {http}): {msg}")
    if http in (404, 405):
        raise RotaInexistente("a API ainda não tem a rota de cancelamento (upload-cancelamento)")
    if http == 200:
        status = corpo.get("status")
        if status == "CANCELADA":
            return Resultado("cancelada", http, msg)
        if status == "NAO_ENCONTRADA":
            return Resultado("nao_encontrada", http, msg)
        return Resultado("erro", http, msg)
    if http == 0 or http >= 500:
        return Resultado("erro", http, msg)
    return Resultado("recusada", http, msg)


def ler_resposta_cte(http: int, texto: str) -> Resultado:
    """upload-cte responde com o status HTTP real. O "já existe" do NotaAvulsa volta como 400, em texto
    (sem JSON) e às vezes sem acento certo: procura só "existe na base"."""
    corpo = _json(texto)
    msg = _curta(corpo.get("message") or corpo.get("erro") or texto)
    if http in (401, 403):
        raise ErroFatal(f"a API recusou o acesso (HTTP {http}): {msg}")
    if http in (404, 405):
        raise RotaInexistente("a API não tem a rota de CT-e (upload-cte)")
    if http == 200:
        return Resultado("enviada", http, msg)
    if "existe na base" in msg.lower():
        return Resultado("ja_existia", http, msg)
    if http == 0 or http >= 500 or msg.startswith("Erro CTe:"):   # "Erro CTe:" = o MakethePrice não falou
        return Resultado("erro", http, msg)                     # com o NotaAvulsa: tenta de novo depois
    return Resultado("recusada", http, msg)


def ler_resposta_nfse(http: int, texto: str, chave: str) -> Resultado:
    """upload-nfse-nacional responde com o status HTTP real. No 200, o NotaAvulsa diz em "data.notas" o
    que fez com cada chave: CAPTURADA (gravou) ou JA_EXISTENTE, e com qual tipo (ENTRADA/SAIDA).
    A chave volta com o tipo no fim ("<chave>_ENTRADA"; visto em dev, 16/12) e pode vir também a nota
    espelho de outra empresa cadastrada que está no XML ("<chave>_SAIDA" do prestador): vale a ENTRADA."""
    corpo = _json(texto)
    msg = _curta(corpo.get("message") or corpo.get("erro") or texto)
    if http in (401, 403):
        raise ErroFatal(f"a API recusou o acesso (HTTP {http}): {msg}")
    if http in (404, 405):
        raise RotaInexistente("a API não tem a rota de NFS-e (upload-nfse-nacional)")
    if http != 200:
        if "existe na base" in msg.lower():
            return Resultado("ja_existia", http, msg)
        if http == 0 or http >= 500 or msg.startswith("Erro NFSe Nacional:"):   # o MakethePrice não falou
            return Resultado("erro", http, msg)                                 # com o NotaAvulsa
        return Resultado("recusada", http, msg)
    dados = corpo.get("data") if isinstance(corpo.get("data"), dict) else {}
    itens = [i for i in dados.get("notas") or [] if isinstance(i, dict)]
    da_chave = [i for i in itens if str(i.get("chave") or "").split("_")[0] == chave]
    item = next((i for i in da_chave if i.get("tipoNota") == "ENTRADA"), da_chave[0] if da_chave else None)
    if item is None:
        return Resultado("erro", http, f"a API não devolveu a chave enviada: {msg}")
    situacao = {"CAPTURADA": "enviada", "JA_EXISTENTE": "ja_existia"}.get(item.get("status"))
    if situacao is None:
        return Resultado("erro", http, f"situação desconhecida na resposta: {item.get('status')}")
    r = Resultado(situacao, http, _curta(item.get("mensagem") or msg))
    if item.get("tipoNota") != "ENTRADA":
        raise NfseEmOutraEmpresa(f"a API gravou a NFS-e como {item.get('tipoNota')}: a empresa não parece "
                                 "cadastrada no Lev Notas (a nota foi para o prestador)", r)
    return r


class Api:
    def __init__(self, base_url: str, cognito: Cognito, abrir=None):
        if not base_url.startswith("https://"):
            raise ValueError("a API precisa ser https")
        self.base_url = base_url.rstrip("/")
        self.cognito = cognito
        self.abrir = abrir or urllib.request.urlopen

    def _post(self, rota: str, corpo: dict) -> tuple[int, str]:
        return self.chamar("POST", rota, corpo)

    def chamar(self, metodo: str, rota: str, corpo: dict | None = None) -> tuple[int, str]:
        """(HTTP, texto) da rota; 0 = sem resposta. Também usado pela fila.py (GET e PUT)."""
        dados = None if corpo is None else json.dumps(corpo).encode()
        for tentativa in (1, 2):                       # 401: token vencido -> novo login, uma vez
            req = urllib.request.Request(
                self.base_url + rota, data=dados, method=metodo,
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {self.cognito.token()}"})
            try:
                with self.abrir(req, timeout=TEMPO_LIMITE_S) as r:
                    return r.status, r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                if e.code == 401 and tentativa == 1:
                    self.cognito.invalidar()
                    continue
                return e.code, e.read().decode("utf-8", "replace")
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                return 0, f"sem resposta da API ({type(e).__name__})"
        return 401, "login recusado"

    def enviar_nota(self, xml: bytes, direcao: str, cnpj: str) -> Resultado:
        if direcao not in ("ENTRADA", "SAIDA"):
            raise ValueError(f"direção inválida: {direcao}")
        http, texto = self._post(ROTA_NOTA, {"base64_string": base64.b64encode(xml).decode(),
                                             "key": direcao, "cnpj": cnpj})
        return ler_resposta_nota(http, texto)

    def enviar_cancelamento(self, xml: bytes, cnpj: str) -> Resultado:
        http, texto = self._post(ROTA_CANCELAMENTO, {"base64_string": base64.b64encode(xml).decode(),
                                                     "cnpj": cnpj})
        return ler_resposta_cancelamento(http, texto)

    def enviar_cte(self, xml: bytes) -> Resultado:
        """Só para CT-e que passou em cte_fica (a rota não recebe o CNPJ da empresa)."""
        http, texto = self._post(ROTA_CTE, {"base64_string": base64.b64encode(xml).decode()})
        return ler_resposta_cte(http, texto)

    def enviar_nfse(self, xml: bytes, chave: str) -> Resultado:
        """Só para NFS-e de entrada (a rota não recebe o CNPJ da empresa; escolhe pelo tomador)."""
        http, texto = self._post(ROTA_NFSE, {"base64_string": base64.b64encode(xml).decode()})
        return ler_resposta_nfse(http, texto, chave)


def criar_api(cfg: dict) -> Api:
    """Api a partir do [api] do config.toml; e-mail e senha do keyring."""
    import keyring
    c = cfg["api"]

    def credenciais():
        email = keyring.get_password(c["cofre"], "email")
        senha = keyring.get_password(c["cofre"], email or "")
        if not email or not senha:
            raise ErroFatal(f"login da API não está no keyring (serviço {c['cofre']})")
        return email, senha

    return Api(c["base_url"], Cognito(c.get("regiao", "us-east-1"), c["pool_id"], c["cliente_id"], credenciais))


# ------------------------------------------------------------------ o que enviar

class Envios:
    """O que já foi enviado, por empresa (SQLite na pasta de saída, ao lado do índice)."""

    def __init__(self, arquivo: Path):
        self.con = sqlite3.connect(arquivo)
        self.con.executescript("""
            CREATE TABLE IF NOT EXISTS envios (
                cnpj TEXT, chave TEXT, tipo TEXT, sha256 TEXT, situacao TEXT, http INTEGER,
                mensagem TEXT, tentativas INTEGER, primeiro_em TEXT, atualizado_em TEXT,
                PRIMARY KEY (cnpj, chave, tipo, sha256));
        """)

    def situacao(self, cnpj, chave, tipo, sha) -> str | None:
        linha = self.con.execute("SELECT situacao FROM envios WHERE cnpj=? AND chave=? AND tipo=? AND sha256=?",
                                 (cnpj, chave, tipo, sha)).fetchone()
        return linha[0] if linha else None

    def nota_entregue(self, cnpj, chave) -> bool:
        return self.con.execute("SELECT 1 FROM envios WHERE cnpj=? AND chave=? AND tipo='NFE' "
                                "AND situacao IN ('enviada', 'ja_existia')", (cnpj, chave)).fetchone() is not None

    def empresa_confirmada(self, cnpj) -> bool:
        """A API já aceitou uma NF-e desta empresa. upload-nota recebe o CNPJ e só grava (ou diz "já existe")
        se a empresa está cadastrada no Lev Notas: é a prova de que o CT-e não vai cair em outra empresa."""
        return self.con.execute("SELECT 1 FROM envios WHERE cnpj=? AND tipo='NFE' "
                                "AND situacao IN ('enviada', 'ja_existia') LIMIT 1", (cnpj,)).fetchone() is not None

    def registrar(self, cnpj, chave, tipo, sha, r: Resultado):
        agora = pp._agora()
        with self.con:
            self.con.execute("""
                INSERT INTO envios VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT (cnpj, chave, tipo, sha256) DO UPDATE SET situacao=excluded.situacao,
                    http=excluded.http, mensagem=excluded.mensagem, tentativas=tentativas + 1,
                    atualizado_em=excluded.atualizado_em""",
                (cnpj, chave, tipo, sha, r.situacao, r.http, r.mensagem, agora, agora))

    def fechar(self):
        self.con.close()


@dataclass
class Doc:
    chave: str
    tipo: str              # "NFE", "CTE", "NFSE" ou "<tpEvento>_<seq>", como no índice
    sha256: str
    caminho: str
    direcao: str           # ENTRADA, SAIDA, CANCELAMENTO (de NF-e), CTE ou NFSE
    cancelada: bool = False  # NFS-e com cancelamento guardado: segura até a API receber o cancelamento

    @property
    def cancelamento(self) -> bool:
        return self.direcao == "CANCELAMENTO"

    @property
    def cte(self) -> bool:
        return self.direcao == "CTE"

    @property
    def nfse(self) -> bool:
        return self.direcao == "NFSE"


def nfse_fica(doc: Doc) -> str | None:
    """Por que esta NFS-e ainda não vai para a API (None = pode ir): só a de entrada (empresa tomadora)
    e sem cancelamento guardado (a API ainda não recebe o cancelamento: entraria como autorizada)."""
    if doc.cancelada:
        return "cancelada"
    return None if Path(doc.caminho).parent.name == "ENTRADA" else "empresa_e_prestadora"


def remetente_cte(conteudo: bytes) -> str:
    """CNPJ do remetente do CT-e (a rota upload-cte só olha o CNPJ); "" se não tiver ou o XML não abrir."""
    try:
        raiz = pp.fromstring(conteudo, forbid_dtd=True)
    except (pp.ParseError, pp.DefusedXmlException):
        return ""
    inf = raiz.find(f".//{pp.NS_CTE}infCte")
    return pp._txt(inf.find(pp.NS_CTE + "rem"), "CNPJ", pp.NS_CTE) if inf is not None else ""


def cte_fica(conteudo: bytes, cnpj: str, envios: Envios) -> str | None:
    """Por que este CT-e ainda não vai para a API (None = pode ir)."""
    if remetente_cte(conteudo) != cnpj:
        return "empresa_nao_e_remetente"       # a rota escolheria a empresa pelo remetente (outra)
    if not envios.empresa_confirmada(cnpj):
        return "empresa_nao_confirmada"        # sem cadastro, a rota cairia no destinatário
    return None


def pendentes(saida: Path, cnpj: str, envios: Envios, chaves: set[str] | None = None) -> list[Doc]:
    """Notas, cancelamentos, CT-e e NFS-e organizados desta empresa que ainda não foram entregues.
    Notas primeiro (a API só cancela nota que já está na base), depois cancelamentos, CT-e e NFS-e.
    chaves: só estas (teste com amostra); a nota e o cancelamento da mesma chave vão juntos."""
    indice = saida / "indice.sqlite"
    if not indice.exists():
        return []
    con = sqlite3.connect(f"file:{indice}?mode=ro", uri=True)
    try:
        linhas = con.execute(
            f"""SELECT d.chave, d.tipo, d.sha256, d.caminho FROM docs d JOIN lotes l ON l.lote_id = d.lote_id
                WHERE d.cnpj = ? AND l.status_lote IN ({",".join("?" * len(STATUS_LOTE_ENVIAVEL))})
                ORDER BY d.registrado_em, d.caminho""", (cnpj, *STATUS_LOTE_ENVIAVEL)).fetchall()
    finally:
        con.close()
    notas, cancelamentos, ctes, nfses = [], [], [], []
    nfses_canceladas = {chave for chave, tipo, _, _ in linhas
                        if len(chave) == 50 and tipo.startswith(EVENTO_CANCELAMENTO_NFSE + "_")}
    for chave, tipo, sha, caminho in linhas:
        modelo = chave[20:22]                          # (na NFS-e, chave de 50 dígitos, não é o modelo)
        if tipo == "NFSE":
            direcao, destino = "NFSE", nfses           # entrada ou saída: nfse_fica decide
        elif len(chave) == 50:
            continue                                   # evento de NFS-e (cancelamento): sem rota na API ainda
        elif modelo == MODELO_CTE and tipo == "CTE":
            direcao, destino = "CTE", ctes             # entrada ou saída: a API decide pelo XML
        elif modelo != MODELO_NFE:
            continue                                   # cancelamento de CT-e, CT-e OS: sem rota na API
        elif tipo == "NFE":
            direcao = Path(caminho).parent.name
            if direcao not in ("ENTRADA", "SAIDA"):
                continue
            destino = notas
        elif tipo.startswith(EVENTO_CANCELAMENTO + "_"):
            direcao, destino = "CANCELAMENTO", cancelamentos
        else:
            continue                                   # outros eventos: a API não recebe
        if chaves is not None and chave not in chaves:
            continue
        if envios.situacao(cnpj, chave, tipo, sha) in FINAIS:
            continue
        destino.append(Doc(chave, tipo, sha, caminho, direcao,
                           cancelada=tipo == "NFSE" and chave in nfses_canceladas))
    return notas + cancelamentos + ctes + nfses


def enviar(saida: Path, cnpj: str, api: Api | None, *, limite: int | None = None, simular: bool = False,
           execucao_id: str | None = None, chaves: set[str] | None = None) -> dict:
    """Envia o que falta desta empresa. Devolve o resumo; "parado" diz por que parou antes do fim.
    chaves: só estas (teste com amostra)."""
    envios = Envios(saida / "envios.sqlite")
    try:
        lista = pendentes(saida, cnpj, envios, chaves)
        resumo = Counter()
        resumo["pendentes"] = len(lista)
        if simular:
            for d in lista:
                if d.nfse:
                    motivo = nfse_fica(d)
                    resumo[f"nfse_{motivo}" if motivo else "nfse"] += 1
                    continue
                motivo = d.cte and cte_fica((saida / d.caminho).read_bytes(), cnpj, envios)
                resumo[f"cte_{motivo}" if motivo else d.direcao.lower()] += 1
            return {"simulado": True, **resumo}
        log = pp.LogJson(saida / "logs" / "envio_api.jsonl", execucao_id=execucao_id, cnpj=cnpj)
        log("enviar", "inicio", pendentes=len(lista), limite=limite)
        chamadas = erros_seguidos = 0
        parado = cancelamento_parado = cte_parado = nfse_parado = None
        for doc in lista:
            if (parado or (limite is not None and chamadas >= limite) or (doc.cancelamento and cancelamento_parado)
                    or (doc.cte and cte_parado) or (doc.nfse and nfse_parado)):
                resumo["ficaram_para_depois"] += 1
                continue
            if (doc.cancelamento and envios.situacao(cnpj, doc.chave, doc.tipo, doc.sha256) == "nao_encontrada"
                    and not envios.nota_entregue(cnpj, doc.chave)):
                resumo["aguardando_a_nota"] += 1       # já tentado: a nota não está na base
                continue
            conteudo = (saida / doc.caminho).read_bytes()
            if pp.sha256(conteudo) != doc.sha256:
                r = Resultado("recusada", 0, "arquivo organizado não confere com o índice: conferir")
            else:
                motivo = nfse_fica(doc) if doc.nfse else doc.cte and cte_fica(conteudo, cnpj, envios)
                if motivo:                             # não registra: volta a ser avaliado na próxima
                    resumo[f"{'nfse' if doc.nfse else 'cte'}_{motivo}"] += 1
                    continue
                try:
                    if doc.cancelamento:
                        r = api.enviar_cancelamento(conteudo, cnpj)
                    elif doc.cte:
                        r = api.enviar_cte(conteudo)
                    elif doc.nfse:
                        r = api.enviar_nfse(conteudo, doc.chave)
                    else:
                        r = api.enviar_nota(conteudo, doc.direcao, cnpj)
                except NfseEmOutraEmpresa as e:        # já gravou: registra e para só as NFS-e
                    r, nfse_parado = e.resultado, str(e)
                    log("enviar", "aviso", chave=doc.chave, erro=str(e))
                except RotaInexistente as e:
                    if doc.cte:
                        cte_parado = str(e)
                    elif doc.nfse:
                        nfse_parado = str(e)
                    else:
                        cancelamento_parado = str(e)
                    log("enviar", "aviso", chave=doc.chave, erro=str(e))
                    resumo["ficaram_para_depois"] += 1
                    continue
                except ErroFatal as e:
                    parado = str(e)
                    log("enviar", "parado", chave=doc.chave, erro=str(e))
                    resumo["ficaram_para_depois"] += 1
                    continue
                chamadas += 1
            envios.registrar(cnpj, doc.chave, doc.tipo, doc.sha256, r)
            resumo[r.situacao] += 1
            log("enviar", r.situacao, chave=doc.chave, tipo=doc.tipo, direcao=doc.direcao, http=r.http,
                mensagem=r.mensagem if r.situacao not in ("enviada", "cancelada") else None)
            erros_seguidos = erros_seguidos + 1 if r.situacao == "erro" else 0
            if erros_seguidos >= ERROS_SEGUIDOS_MAX:
                parado = f"{erros_seguidos} erros seguidos na API (último: {r.mensagem}); o resto fica para depois"
        saida_resumo = dict(resumo)
        if parado:
            saida_resumo["parado"] = parado
        if cancelamento_parado:
            saida_resumo["cancelamentos_parados"] = cancelamento_parado
        if cte_parado:
            saida_resumo["cte_parados"] = cte_parado
        if nfse_parado:
            saida_resumo["nfse_paradas"] = nfse_parado
        log("enviar", "fim", **{k: v for k, v in saida_resumo.items() if k not in ("parado",)})
        return saida_resumo
    finally:
        envios.fechar()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cnpj", required=True)
    ap.add_argument("--saida", type=Path, help="pasta do pós-processamento (padrão: <dados>/processado)")
    ap.add_argument("--limite", type=int, help="no máximo N chamadas à API nesta execução")
    ap.add_argument("--simular", action="store_true", help="só conta o que falta enviar")
    ap.add_argument("--chaves", help="teste com amostra: só estas chaves (separadas por vírgula), "
                                     "nota e cancelamento de cada uma (NFS-e: chave de 50 dígitos)")
    args = ap.parse_args(argv)
    if not re.fullmatch(r"\d{14}", args.cnpj):
        ap.error("CNPJ deve ter 14 dígitos")
    if args.limite is not None and args.limite < 1:
        ap.error("--limite deve ser 1 ou mais")
    chaves = None
    if args.chaves is not None:
        chaves = {c.strip() for c in args.chaves.split(",") if c.strip()}
        if not chaves or any(not re.fullmatch(r"\d{44}|\d{50}", c) for c in chaves):
            ap.error("--chaves: chaves de 44 dígitos (50 na NFS-e), separadas por vírgula")
    import robo
    cfg = robo.carregar_config()
    saida = args.saida or cfg["dados"]["pasta"] / "processado"
    api = None if args.simular else criar_api(cfg)
    resumo = enviar(saida, args.cnpj, api, limite=args.limite, simular=args.simular, chaves=chaves)
    print(json.dumps(resumo, ensure_ascii=False, indent=1))
    return 2 if "parado" in resumo else 0


if __name__ == "__main__":
    sys.exit(main())
