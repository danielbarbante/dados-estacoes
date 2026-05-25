from __future__ import annotations

import argparse
import csv
import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List

API_BASE_URL = "https://apitempo.inmet.gov.br"
STATION_ENDPOINTS = {
    "T": "/estacoes/T",
    "M": "/estacoes/M",
}
DEFAULT_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
    "Connection": "close",
    "Referer": "https://tempo.inmet.gov.br/TabelaEstacoes/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
}


def fetch_json(url: str) -> Any:
    request = urllib.request.Request(url, headers=DEFAULT_HEADERS)
    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = response.read()
            break
        except ConnectionResetError as error:
            last_error = error
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", errors="replace") if hasattr(error, "read") else ""
            raise RuntimeError(f"Falha ao consultar {url}. HTTP {error.code}: {body}") from error
        except urllib.error.URLError as error:
            last_error = error

        if attempt < 3:
            time.sleep(attempt)
    else:
        raise RuntimeError(f"Falha de rede ao consultar {url}: {last_error}") from last_error

    text = payload.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    return json.loads(text)


def normalize_station(station: Dict[str, Any], source_type: str) -> Dict[str, Any]:
    return {
        "tipo_estacao": source_type,
        "codigo": str(station.get("CD_ESTACAO") or "").strip(),
        "nome": str(station.get("DC_NOME") or "").strip(),
        "estado": str(station.get("SG_ESTADO") or "").strip(),
        "entidade": str(station.get("SG_ENTIDADE") or "").strip(),
        "situacao": str(station.get("CD_SITUACAO") or "").strip(),
        "capital": str(station.get("FL_CAPITAL") or "").strip(),
        "latitude": str(station.get("VL_LATITUDE") or "").strip(),
        "longitude": str(station.get("VL_LONGITUDE") or "").strip(),
        "altitude": str(station.get("VL_ALTITUDE") or "").strip(),
        "inicio_operacao": str(station.get("DT_INICIO_OPERACAO") or "").strip(),
        "fim_operacao": str(station.get("DT_FIM_OPERACAO") or "").strip(),
        "wigos": str(station.get("CD_WSI") or "").strip(),
        "oscar": str(station.get("CD_OSCAR") or "").strip(),
        "distrito": str(station.get("CD_DISTRITO") or "").strip(),
        "codigo_bruto": json.dumps(station, ensure_ascii=False, separators=(",", ":")),
    }


def iter_stations(selected_types: Iterable[str]) -> List[Dict[str, Any]]:
    collected: List[Dict[str, Any]] = []
    seen_codes: set[str] = set()

    for station_type in selected_types:
        endpoint = STATION_ENDPOINTS[station_type]
        data = fetch_json(f"{API_BASE_URL}{endpoint}")
        if not isinstance(data, list):
            raise RuntimeError(f"Resposta inesperada em {endpoint}: formato inválido")

        for item in data:
            if not isinstance(item, dict):
                continue
            normalized = normalize_station(item, station_type)
            code = normalized["codigo"]
            if not code:
                continue
            if code in seen_codes:
                continue
            seen_codes.add(code)
            collected.append(normalized)

    collected.sort(key=lambda row: (row["estado"], row["nome"], row["codigo"]))
    return collected


def write_csv(path: Path, rows: List[Dict[str, Any]]) -> None:
    headers = [
        "tipo_estacao",
        "codigo",
        "nome",
        "estado",
        "entidade",
        "situacao",
        "capital",
        "latitude",
        "longitude",
        "altitude",
        "inicio_operacao",
        "fim_operacao",
        "wigos",
        "oscar",
        "distrito",
        "codigo_bruto",
    ]

    with path.open("w", newline="", encoding="utf-8-sig") as file_handle:
        writer = csv.DictWriter(file_handle, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Crawler das estações do INMET usando os endpoints públicos do apitempo.inmet.gov.br"
    )
    parser.add_argument(
        "--tipos",
        nargs="*",
        default=["T", "M"],
        choices=["T", "M"],
        help="Tipos de estação a coletar: T (automáticas) e/ou M (convencionais)",
    )
    parser.add_argument(
        "--estado",
        default="",
        help="Filtra pelo código UF, por exemplo SP, RJ, MG",
    )
    parser.add_argument(
        "--saida",
        default="inmet_estacoes.csv",
        help="Nome do arquivo CSV de saída",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    rows = iter_stations(args.tipos)

    if args.estado:
        estado = args.estado.strip().upper()
        rows = [row for row in rows if row["estado"].upper() == estado]

    output_path = Path(args.saida)
    if output_path.suffix.lower() != ".csv":
        output_path = output_path.with_suffix(".csv")

    write_csv(output_path, rows)

    print(f"Estações coletadas: {len(rows)}")
    print(f"Arquivo gerado: {output_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())