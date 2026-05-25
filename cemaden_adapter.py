"""Adapter mínimo para integrar a arquitetura do 'cemadenfinal' ao coletor PED.

Objetivo: reaproveitar leitura de estações, lock, estado e persistência do
projeto existente e usar o motor de coleta do `main.py` quando aplicável.

Uso rápido:
  python cemaden_adapter.py --once

Este arquivo delega chamadas ao `main.py` para obter token e para coletar
períodos via PED. Ele fornece um loop/lock simplificado e geração de CSV/GeoJSON.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from datetime import datetime, timedelta

import main as ped_main

LOG = logging.getLogger("cemaden_adapter")


def run_once(args):
    # carrega .env via main
    ped_main.load_env_file(ped_main.ENV_FILE)

    # valida credenciais
    email = ped_main.os.getenv("EMAIL", "").strip()
    password = ped_main.os.getenv("PASSWORD", "").strip()
    if not email or not password:
        print("Preencha EMAIL e PASSWORD no .env antes de rodar este adapter.")
        return 1

    estacoes = ped_main.carregar_estacoes()
    if not estacoes:
        print("Nenhuma estação encontrada no GeoJSON de entrada.")
        return 1

    # exemplo: executar coleta para todas (modo batch)
    print(f"Estacoes carregadas: {len(estacoes)}. Iniciando coleta...\n")
    ped_main.executar_coleta(force_backfill=args.backfill, estacoes_lista=estacoes)
    return 0


def main():
    parser = argparse.ArgumentParser(description="Adapter CEMADEN para projeto PED")
    parser.add_argument("--once", action="store_true", help="Executa uma coleta e sai")
    parser.add_argument("--backfill", action="store_true", help="Força backfill completo")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    if args.once:
        return run_once(args)
    print("Use --once para executar uma coleta única no adapter.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
