from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    from tqdm import tqdm
except ImportError:  # pragma: no cover - fallback quando tqdm não está instalado
    tqdm = None


class SimpleProgressBar:
    """Barra de progresso mínima usada quando a biblioteca tqdm não está disponível."""

    def __init__(self, total: int, desc: str = ""):
        self.total = total
        self.n = 0
        self.desc = desc
        self._postfix = ""
        self._render()

    def update(self, amount: int = 1) -> None:
        self.n += amount
        self._render()

    def set_postfix(self, **kwargs: Any) -> None:
        self._postfix = " ".join(f"{key}={value}" for key, value in kwargs.items())
        self._render()

    def write(self, message: str) -> None:
        print(f"\n{message}")
        self._render()

    def _render(self) -> None:
        pct = (self.n / self.total * 100) if self.total else 100.0
        print(f"\r{self.desc}: {self.n}/{self.total} ({pct:.1f}%) {self._postfix}", end="", flush=True)

    def close(self) -> None:
        print()


PED_BASE_URL = "https://sws.cemaden.gov.br/PED/rest"
SGAA_BASE_URL = "https://sgaa.cemaden.gov.br/SGAA/rest"
DEFAULT_REDE = "11"
DATE_FORMAT = "%Y%m%d%H%M"
MAX_CHUNK_DAYS = 30
MAX_ACCOUNT_ROTATIONS = 30
ENV_FILE = Path(__file__).with_name(".env")
# Limite documentado pelo CEMADEN: 12 requisições/min para usuário externo
# (180/min para parceiros do centro). 5s entre requisições mantém o uso
# dentro do limite de usuário externo; parceiros podem reduzir via
# REQUEST_DELAY_SECONDS no .env.
DEFAULT_REQUEST_DELAY_SECONDS = 5


@dataclass
class Station:
    code: str
    name: str
    raw: Dict[str, Any]


@dataclass
class ChunkResult:
    rows: List[Dict[str, Any]]
    headers: List[str]


def load_env_file(path: Path) -> None:
    if not path.exists():
        return

    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        # Always overwrite so running the script in an existing terminal
        # picks up updated values from the .env file (previously used setdefault
        # which ignored keys already present in the environment).
        os.environ[key.strip()] = value.strip().strip('"').strip("'")


def get_request_delay_seconds(default: int = DEFAULT_REQUEST_DELAY_SECONDS) -> int:
    raw_value = os.getenv("REQUEST_DELAY_SECONDS", str(default)).strip()
    try:
        delay = int(raw_value)
    except ValueError:
        return default
    return max(0, delay)


def get_account_cooldown_seconds(default: int = 60) -> int:
    raw_value = os.getenv("ACCOUNT_COOLDOWN_SECONDS", str(default)).strip()
    try:
        seconds = int(raw_value)
    except ValueError:
        return default
    return max(0, seconds)


def build_url(base_url: str, path: str, params: Dict[str, str]) -> str:
    query = urllib.parse.urlencode(params)
    return f"{base_url}{path}?{query}" if query else f"{base_url}{path}"


def http_request(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    body: Optional[bytes] = None,
    timeout: int = 60,
) -> Tuple[int, Dict[str, str], bytes]:
    request_delay_seconds = get_request_delay_seconds()
    request = urllib.request.Request(url, data=body, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", response.getcode())
            response_headers = {key.lower(): value for key, value in response.headers.items()}
            response_body = _decode_body(response.read(), response_headers)
            time.sleep(request_delay_seconds)
            return status, response_headers, response_body
    except urllib.error.HTTPError as error:
        response_body = error.read() if hasattr(error, "read") else b""
        response_headers = {key.lower(): value for key, value in (error.headers or {}).items()}
        response_body = _decode_body(response_body, response_headers)
        time.sleep(request_delay_seconds)
        return error.code, response_headers, response_body


def _decode_body(body: bytes, response_headers: Dict[str, str]) -> bytes:
    if response_headers.get("content-encoding", "").lower() == "gzip" and body:
        try:
            return gzip.decompress(body)
        except OSError:
            return body
    return body


def parse_json_payload(data: bytes) -> Any:
    if not data:
        return None
    text = data.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    return json.loads(text)


def token_fingerprint(token: str) -> str:
    if len(token) <= 16:
        return token
    return f"{token[:8]}...{token[-8:]}"


def request_new_token(email: str, password: str) -> Tuple[str, Optional[datetime]]:
    url = build_url(SGAA_BASE_URL, "/controle-token/tokens", {})
    payload = json.dumps({"email": email, "password": password}).encode("utf-8")
    status, _, body = http_request(
        "POST",
        url,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        body=payload,
    )
    if status not in {200, 201}:
        message = body.decode("utf-8", errors="replace")
        raise RuntimeError(f"Falha ao obter token. HTTP {status}: {message}")

    data = parse_json_payload(body)
    if not isinstance(data, dict):
        raise RuntimeError("Resposta de token inválida: formato inesperado.")

    token = data.get("token")
    if not token:
        raise RuntimeError("Resposta de token inválida: campo 'token' não encontrado.")

    # timeToExp pode ser fornecido em segundos ou milissegundos
    time_to_exp = data.get("timeToExp") or data.get("timeToExpire") or data.get("expiresIn")
    expires_at: Optional[datetime] = None
    if time_to_exp is not None:
        try:
            secs = int(str(time_to_exp))
            # se for um valor grande, pode ser ms
            if secs > 10 ** 10:
                secs = int(secs / 1000)
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=secs)
        except Exception:
            expires_at = None

    return token, expires_at


def save_token_to_env(path: Path, token: str, expires_at: Optional[datetime]) -> None:
    lines: List[str] = []
    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines()

    kv = { }
    for line in lines:
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()

    kv["TOKEN"] = token
    if expires_at:
        kv["TOKEN_EXPIRY"] = expires_at.isoformat()
    else:
        kv.pop("TOKEN_EXPIRY", None)

    out_lines: List[str] = []
    # keep original order for EMAIL and PASSWORD if present
    for key in ("EMAIL", "PASSWORD"):
        if key in kv:
            out_lines.append(f"{key}={kv.pop(key)}")

    # add token fields
    out_lines.append(f"TOKEN={kv.pop('TOKEN')}")
    if "TOKEN_EXPIRY" in kv:
        out_lines.append(f"TOKEN_EXPIRY={kv.pop('TOKEN_EXPIRY')}")

    # append any remaining keys
    for key, value in kv.items():
        out_lines.append(f"{key}={value}")

    path.write_text("\n".join(out_lines) + ("\n" if out_lines else ""), encoding="utf-8")


def obtain_token(email: str, password: str) -> str:
    # Try environment first (loaded by load_env_file)
    token = os.getenv("TOKEN")
    expiry = os.getenv("TOKEN_EXPIRY")
    if token and expiry:
        try:
            expires_at = datetime.fromisoformat(expiry)
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at > datetime.now(timezone.utc) + timedelta(seconds=5):
                print(f"Usando token do .env: {token_fingerprint(token)}")
                return token
        except Exception:
            pass

    # request new token and save
    token, expires_at = request_new_token(email, password)
    try:
        save_token_to_env(ENV_FILE, token, expires_at)
    except Exception:
        pass
    os.environ["TOKEN"] = token
    if expires_at:
        os.environ["TOKEN_EXPIRY"] = expires_at.isoformat()
    print(f"Usando token renovado: {token_fingerprint(token)}")
    return token


def fetch_pcd_data_chunk(
    station_code: str,
    start: datetime,
    end: datetime,
    token: str,
    rede: str,
    sensor: str,
) -> ChunkResult:
    params = {
        "codigo": station_code,
        "inicio": start.strftime(DATE_FORMAT),
        "fim": end.strftime(DATE_FORMAT),
        "rede": rede,
    }
    if sensor:
        params["sensor"] = sensor

    url = build_url(PED_BASE_URL, "/pcds/dados_pcd", params)
    status, _, body = http_request(
        "GET",
        url,
        headers={"token": token, "Accept": "text/csv"},
    )
    if status == 202:
        message = body.decode("utf-8", errors="replace").strip()
        if message:
            print(f"  Servidor retornou 202: {message}")
        return ChunkResult(rows=[], headers=[])

    if status != 200:
        message = body.decode("utf-8", errors="replace")
        raise RuntimeError(f"Falha ao buscar dados. HTTP {status}: {message}")

    text = body.decode("utf-8", errors="replace")
    if not text or not text.strip():
        return ChunkResult(rows=[], headers=[])

    # Preprocess: split lines and remove obvious comment/notice lines that some
    # responses include (e.g. "OBS.: PCD com horario UTC!"). Then choose the
    # delimiter by inspecting multiple lines (not only the first) so we don't
    # mis-detect when the first line is a comment.
    lines = [ln for ln in text.splitlines()]
    # remove leading empty lines
    while lines and not lines[0].strip():
        lines.pop(0)

    # remove leading comment/notice lines that start with 'OBS' or similar
    while lines and lines[0].strip().upper().startswith("OBS"):
        lines.pop(0)

    if not lines:
        return ChunkResult(rows=[], headers=[])

    # Choose delimiter by counting occurrences in the first N lines
    sample = lines[:10]
    comma_count = sum(line.count(",") for line in sample)
    semi_count = sum(line.count(";") for line in sample)
    delimiter = "," if comma_count > semi_count else ";"

    # If the header line still doesn't contain the delimiter, try to find the
    # first line that does and treat it as header.
    header_index = 0
    if delimiter not in lines[0]:
        for i, ln in enumerate(lines):
            if delimiter in ln:
                header_index = i
                break

    csv_text = "\n".join(lines[header_index:])
    reader = csv.DictReader(StringIO(csv_text), delimiter=delimiter)
    rows = [dict(row) for row in reader]
    headers = list(reader.fieldnames or [])
    return ChunkResult(rows=rows, headers=headers)


def _is_token_limit_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return "http 401" in message and "token" in message


class AccountRotator:
    """Gerencia várias contas do CEMADEN (.env: EMAIL/PASSWORD, EMAIL2/PASSWORD2, ...),
    alternando entre elas em ciclo sempre que a atual atingir o limite de acessos.
    O limite parece ser temporário (a mesma conta volta a funcionar depois de um
    tempo), então, ao completar uma volta por todas as contas sem sucesso, espera
    `cooldown_seconds` antes de insistir de novo, em vez de desistir."""

    def __init__(self, credentials: List[Tuple[str, str]], cooldown_seconds: Optional[int] = None):
        if not credentials:
            raise ValueError("Nenhuma credencial informada para o AccountRotator.")
        self.credentials = credentials
        self.cooldown_seconds = (
            cooldown_seconds if cooldown_seconds is not None else get_account_cooldown_seconds()
        )
        self.index = 0
        self.token = ""

    def _refresh_current(self) -> str:
        email, password = self.credentials[self.index]
        token, expires_at = request_new_token(email, password)
        try:
            save_token_to_env(ENV_FILE, token, expires_at)
        except Exception:
            pass
        os.environ["TOKEN"] = token
        if expires_at:
            os.environ["TOKEN_EXPIRY"] = expires_at.isoformat()
        self.token = token
        return token

    def start(self) -> str:
        email, password = self.credentials[self.index]
        self.token = obtain_token(email, password)
        return self.token

    def rotate(self) -> str:
        self.index = (self.index + 1) % len(self.credentials)
        if self.index == 0:
            print(
                f"  Todas as contas foram tentadas nesta volta. Aguardando {self.cooldown_seconds}s "
                "antes de tentar de novo (o limite do CEMADEN costuma ser temporário)..."
            )
            time.sleep(self.cooldown_seconds)
        email, _ = self.credentials[self.index]
        print(f"  Usando conta {self.index + 1}/{len(self.credentials)} ({email})...")
        return self._refresh_current()


def call_with_account_rotation(rotator: AccountRotator, request_fn: Callable[[str], Any]) -> Any:
    attempts = 0
    while True:
        try:
            return request_fn(rotator.token)
        except RuntimeError as exc:
            if not _is_token_limit_error(exc):
                raise

        attempts += 1
        if attempts > MAX_ACCOUNT_ROTATIONS:
            raise RuntimeError(
                "Todas as contas configuradas no .env continuam sendo rejeitadas pelo CEMADEN "
                f"após {MAX_ACCOUNT_ROTATIONS} tentativas de troca de conta. "
                "Verifique se o serviço está disponível ou tente novamente mais tarde."
            )
        print("  Token rejeitado pelo serviço (limite de acessos atingido). Trocando de conta...")
        rotator.rotate()


def split_period(start: datetime, end: datetime, chunk_days: int = MAX_CHUNK_DAYS) -> List[Tuple[datetime, datetime]]:
    chunks: List[Tuple[datetime, datetime]] = []
    current_start = start
    delta = timedelta(days=chunk_days)
    minute = timedelta(minutes=1)

    while current_start <= end:
        current_end = min(end, current_start + delta - minute)
        chunks.append((current_start, current_end))
        current_start = current_end + minute

    return chunks


class IncrementalCsvWriter:
    """Grava linhas no CSV assim que chegam, para não perder dados já obtidos
    caso a coleta seja interrompida (ex.: limite de token do CEMADEN)."""

    def __init__(self, path: Path, resume: bool):
        self.path = path
        self.resume = resume
        self._file_handle = None
        self._writer: Optional[csv.DictWriter] = None
        self._headers: List[str] = []

    def _open(self, headers: List[str]) -> None:
        if self.resume and self.path.exists() and self.path.stat().st_size > 0:
            with self.path.open("r", encoding="utf-8-sig", newline="") as existing:
                first_line = existing.readline()
            self._headers = next(csv.reader([first_line])) if first_line else headers
            self._file_handle = self.path.open("a", newline="", encoding="utf-8-sig")
            self._writer = csv.DictWriter(self._file_handle, fieldnames=self._headers, extrasaction="ignore")
        else:
            self._headers = headers
            self._file_handle = self.path.open("w", newline="", encoding="utf-8-sig")
            self._writer = csv.DictWriter(self._file_handle, fieldnames=self._headers, extrasaction="ignore")
            self._writer.writeheader()

    def append(self, rows: List[Dict[str, Any]], headers: List[str]) -> None:
        if not rows:
            return
        if self._writer is None:
            self._open(headers)
        for row in rows:
            self._writer.writerow({header: row.get(header, "") for header in self._headers})
        self._file_handle.flush()

    @property
    def has_data(self) -> bool:
        return self._writer is not None

    def close(self) -> None:
        if self._file_handle:
            self._file_handle.close()
            self._file_handle = None


def collect_data_for_period(
    station_code: str,
    start: datetime,
    end: datetime,
    rotator: AccountRotator,
    rede: str,
    sensor: str,
    retries: int,
    writer: IncrementalCsvWriter,
    max_chunks: int = 0,
    progress: Optional[Dict[str, Any]] = None,
    pbar: Optional[Any] = None,
    on_chunk_done: Optional[Callable[[datetime], None]] = None,
) -> int:
    total_rows = 0
    log = pbar.write if pbar is not None else print

    chunk_count = 0
    for chunk_start, chunk_end in split_period(start, end):
        chunk_count += 1
        if max_chunks and chunk_count > max_chunks:
            log(f"  Limite de blocos por estação atingido ({max_chunks}). Pulando blocos restantes.")
            break
        if progress is not None:
            progress["station"] = station_code
            progress["chunk_start"] = chunk_start
            progress["chunk_end"] = chunk_end
        attempt = 0
        while True:
            attempt += 1
            log(
                f"Consultando {station_code} de {chunk_start.strftime(DATE_FORMAT)} até {chunk_end.strftime(DATE_FORMAT)} "
                f"(tentativa {attempt}/{retries + 1})..."
            )
            result = call_with_account_rotation(
                rotator,
                lambda tok: fetch_pcd_data_chunk(station_code, chunk_start, chunk_end, tok, rede, sensor),
            )

            if result.rows:
                writer.append(result.rows, result.headers)
                total_rows += len(result.rows)
                log(f"  {len(result.rows)} linha(s) recebidas e salvas em {writer.path.name}.")
                break

            if attempt > retries:
                log("  Nenhum dado retornado neste bloco após as tentativas configuradas.")
                break

            log("  Resultado vazio. Tentando novamente...")

        if on_chunk_done is not None:
            on_chunk_done(chunk_end)
        if pbar is not None:
            pbar.update(1)
            pbar.set_postfix(estacao=station_code, linhas=total_rows)

    return total_rows


def sanitize_filename_part(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", value.strip())
    return cleaned.strip("_") or "estacao"


CODE_COLUMN_CANDIDATES = ("codigo_estacao", "codestacao", "codigo", "code")
NAME_COLUMN_CANDIDATES = ("nome_estacao", "nome", "estacao", "cidade")


def _pick_column(fieldnames: Sequence[str], candidates: Sequence[str], override: str = "") -> str:
    if override:
        if override not in fieldnames:
            raise RuntimeError(f"Coluna '{override}' não encontrada no CSV de estações.")
        return override
    lower_map = {name.lower(): name for name in fieldnames}
    for candidate in candidates:
        if candidate in lower_map:
            return lower_map[candidate]
    raise RuntimeError(
        f"Não foi possível identificar a coluna de estação. Colunas disponíveis: {list(fieldnames)}. "
        "Use --code-column/--name-column para indicar manualmente."
    )


def load_stations_from_csv(path: Path, code_column: str = "", name_column: str = "") -> List[Station]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames or []
        code_col = _pick_column(fieldnames, CODE_COLUMN_CANDIDATES, code_column)
        try:
            name_col = _pick_column(fieldnames, NAME_COLUMN_CANDIDATES, name_column)
        except RuntimeError:
            name_col = ""

        stations: List[Station] = []
        seen_codes = set()
        for row in reader:
            code = str(row.get(code_col, "")).strip()
            if not code or code in seen_codes:
                continue
            seen_codes.add(code)
            name = str(row.get(name_col, "") or code).strip() if name_col else code
            stations.append(Station(code=code, name=name, raw=dict(row)))

    if not stations:
        raise RuntimeError(f"Nenhuma estação encontrada em {path}.")
    return stations


def load_credentials() -> List[Tuple[str, str]]:
    """Lê EMAIL/PASSWORD e, se presentes, contas extras EMAIL2/PASSWORD2,
    EMAIL3/PASSWORD3 etc. do .env, para permitir alternar de conta quando uma
    delas atingir o limite de acessos do CEMADEN."""
    credentials: List[Tuple[str, str]] = []

    email = os.getenv("EMAIL", "").strip()
    password = os.getenv("PASSWORD", "").strip()
    if email and password:
        credentials.append((email, password))

    index = 2
    while True:
        email = os.getenv(f"EMAIL{index}", "").strip()
        password = os.getenv(f"PASSWORD{index}", "").strip()
        if not email or not password:
            break
        credentials.append((email, password))
        index += 1

    return credentials


def parse_cli_datetime(value: str, label: str) -> datetime:
    try:
        return datetime.strptime(value, DATE_FORMAT)
    except ValueError as exc:
        raise SystemExit(
            f"{label} inválida ({value}). Use o formato AAAAMMDDHHMM, por exemplo 202501011230."
        ) from exc


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Coleta automática de dados PED do CEMADEN para uma lista de estações, "
            "salvando um CSV por estação."
        )
    )
    parser.add_argument("--stations", required=True, type=Path, help="CSV com a lista de estações a coletar.")
    parser.add_argument("--start", required=True, help="Data/hora inicial no formato AAAAMMDDHHMM.")
    parser.add_argument("--end", required=True, help="Data/hora final no formato AAAAMMDDHHMM.")
    parser.add_argument(
        "--output-dir", default="saida_estacoes", type=Path, help="Diretório onde salvar um CSV por estação."
    )
    parser.add_argument("--rede", default=DEFAULT_REDE, help="Identificador da rede.")
    parser.add_argument("--sensor", default="", help="Identificador do sensor (opcional).")
    parser.add_argument(
        "--retries", type=int, default=0, help="Tentativas extras quando um bloco vier vazio."
    )
    parser.add_argument(
        "--max-chunks",
        type=int,
        default=0,
        dest="max_chunks",
        help="Máximo de blocos de 30 dias por estação (0 = sem limite).",
    )
    parser.add_argument(
        "--code-column", default="", help="Nome da coluna com o código da estação (autodetectado por padrão)."
    )
    parser.add_argument(
        "--name-column", default="", help="Nome da coluna com o nome da estação (autodetectado por padrão)."
    )
    return parser.parse_args()


def load_batch_progress(path: Path) -> Dict[str, str]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_batch_progress(path: Path, data: Dict[str, str]) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    load_env_file(ENV_FILE)

    credentials = load_credentials()
    if not credentials:
        print(
            "As variáveis EMAIL e PASSWORD precisam estar preenchidas em .env "
            "(opcionalmente, adicione EMAIL2/PASSWORD2, EMAIL3/PASSWORD3... para contas alternativas)."
        )
        return 1

    args = parse_args()
    start = parse_cli_datetime(args.start, "Data/hora inicial")
    end = parse_cli_datetime(args.end, "Data/hora final")
    if end < start:
        print("A data final precisa ser maior ou igual à data inicial.")
        return 1

    stations = load_stations_from_csv(args.stations, args.code_column, args.name_column)
    print(f"{len(stations)} estação(ões) carregada(s) de {args.stations}.")

    output_dir: Path = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    progress_path = output_dir / "_progress.json"
    batch_progress = load_batch_progress(progress_path)

    all_chunks = split_period(start, end)
    chunks_per_station = min(len(all_chunks), args.max_chunks) if args.max_chunks else len(all_chunks)
    total_steps = chunks_per_station * len(stations)

    if tqdm is not None:
        pbar = tqdm(total=total_steps, desc="Progresso geral", unit="bloco")
    else:
        pbar = SimpleProgressBar(total_steps, desc="Progresso geral")

    rotator = AccountRotator(credentials)
    rotator.start()

    total_rows = 0
    failed_stations: List[str] = []
    progress: Dict[str, Any] = {}

    for station in stations:
        output_path = output_dir / f"{sanitize_filename_part(station.code)}.csv"
        pbar.write(f"Estação {station.name} ({station.code}) -> {output_path.name}")

        last_done_iso = batch_progress.get(station.code)
        station_start = start
        if last_done_iso:
            try:
                last_done = datetime.fromisoformat(last_done_iso)
                station_start = max(start, last_done + timedelta(minutes=1))
            except ValueError:
                station_start = start

        already_done_chunks = len(split_period(start, min(end, station_start - timedelta(minutes=1)))) if station_start > start else 0
        if already_done_chunks:
            pbar.update(min(already_done_chunks, chunks_per_station))

        if station_start > end:
            pbar.write(f"  Estação {station.code} já estava completa. Pulando.")
            continue

        writer = IncrementalCsvWriter(output_path, resume=output_path.exists())

        def on_chunk_done(chunk_end: datetime, code: str = station.code) -> None:
            batch_progress[code] = chunk_end.isoformat()
            save_batch_progress(progress_path, batch_progress)

        steps_before = pbar.n
        try:
            total_rows += collect_data_for_period(
                station_code=station.code,
                start=station_start,
                end=end,
                rotator=rotator,
                rede=args.rede,
                sensor=args.sensor,
                retries=args.retries,
                writer=writer,
                max_chunks=args.max_chunks,
                progress=progress,
                pbar=pbar,
                on_chunk_done=on_chunk_done,
            )
        except Exception as exc:
            pbar.write(f"  Erro na estação {station.code}: {exc}")
            failed_stations.append(station.code)
        finally:
            writer.close()
            steps_done = pbar.n - steps_before
            remaining = chunks_per_station - already_done_chunks - steps_done
            if remaining > 0:
                pbar.update(remaining)

    pbar.close()

    print(f"\nEstações concluídas: {len(stations) - len(failed_stations)}/{len(stations)}")
    print(f"Total de linhas exportadas nesta execução: {total_rows}")
    print(f"Arquivos salvos em: {output_dir.resolve()}")
    if failed_stations:
        print(f"Estações com erro: {', '.join(failed_stations)}")
        print(
            "Rode o script novamente com os mesmos parâmetros para retomar apenas as estações "
            "e blocos pendentes (o progresso já feito não será refeito)."
        )
        return 1

    progress_path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
