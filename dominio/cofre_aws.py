"""Cofre de senhas da AWS (Secrets Manager) no lugar do cofre do sistema, para a EC2.

O robô continua chamando keyring.get_password(serviço, usuário); na EC2 a resposta vem do
segredo "rpa/<serviço>" (ex.: rpa/rpa-dominio-mda). Nada muda no resto do código.

Ligar (na EC2):
    export PYTHON_KEYRING_BACKEND=cofre_aws.CofreAws
    export AWS_REGION=us-east-1          # padrão: us-east-1

Formato de cada segredo (JSON, cadastrado no console por quem tem a senha):
    {"usuario": "...", "senha": "..."}   servidor da MDA, Domínio
    {"email": "...", "senha": "..."}     API do Lev Notas

Só leitura: daqui não se grava nem se apaga senha. A senha nunca vai para a tela nem para o log.
"""
from __future__ import annotations

import json
import os

from jaraco.classes import properties
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError, PasswordSetError

NOME = "cofre_aws.CofreAws"
PREFIXO = "rpa/"


def _regiao() -> str:
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"


class CofreAws(KeyringBackend):
    """Backend do keyring que lê do Secrets Manager. Só vale quando escolhido no
    PYTHON_KEYRING_BACKEND: nunca é escolhido sozinho no lugar do cofre desta máquina."""

    @properties.classproperty
    def priority(cls) -> float:
        if os.environ.get("PYTHON_KEYRING_BACKEND") != NOME:
            raise RuntimeError(f"cofre da AWS só com PYTHON_KEYRING_BACKEND={NOME}")
        return 1

    def __init__(self, cliente=None):
        super().__init__()
        self._cliente = cliente
        self._lidos: dict[str, dict | None] = {}

    def _segredo(self, servico: str) -> dict | None:
        if servico not in self._lidos:
            if self._cliente is None:
                import boto3  # só na EC2; os testes passam um cliente falso
                self._cliente = boto3.client("secretsmanager", region_name=_regiao())
            try:
                r = self._cliente.get_secret_value(SecretId=PREFIXO + servico)
            except Exception as e:
                codigo = getattr(e, "response", {}).get("Error", {}).get("Code")
                if codigo == "ResourceNotFoundException":
                    self._lidos[servico] = None
                    return None
                raise
            dados = json.loads(r["SecretString"])
            if not isinstance(dados, dict):
                raise ValueError(f"segredo {PREFIXO}{servico} não é um JSON de chave e valor")
            self._lidos[servico] = dados
        return self._lidos[servico]

    def get_password(self, service: str, username: str) -> str | None:
        dados = self._segredo(service)
        if not dados:
            return None
        if username != "senha" and username in dados:
            return dados[username]                       # ex.: ("rpa-dominio-api-dev", "email")
        if username in (dados.get("usuario"), dados.get("email")):
            return dados.get("senha")
        return None

    def set_password(self, service: str, username: str, password: str) -> None:
        raise PasswordSetError("o cofre da AWS é só leitura: cadastre a senha no Secrets Manager")

    def delete_password(self, service: str, username: str) -> None:
        raise PasswordDeleteError("o cofre da AWS é só leitura: apague no Secrets Manager")
