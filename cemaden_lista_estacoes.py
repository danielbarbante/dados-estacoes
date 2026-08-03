"""Constrói um CSV com o catálogo de estações (PCDs) do CEMADEN de uma UF.

A API do PED só lista estações por município (parâmetro codibge), então este
script busca a lista de municípios de uma UF na API pública do IBGE e consulta
o CEMADEN uma vez por município, agregando tudo num único CSV.

Uso: python cemaden_lista_estacoes.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Set

import main as ped_main

IBGE_MUNICIPIOS_URL = "https://servicodados.ibge.gov.br/api/v1/localidades/estados/{uf}/municipios"


def fetch_municipios(uf: str) -> List[Dict[str, Any]]:
    url = IBGE_MUNICIPIOS_URL.format(uf=uf.upper())
    status, _, body = ped_main.http_request("GET", url, headers={"Accept": "application/json"})
    if status != 200:
        raise RuntimeError(f"Falha ao buscar municípios do IBGE para UF {uf}. HTTP {status}")
    data = ped_main.parse_json_payload(body)
    if not isinstance(data, list):
        raise RuntimeError("Resposta inesperada da API de localidades do IBGE.")
    return data


def load_progress(progress_path: Path) -> Set[str]:
    if not progress_path.exists():
        return set()
    return set(json.loads(progress_path.read_text(encoding="utf-8")))


def save_progress(progress_path: Path, done: Set[str]) -> None:
    progress_path.write_text(json.dumps(sorted(done)), encoding="utf-8")


def main() -> int:
    ped_main.load_env_file(ped_main.ENV_FILE)

    credentials = ped_main.load_credentials()
    if not credentials:
        print(
            "As variáveis EMAIL e PASSWORD precisam estar preenchidas em .env "
            "(opcionalmente, adicione EMAIL2/PASSWORD2... para contas alternativas)."
        )
        return 1

    print("Catálogo de estações do CEMADEN por UF")
    print("-" * 40)
    uf = ped_main.prompt_text("Sigla do estado (UF)", default="SP").strip().upper()
    output_name = ped_main.prompt_text("Nome do arquivo CSV de saída", default=f"cemaden_estacoes_{uf}.csv")
    output_path = ped_main.ensure_csv_extension(Path(output_name))
    progress_path = output_path.with_suffix(output_path.suffix + ".progress.json")

    print(f"Buscando municípios de {uf} na API do IBGE...")
    municipios = fetch_municipios(uf)
    print(f"{len(municipios)} município(s) encontrados.")

    done = load_progress(progress_path)
    resume = bool(done) and output_path.exists()
    if done:
        print(f"Retomando: {len(done)} município(s) já processados anteriormente serão pulados.")

    writer = ped_main.IncrementalCsvWriter(output_path, resume=resume)
    headers = ["uf", "codibge_municipio", "municipio", "codigo_estacao", "nome_estacao", "id_tipoestacao"]

    rotator = ped_main.AccountRotator(credentials)
    rotator.start()

    total_stations = 0
    try:
        for municipio in municipios:
            codibge = str(municipio.get("id"))
            nome_municipio = municipio.get("nome", "")
            if codibge in done:
                continue

            print(f"[{codibge}] {nome_municipio}...")
            stations = ped_main.call_with_account_rotation(
                rotator, lambda tok: ped_main.fetch_stations_by_city(codibge, tok)
            )

            rows = [
                {
                    "uf": uf,
                    "codibge_municipio": codibge,
                    "municipio": nome_municipio,
                    "codigo_estacao": station.code,
                    "nome_estacao": station.name,
                    "id_tipoestacao": station.raw.get("id_tipoestacao", ""),
                }
                for station in stations
            ]
            writer.append(rows, headers)
            total_stations += len(rows)
            print(f"  {len(rows)} estação(ões). Total acumulado: {total_stations}.")

            done.add(codibge)
            save_progress(progress_path, done)

        writer.close()
        print(f"\nArquivo gerado: {output_path.resolve()}")
        print(f"Total de estações catalogadas: {total_stations}")
        progress_path.unlink(missing_ok=True)
        return 0
    except Exception as exc:
        writer.close()
        print(f"\nErro: {exc}")
        print(f"Progresso salvo em: {progress_path.resolve()}")
        print(
            "Rode o script novamente com o mesmo nome de arquivo de saída para continuar de onde parou "
            "(municípios já processados serão pulados automaticamente)."
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
