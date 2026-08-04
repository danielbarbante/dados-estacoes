from __future__ import annotations

import csv
import gzip
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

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


def prompt_text(message: str, default: Optional[str] = None, required: bool = True) -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        value = input(f"{message}{suffix}: ").strip()
        if value:
            return value
        if default is not None:
            return default
        if not required:
            return ""
        print("Informe um valor válido.")


def prompt_int(message: str, default: Optional[int] = None, minimum: int = 0) -> int:
    suffix = f" [{default}]" if default is not None else ""
    while True:
        raw_value = input(f"{message}{suffix}: ").strip()
        if not raw_value and default is not None:
            return default
        try:
            value = int(raw_value)
        except ValueError:
            print("Informe um número inteiro válido.")
            continue
        if value < minimum:
            print(f"Informe um número maior ou igual a {minimum}.")
            continue
        return value


def prompt_datetime(message: str) -> datetime:
    while True:
        raw_value = input(f"{message} (formato AAAAMMDDHHMM): ").strip()
        try:
            return datetime.strptime(raw_value, DATE_FORMAT)
        except ValueError:
            print("Data inválida. Use o formato AAAAMMDDHHMM, por exemplo 202501011230.")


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


def normalize_station_item(item: Dict[str, Any]) -> Station:
    code = str(item.get("codestacao") or item.get("codigo") or item.get("code") or "").strip()
    name = str(item.get("nome") or item.get("estacao") or item.get("cidade") or code).strip()
    return Station(code=code, name=name, raw=item)


def fetch_stations_by_city(codibge: str, token: str, formato: str = "JSON") -> List[Station]:
    url = build_url(
        PED_BASE_URL,
        "/pcds-cadastro/estacoes",
        {"codibge": codibge, "formato": formato},
    )
    status, _, body = http_request(
        "GET",
        url,
        headers={"token": token, "Accept": "application/json"},
    )
    if status == 202:
        return []

    if status != 200:
        message = body.decode("utf-8", errors="replace")
        raise RuntimeError(f"Falha ao buscar estações. HTTP {status}: {message}")

    data = parse_json_payload(body)
    if not isinstance(data, list):
        raise RuntimeError("Resposta inesperada ao buscar estações.")
    return [normalize_station_item(item) for item in data if isinstance(item, dict)]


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
) -> int:
    total_rows = 0

    chunk_count = 0
    for chunk_start, chunk_end in split_period(start, end):
        chunk_count += 1
        if max_chunks and chunk_count > max_chunks:
            print(f"  Limite de blocos por estação atingido ({max_chunks}). Pulando blocos restantes.")
            break
        if progress is not None:
            progress["station"] = station_code
            progress["chunk_start"] = chunk_start
            progress["chunk_end"] = chunk_end
        attempt = 0
        while True:
            attempt += 1
            print(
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
                print(f"  {len(result.rows)} linha(s) recebidas e salvas em {writer.path.name}.")
                break

            if attempt > retries:
                print("  Nenhum dado retornado neste bloco após as tentativas configuradas.")
                break

            print("  Resultado vazio. Tentando novamente...")

    return total_rows


def pick_station(stations: Sequence[Station]) -> Station:
    if not stations:
        raise RuntimeError("Nenhuma estação encontrada para a cidade informada.")
    if len(stations) == 1:
        return stations[0]

    print("\nEstações encontradas:")
    for index, station in enumerate(stations, start=1):
        print(f"{index}. {station.name} - {station.code}")

    while True:
        choice = prompt_int("Escolha o número da estação", minimum=1)
        if 1 <= choice <= len(stations):
            return stations[choice - 1]
        print("Escolha fora do intervalo.")


def ensure_csv_extension(path: Path) -> Path:
    if path.suffix.lower() == ".csv":
        return path
    if path.suffix:
        return Path(f"{path}.csv")
    return path.with_suffix(".csv")


def get_selected_stations(stations: Sequence[Station]) -> List[Station]:
    if not stations:
        raise RuntimeError("Nenhuma estação encontrada para a cidade informada.")

    if len(stations) == 1:
        print("A cidade possui apenas uma estação cadastrada.")
        return [stations[0]]

    print("\nComo deseja buscar as estações?")
    print("1. Uma estação específica")
    print("2. Todas as estações")

    while True:
        choice = prompt_text("Escolha 1 ou 2", default="1")
        if choice == "1":
            return [pick_station(stations)]
        if choice == "2":
            return list(stations)
        print("Opção inválida. Digite 1 ou 2.")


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


def main() -> int:
    load_env_file(ENV_FILE)

    credentials = load_credentials()
    if not credentials:
        print(
            "As variáveis EMAIL e PASSWORD precisam estar preenchidas em .env "
            "(opcionalmente, adicione EMAIL2/PASSWORD2, EMAIL3/PASSWORD3... para contas alternativas)."
        )
        return 1

    print("Buscador de dados PED do CEMADEN")
    print("-" * 40)
    codibge = prompt_text("Código IBGE da cidade")
    rede = prompt_text("Identificador da rede", default=DEFAULT_REDE)
    sensor = prompt_text("Identificador do sensor (opcional)", required=False)
    retries = prompt_int("Quantidade de novas tentativas quando um bloco vier vazio", default=0, minimum=0)
    max_chunks = prompt_int("Máximo de blocos (30 dias) por estação (0 = sem limite)", default=0, minimum=0)
    start = prompt_datetime("Data/hora inicial")
    end = prompt_datetime("Data/hora final")

    if end < start:
        print("A data final precisa ser maior ou igual à data inicial.")
        return 1

    output_name_default = f"ped_{codibge}_{start.strftime(DATE_FORMAT)}_{end.strftime(DATE_FORMAT)}.csv"
    output_name = prompt_text("Nome do arquivo CSV de saída", default=output_name_default)
    output_path = ensure_csv_extension(Path(output_name))

    resume = False
    if output_path.exists():
        choice = prompt_text(
            f"O arquivo {output_path} já existe. Deseja continuar acrescentando dados a ele? (s/n)",
            default="s",
        )
        resume = choice.strip().lower().startswith("s")

    writer = IncrementalCsvWriter(output_path, resume=resume)
    progress: Dict[str, Any] = {}
    rotator = AccountRotator(credentials)

    try:
        rotator.start()

        stations = call_with_account_rotation(
            rotator, lambda tok: fetch_stations_by_city(codibge, tok, formato="JSON")
        )
        selected_stations = get_selected_stations(stations)

        total_rows = 0
        for station in selected_stations:
            print(f"\nEstação selecionada: {station.name} ({station.code})")
            total_rows += collect_data_for_period(
                station_code=station.code,
                start=start,
                end=end,
                rotator=rotator,
                rede=rede,
                sensor=sensor,
                retries=retries,
                writer=writer,
                max_chunks=max_chunks,
                progress=progress,
            )

        writer.close()
        print(f"\nArquivo gerado/atualizado: {output_path.resolve()}")
        print(f"Total de linhas exportadas nesta execução: {total_rows}")
        return 0
    except Exception as exc:
        writer.close()
        print(f"\nErro: {exc}")
        if writer.has_data:
            print(f"Os dados já obtidos foram salvos em: {output_path.resolve()}")
        chunk_start = progress.get("chunk_start")
        if chunk_start:
            print(
                "Para continuar a coleta depois, rode o script novamente usando "
                f"data/hora inicial = {chunk_start.strftime(DATE_FORMAT)}, a mesma data final e o mesmo "
                f"nome de arquivo ({output_path.name}), respondendo 's' quando perguntado se deseja "
                "continuar acrescentando dados a ele."
            )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
