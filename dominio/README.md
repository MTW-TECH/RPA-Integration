# Robô do Domínio (MDA → Lev Notas)

Exporta os XMLs de NF-e, NFS-e e CT-e do Domínio Escrita Fiscal no servidor da MDA, pela área
de trabalho remota, e traz para esta máquina. Depois organiza e envia para a API do Lev Notas.
Antes de cada clique, o robô confere o botão por imagem (`referencias/`). Se algo sai do
esperado, ele tira uma foto e para.

Todos os comandos abaixo rodam dentro desta pasta (`cd dominio`).

## Instalar

    sudo apt install freerdp3-x11 xvfb xdotool   # Ubuntu 26.04 (Python 3.14), onde o robô foi testado
    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

As senhas ficam no cofre do sistema (keyring), nos nomes de `cofre` do `config.toml`.
Nunca vão para o código.

## Rodar (por empresa, na ordem NF-e → NFS-e → CT-e)

    .venv/bin/python robo.py rodar --empresas 644:<CNPJ>,99:<CNPJ> \
        --de 2026-11-01 --ate 2026-11-30 --documentos nfe,nfse,cte --enviar

Notas, fotos e logs têm dados do cliente: ficam em `[dados] pasta` do `config.toml`, fora desta
pasta e fora do Git (`fotos/` e `logs/` estão no `.gitignore`).

## Na AWS (EC2)

Na EC2 não há cofre do sistema: as senhas vêm do Secrets Manager (`cofre_aws.py`), nos segredos
`rpa/<cofre>` (formato em `infra/README.md`). O bucket guarda entre as rodadas o histórico (o que já
foi trazido e enviado), as imagens das empresas aprovadas e as fotos de cada rodada (`nuvem.py`).

    export PYTHON_KEYRING_BACKEND=cofre_aws.CofreAws AWS_REGION=us-east-1
    .venv/bin/python nuvem.py baixar
    .venv/bin/python robo.py rodar --empresas ... --execucao-id <id> --sozinho --enviar
    .venv/bin/python nuvem.py guardar --execucao-id <id>     # também quando o robô para

## Testes

    .venv/bin/python -m unittest discover -s tests

Os testes que usam fotos reais da tela são pulados quando `fotos/sessao` não está aqui.
