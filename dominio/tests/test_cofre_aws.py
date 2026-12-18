"""Testes do cofre da AWS (cofre_aws) com um Secrets Manager falso: nada sai desta máquina.
Senhas inventadas."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))
import cofre_aws  # noqa: E402
from keyring.errors import PasswordDeleteError, PasswordSetError  # noqa: E402


class ErroAws(Exception):
    def __init__(self, codigo):
        super().__init__(codigo)
        self.response = {"Error": {"Code": codigo}}


class SecretsFalso:
    def __init__(self, segredos):
        self.segredos = segredos
        self.pedidos = []

    def get_secret_value(self, SecretId):
        self.pedidos.append(SecretId)
        if SecretId == "rpa/negado":
            raise ErroAws("AccessDeniedException")
        if SecretId not in self.segredos:
            raise ErroAws("ResourceNotFoundException")
        return {"SecretString": self.segredos[SecretId]}


SEGREDOS = {
    "rpa/rpa-dominio-mda": json.dumps({"usuario": "usuario.windows", "senha": "senha-windows"}),
    "rpa/rpa-dominio-app": json.dumps({"usuario": "Usuario", "senha": "senha-dominio"}),
    "rpa/rpa-dominio-api-dev": json.dumps({"email": "robo@exemplo.test", "senha": "senha-api"}),
    "rpa/lista": json.dumps(["nao", "e", "chave-valor"]),
}


class TestCofreAws(unittest.TestCase):
    def setUp(self):
        self.aws = SecretsFalso(SEGREDOS)
        self.cofre = cofre_aws.CofreAws(cliente=self.aws)

    def test_usuario_e_senha(self):
        self.assertEqual(self.cofre.get_password("rpa-dominio-mda", "usuario.windows"), "senha-windows")
        self.assertEqual(self.cofre.get_password("rpa-dominio-app", "Usuario"), "senha-dominio")
        self.assertIsNone(self.cofre.get_password("rpa-dominio-mda", "outro.usuario"))

    def test_api_email_e_depois_a_senha_do_email(self):
        # o envio_api pede ("cofre", "email") e depois ("cofre", <e-mail>)
        email = self.cofre.get_password("rpa-dominio-api-dev", "email")
        self.assertEqual(email, "robo@exemplo.test")
        self.assertEqual(self.cofre.get_password("rpa-dominio-api-dev", email), "senha-api")

    def test_pedir_a_chave_senha_nao_devolve_a_senha(self):
        self.assertIsNone(self.cofre.get_password("rpa-dominio-mda", "senha"))

    def test_segredo_que_nao_existe(self):
        self.assertIsNone(self.cofre.get_password("nao-existe", "x"))

    def test_outros_erros_da_aws_sobem(self):
        with self.assertRaises(ErroAws):
            self.cofre.get_password("negado", "x")

    def test_le_cada_segredo_uma_vez(self):
        for _ in range(3):
            self.cofre.get_password("rpa-dominio-mda", "usuario.windows")
        self.assertEqual(self.aws.pedidos, ["rpa/rpa-dominio-mda"])

    def test_segredo_que_nao_e_chave_valor(self):
        with self.assertRaises(ValueError):
            self.cofre.get_password("lista", "x")

    def test_so_leitura(self):
        with self.assertRaises(PasswordSetError):
            self.cofre.set_password("rpa-dominio-mda", "usuario.windows", "nova")
        with self.assertRaises(PasswordDeleteError):
            self.cofre.delete_password("rpa-dominio-mda", "usuario.windows")

    def test_so_vale_quando_escolhido_no_ambiente(self):
        with mock.patch.dict(os.environ, {"PYTHON_KEYRING_BACKEND": ""}):
            self.assertFalse(cofre_aws.CofreAws.viable)
        with mock.patch.dict(os.environ, {"PYTHON_KEYRING_BACKEND": cofre_aws.NOME}):
            self.assertTrue(cofre_aws.CofreAws.viable)

    def test_o_keyring_carrega_o_cofre_pela_variavel(self):
        # outro processo, como na EC2: sem chamar a AWS (o cliente só nasce na 1ª senha pedida)
        env = dict(os.environ, PYTHON_KEYRING_BACKEND=cofre_aws.NOME)
        r = subprocess.run([sys.executable, "-c", "import keyring; print(type(keyring.get_keyring()).__name__)"],
                           cwd=PASTA, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "CofreAws", r.stderr)


if __name__ == "__main__":
    unittest.main()
