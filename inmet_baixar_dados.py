from __future__ import annotations

import argparse
import csv
import calendar
from datetime import datetime, timedelta
from pathlib import Path
from typing import Sequence

from playwright.sync_api import sync_playwright

from inmet_busca_estacoes import CATALOG_FILE, StationRecord, filter_catalog, load_catalog

SITE_URL = "https://tempo.inmet.gov.br/"
PRODUCT_ROUTE = "https://tempo.inmet.gov.br/TabelaEstacoes"
STATE_NAMES = {
    "AC": "Acre",
    "AL": "Alagoas",
    "AP": "Amapá",
    "AM": "Amazonas",
    "BA": "Bahia",
    "CE": "Ceará",
    "DF": "Distrito Federal",
    "ES": "Espírito Santo",
    "GO": "Goiás",
    "MA": "Maranhão",
    "MT": "Mato Grosso",
    "MS": "Mato Grosso do Sul",
    "MG": "Minas Gerais",
    "PA": "Pará",
    "PB": "Paraíba",
    "PR": "Paraná",
    "PE": "Pernambuco",
    "PI": "Piauí",
    "RJ": "Rio de Janeiro",
    "RN": "Rio Grande do Norte",
    "RS": "Rio Grande do Sul",
    "RO": "Rondônia",
    "RR": "Roraima",
    "SC": "Santa Catarina",
    "SP": "São Paulo",
    "SE": "Sergipe",
    "TO": "Tocantins",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Baixa dados meteorologicos do INMET para uma estacao e um periodo informado"
    )
    parser.add_argument("--cidade", default="", help="Filtra por nome da cidade/estacao")
    parser.add_argument("--estado", default="", help="Filtra por UF, como SP ou MG")
    parser.add_argument("--codigo", default="", help="Filtra pelo codigo da estacao")
    parser.add_argument("--inicio", required=True, help="Data inicial no formato YYYY-MM-DD")
    parser.add_argument("--fim", required=True, help="Data final no formato YYYY-MM-DD")
    parser.add_argument(
        "--saida",
        default="",
        help="Arquivo CSV de saida. Se omitido, um nome padrao e gerado automaticamente",
    )
    parser.add_argument(
        "--mostrar",
        action="store_true",
        help="Abre o navegador em modo visivel para depuracao",
    )
    return parser.parse_args()


def validate_date(value: str, label: str) -> str:
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"{label} invalida: {value}. Use o formato YYYY-MM-DD") from exc


def parse_date(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d")


def format_date(value: datetime) -> str:
    return value.strftime("%Y-%m-%d")


def add_months(value: datetime, months: int) -> datetime:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def split_period(start_date: str, end_date: str, max_months: int = 6) -> list[tuple[str, str]]:
    start = parse_date(start_date)
    end = parse_date(end_date)
    chunks: list[tuple[str, str]] = []
    current = start

    while current <= end:
        chunk_end = add_months(current, max_months) - timedelta(days=1)
        if chunk_end > end:
            chunk_end = end
        chunks.append((format_date(current), format_date(chunk_end)))
        current = chunk_end + timedelta(days=1)

    return chunks


def resolve_station(rows: Sequence[StationRecord], args: argparse.Namespace) -> StationRecord:
    matches = filter_catalog(rows, cidade=args.cidade, estado=args.estado, codigo=args.codigo)

    if not matches:
        raise ValueError("Nenhuma estacao encontrada com os filtros informados.")

    if len(matches) > 1:
        preview = "\n".join(
            f"{row.codigo} | {row.nome} | {row.estado} | {row.tipo_estacao}" for row in matches[:20]
        )
        message = [
            "Os filtros informados retornaram mais de uma estacao.",
            "Refine a busca usando --codigo ou um filtro mais especifico.",
            preview,
        ]
        raise ValueError("\n".join(message))

    return matches[0]


def select_dropdown_option(page, textbox_index: int, option_text: str, query: str | None = None) -> None:
    textbox = page.get_by_role("textbox").nth(textbox_index)
    textbox.click()
    if query is not None:
        textbox.fill(query)

    option = page.locator('[role="option"]').filter(has_text=option_text).first
    option.wait_for(state="visible", timeout=15000)
    option.click()


def select_product(page) -> None:
    product_text = "Tabela de Dados das Estações"
    textbox = page.get_by_role("textbox").nth(0)
    textbox.click()
    option = page.locator('[role="option"]').filter(has_text=product_text).first
    option.wait_for(state="visible", timeout=15000)
    option.click()


def fetch_station_rows(
    page,
    station: StationRecord,
    start_date: str,
    end_date: str,
    state_name: str | None,
) -> list[dict[str, str]]:
    page.goto(SITE_URL, wait_until="domcontentloaded")
    page.wait_for_load_state("networkidle")
    select_product(page)

    page.get_by_role("textbox").nth(1).wait_for(state="visible", timeout=15000)

    if state_name:
        select_dropdown_option(page, 1, state_name)

    station_text_candidates = [
        f"{station.nome} ({station.codigo})",
        station.codigo,
        station.nome,
    ]
    station_box = page.get_by_role("textbox").nth(2)
    station_box.click()

    selected = False
    last_error: Exception | None = None
    for candidate in station_text_candidates:
        try:
            station_box.fill(candidate)
            option = page.locator('[role="option"]').filter(has_text=station.codigo).first
            option.wait_for(state="visible", timeout=10000)
            option.click()
            selected = True
            break
        except Exception as error:  # noqa: BLE001
            last_error = error

    if not selected:
        raise RuntimeError(f"Nao foi possivel selecionar a estacao no front do INMET: {station.codigo}") from last_error

    date_inputs = page.locator('input[type="date"]')
    date_inputs.nth(0).fill(start_date)
    date_inputs.nth(1).fill(end_date)

    with page.expect_response(
        lambda response: response.url.endswith("/estacao/front/") and response.request.method == "POST",
        timeout=120000,
    ) as response_info:
        page.get_by_role("button", name="Gerar Tabela").click()

    response = response_info.value
    try:
        data = response.json()
    except Exception:  # noqa: BLE001
        data = response.text()

    if isinstance(data, list):
        return data
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(str(data["error"]))
    if isinstance(data, str):
        raise RuntimeError(data)

    raise RuntimeError(f"Falha ao consultar o INMET. Resposta inesperada: {data!r}")


def collect_period_rows(
    page,
    station: StationRecord,
    start_date: str,
    end_date: str,
) -> list[dict[str, str]]:
    state_name = STATE_NAMES.get(station.estado.upper())
    rows: list[dict[str, str]] = []

    for chunk_start, chunk_end in split_period(start_date, end_date):
        print(f"Consultando {chunk_start} ate {chunk_end}")
        chunk_rows = fetch_station_rows(page, station, chunk_start, chunk_end, state_name)
        rows.extend(chunk_rows)

    return rows


def csv_headers(rows: Sequence[dict[str, str]]) -> list[str]:
    if not rows:
        return []

    preferred = [
        "DT_MEDICAO",
        "HR_MEDICAO",
        "DC_NOME",
        "SG_ESTADO",
        "CHUVA",
        "TEM_INS",
        "TEM_MAX",
        "TEM_MIN",
        "UMD_INS",
        "UMD_MAX",
        "UMD_MIN",
        "PTO_INS",
        "PTO_MAX",
        "PTO_MIN",
        "PRE_INS",
        "PRE_MAX",
        "PRE_MIN",
        "VEN_VEL",
        "VEN_DIR",
        "VEN_RAJ",
        "RAD_GLO",
        "INSO_HORA",
        "TEMP_HORA",
        "UMID_HORA",
        "PRESS_EST",
        "NEBU_HORA",
        "TEMP_MAX",
        "TEMP_MIN",
        "TCHUVA",
        "TP_MAX",
    ]

    observed = list(rows[0].keys())
    headers = [column for column in preferred if column in observed]
    headers.extend(column for column in observed if column not in headers)
    return headers


def write_csv(path: Path, rows: Sequence[dict[str, str]]) -> None:
    headers = csv_headers(rows)

    with path.open("w", encoding="utf-8-sig", newline="") as file_handle:
        writer = csv.DictWriter(file_handle, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def default_output_path(station: StationRecord, start_date: str, end_date: str) -> Path:
    safe_name = station.codigo.replace("/", "_")
    return Path(f"inmet_{safe_name}_{start_date.replace('-', '')}_{end_date.replace('-', '')}.csv")


def main() -> int:
    args = parse_args()
    start_date = validate_date(args.inicio, "Data inicial")
    end_date = validate_date(args.fim, "Data final")

    if start_date > end_date:
        raise ValueError("A data inicial nao pode ser maior que a data final.")

    catalog = load_catalog(CATALOG_FILE)
    station = resolve_station(catalog, args)

    print(f"Estacao selecionada: {station.codigo} | {station.nome} | {station.estado}")
    print(f"Periodo: {start_date} ate {end_date}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not args.mostrar)
        page = browser.new_page()
        try:
            rows = collect_period_rows(page, station, start_date, end_date)
        finally:
            browser.close()

    if not rows:
        print("Nenhum dado retornado para a estacao e o periodo informados.")
        return 0

    output_path = Path(args.saida) if args.saida else default_output_path(station, start_date, end_date)
    if output_path.suffix.lower() != ".csv":
        output_path = output_path.with_suffix(".csv")

    write_csv(output_path, rows)

    print(f"Arquivo gerado: {output_path.resolve()}")
    print(f"Registros exportados: {len(rows)}")
    print(f"Colunas: {', '.join(csv_headers(rows))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())