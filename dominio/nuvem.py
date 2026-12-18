"""Guarda no bucket da AWS o que o robô precisa entre uma rodada e outra, e traz de volta (EC2).

    python nuvem.py baixar                      # antes de rodar
    python nuvem.py guardar --execucao-id ID    # depois de rodar (também quando o robô para)

baixar: traz as imagens das empresas aprovadas que faltam aqui e, se o histórico não estiver
aqui (disco novo), traz o histórico. Nunca troca um arquivo que já existe aqui.
guardar: manda uma cópia do histórico (os .sqlite copiados com o próprio SQLite, sem pegar um
arquivo pela metade), as imagens das empresas novas ou mudadas e o resultado da rodada
(fotos e telas). As notas (pasta compartilhada da rodada) não vão.

No bucket ([nuvem] do config.toml), dentro da pasta do robô:
    referencias-empresas/   imagens aprovadas, candidatas/ e antigas/
    historico/              indice.sqlite, envios.sqlite e logs/*.jsonl do processado
    execucoes/<id>/         fotos e telas da rodada
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path, PurePosixPath

HISTORICO_SQLITE = ("indice.sqlite", "envios.sqlite")
FORA_DA_EXECUCAO = {"compartilhada"}        # notas e lotes: ficam só no disco


def _md5(arq: Path) -> str:
    h = hashlib.md5()
    with open(arq, "rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def _igual(arq: Path, obj: dict) -> bool:
    """Mesmo tamanho e, quando a ETag é o MD5 (envio numa parte só), mesmo conteúdo."""
    if arq.stat().st_size != obj["Size"]:
        return False
    etag = obj["ETag"].strip('"')
    return "-" in etag or etag == _md5(arq)


def _listar(s3, bucket: str, prefixo: str) -> dict[str, dict]:
    """Objetos sob o prefixo, pela chave relativa a ele."""
    itens: dict[str, dict] = {}
    pedido = {"Bucket": bucket, "Prefix": prefixo}
    while True:
        r = s3.list_objects_v2(**pedido)
        for obj in r.get("Contents", []):
            itens[obj["Key"][len(prefixo):]] = obj
        if not r.get("IsTruncated"):
            return itens
        pedido["ContinuationToken"] = r["NextContinuationToken"]


def _destino_seguro(base: Path, relativo: str) -> Path | None:
    """Caminho local de uma chave do bucket; None se ela tentar sair da pasta (.., absoluto)."""
    partes = PurePosixPath(relativo).parts
    if not partes or relativo.endswith("/") or ".." in partes or relativo.startswith("/"):
        return None
    return base.joinpath(*partes)


def _baixar_faltantes(s3, bucket: str, prefixo: str, base: Path) -> int:
    n = 0
    for rel, obj in sorted(_listar(s3, bucket, prefixo).items()):
        destino = _destino_seguro(base, rel)
        if destino is None or destino.exists():
            continue
        destino.parent.mkdir(parents=True, exist_ok=True)
        tmp = destino.with_name(destino.name + ".baixando")
        s3.download_file(bucket, obj["Key"], str(tmp))
        os.replace(tmp, destino)
        n += 1
    return n


def _subir_mudados(s3, bucket: str, prefixo: str, base: Path, arquivos, no_bucket=None) -> int:
    if no_bucket is None:
        no_bucket = _listar(s3, bucket, prefixo)
    n = 0
    for arq in arquivos:
        rel = arq.relative_to(base).as_posix()
        if rel in no_bucket and _igual(arq, no_bucket[rel]):
            continue
        s3.upload_file(str(arq), bucket, prefixo + rel)
        n += 1
    return n


def _copiar_sqlite(origem: Path, destino: Path) -> None:
    fonte = sqlite3.connect(f"file:{origem}?mode=ro", uri=True)
    try:
        copia = sqlite3.connect(destino)
        try:
            fonte.backup(copia)
        finally:
            copia.close()
    finally:
        fonte.close()


def baixar(dados: Path, s3, bucket: str, pasta: str) -> dict:
    r = {"imagens": _baixar_faltantes(s3, bucket, f"{pasta}/referencias-empresas/",
                                      dados / "referencias-empresas"),
         "historico": 0}
    processado = dados / "processado"
    if not (processado / "indice.sqlite").exists():          # disco novo: traz o histórico
        r["historico"] = _baixar_faltantes(s3, bucket, f"{pasta}/historico/", processado)
    return r


def guardar(dados: Path, s3, bucket: str, pasta: str, execucao_id: str | None = None) -> dict:
    if execucao_id is not None and not re.fullmatch(r"[\w.-]+", execucao_id):
        raise ValueError(f"execucao-id inválido: {execucao_id!r}")
    r = {"historico": 0, "imagens": 0, "execucao": 0}

    processado = dados / "processado"
    prefixo = f"{pasta}/historico/"
    no_bucket = _listar(s3, bucket, prefixo)
    with tempfile.TemporaryDirectory() as tmp:
        copias = []
        for nome in HISTORICO_SQLITE:
            if (processado / nome).exists():
                _copiar_sqlite(processado / nome, Path(tmp) / nome)
                copias.append(Path(tmp) / nome)
        r["historico"] += _subir_mudados(s3, bucket, prefixo, Path(tmp), copias, no_bucket)
    logs = sorted((processado / "logs").glob("*.jsonl")) if (processado / "logs").is_dir() else []
    r["historico"] += _subir_mudados(s3, bucket, prefixo, processado, logs, no_bucket)

    refs = dados / "referencias-empresas"
    if refs.is_dir():
        imagens = sorted(a for a in refs.rglob("*") if a.is_file())
        r["imagens"] = _subir_mudados(s3, bucket, f"{pasta}/referencias-empresas/", refs, imagens)

    if execucao_id:
        pasta_exec = dados / "execucoes" / execucao_id
        if pasta_exec.is_dir():
            arquivos = sorted(a for a in pasta_exec.rglob("*") if a.is_file()
                              and a.relative_to(pasta_exec).parts[0] not in FORA_DA_EXECUCAO)
            r["execucao"] = _subir_mudados(s3, bucket, f"{pasta}/execucoes/{execucao_id}/",
                                           pasta_exec, arquivos)
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="comando", required=True)
    sub.add_parser("baixar", help="antes de rodar: imagens das empresas e, se faltar, o histórico")
    g = sub.add_parser("guardar", help="depois de rodar: histórico, imagens e o resultado da rodada")
    g.add_argument("--execucao-id", help="manda também as fotos e telas desta rodada")
    args = ap.parse_args(argv)

    import robo                                    # mesma leitura do config.toml do robô
    cfg = robo.carregar_config()
    nuvem = cfg.get("nuvem")
    if not nuvem or not nuvem.get("bucket") or not nuvem.get("pasta"):
        raise SystemExit("falta a seção [nuvem] (bucket e pasta) no config.toml")
    import boto3
    regiao = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
    s3 = boto3.client("s3", region_name=regiao)
    if args.comando == "baixar":
        r = baixar(cfg["dados"]["pasta"], s3, nuvem["bucket"], nuvem["pasta"])
    else:
        r = guardar(cfg["dados"]["pasta"], s3, nuvem["bucket"], nuvem["pasta"], args.execucao_id)
    print(json.dumps({args.comando: r}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
