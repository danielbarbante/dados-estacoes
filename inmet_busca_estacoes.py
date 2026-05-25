from __future__ import annotations

import argparse
import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional

CATALOG_FILE = Path(__file__).with_name("inmet_estacoes_brasil.csv")


@dataclass(frozen=True)
class StationRecord:
    tipo_estacao: str
    codigo: str
    nome: str
    estado: str
    entidade: str
    situacao: str
    capital: str
    latitude: str
    longitude: str
    altitude: str
    inicio_operacao: str
    fim_operacao: str
    wigos: str
    oscar: str
    distrito: str
    codigo_bruto: str

    @classmethod
    def from_row(cls, row: dict[str, str]) -> StationRecord:
        return cls(
            tipo_estacao=row.get("tipo_estacao", "").strip(),
            codigo=row.get("codigo", "").strip(),
            nome=row.get("nome", "").strip(),
            estado=row.get("estado", "").strip(),
            entidade=row.get("entidade", "").strip(),
            situacao=row.get("situacao", "").strip(),
            capital=row.get("capital", "").strip(),
            latitude=row.get("latitude", "").strip(),
            longitude=row.get("longitude", "").strip(),
            altitude=row.get("altitude", "").strip(),
            inicio_operacao=row.get("inicio_operacao", "").strip(),
            fim_operacao=row.get("fim_operacao", "").strip(),
            wigos=row.get("wigos", "").strip(),
            oscar=row.get("oscar", "").strip(),
            distrito=row.get("distrito", "").strip(),
            codigo_bruto=row.get("codigo_bruto", "").strip(),
        )


def load_catalog(path: Path) -> List[StationRecord]:
    if not path.exists():
        raise FileNotFoundError(
            f"Catálogo não encontrado: {path}. Gere o arquivo inmet_estacoes_brasil.csv primeiro."
        )

    with path.open("r", encoding="utf-8-sig", newline="") as file_handle:
        reader = csv.DictReader(file_handle)
        rows = [StationRecord.from_row(row) for row in reader]

    rows.sort(key=lambda row: (row.estado, row.nome, row.codigo))
    return rows


def matches_text(value: str, query: str) -> bool:
    return query.lower() in value.lower()


def filter_catalog(
    rows: Iterable[StationRecord],
    cidade: str = "",
    estado: str = "",
    codigo: str = "",
) -> List[StationRecord]:
    filtered: List[StationRecord] = []
    cidade_query = cidade.strip()
    estado_query = estado.strip().upper()
    codigo_query = codigo.strip()

    for row in rows:
        if cidade_query and not matches_text(row.nome, cidade_query):
            continue
        if estado_query and row.estado.upper() != estado_query:
            continue
        if codigo_query and codigo_query not in {row.codigo, row.oscar, row.wigos}:
            continue
        filtered.append(row)

    return filtered


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Busca no catálogo de estações do INMET gerado pelo crawler"
    )
    parser.add_argument("--cidade", default="", help="Filtra por nome da estação/cidade")
    parser.add_argument("--estado", default="", help="Filtra por UF, como SP ou MG")
    parser.add_argument("--codigo", default="", help="Filtra por código da estação, OSCAR ou WIGOS")
    parser.add_argument("--saida", default="", help="Opcionalmente exporta o resultado para outro CSV")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Imprime o resultado em JSON ao invés de tabela CSV simples",
    )
    return parser.parse_args()


def to_dict(row: StationRecord) -> dict[str, str]:
    return {
        "tipo_estacao": row.tipo_estacao,
        "codigo": row.codigo,
        "nome": row.nome,
        "estado": row.estado,
        "entidade": row.entidade,
        "situacao": row.situacao,
        "capital": row.capital,
        "latitude": row.latitude,
        "longitude": row.longitude,
        "altitude": row.altitude,
        "inicio_operacao": row.inicio_operacao,
        "fim_operacao": row.fim_operacao,
        "wigos": row.wigos,
        "oscar": row.oscar,
        "distrito": row.distrito,
        "codigo_bruto": row.codigo_bruto,
    }


def write_csv(path: Path, rows: List[StationRecord]) -> None:
    headers = list(to_dict(rows[0]).keys()) if rows else [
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

    with path.open("w", encoding="utf-8-sig", newline="") as file_handle:
        writer = csv.DictWriter(file_handle, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow(to_dict(row))


def main() -> int:
    args = parse_args()
    catalog = load_catalog(CATALOG_FILE)
    matches = filter_catalog(catalog, cidade=args.cidade, estado=args.estado, codigo=args.codigo)

    if args.saida:
        output_path = Path(args.saida)
        if output_path.suffix.lower() != ".csv":
            output_path = output_path.with_suffix(".csv")
        write_csv(output_path, matches)
        print(f"Arquivo gerado: {output_path.resolve()}")

    print(f"Estacoes encontradas: {len(matches)}")
    if args.json:
        print(json.dumps([to_dict(row) for row in matches], ensure_ascii=False, indent=2))
        return 0

    for row in matches[:50]:
        print(f"{row.codigo} | {row.nome} | {row.estado} | {row.tipo_estacao} | {row.situacao}")

    if len(matches) > 50:
        print(f"... {len(matches) - 50} registros adicionais omitidos da saída")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())