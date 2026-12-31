"""The one-time MAPD API fetch (decision 48; docs/design/app.md 5.2).

    uv run python scripts/fetch_mapd.py

Fetches MA000119's rates in force on 1 July 2026 through the Fair Work
Commission's Modern Awards Pay Database API, keeps only the rows the rules
engine uses, and writes them to data/mapd_api/ in the same CSV shape as
data/processed/ (which it never touches). Then it records the fetch in
data/SOURCES.md and compares every value with data/processed/ (the equality
gate, also a test: tests/test_mapd_api.py).

From the API's OpenAPI definition (data/raw/mapd-openapi.json, git-ignored):
- server https://api.fwc.gov.au; the key in the "Ocp-Apim-Subscription-Key"
  header (never the "subscription-key" query parameter, so it's in no URL);
- GET /api/v1/awards/{id_or_code}/penalties with penalty_fixed_id,
  employee_rate_type_code, page and limit (at most 100); the reply is
  {_meta: {has_more_results, ...}, results: [PenaltyModel], _links};
- GET /api/v1/awards/{id_or_code}/wage-allowances/{wage_allowance_fixed_id},
  the current allowance; the reply is {_meta, result: WageAllowanceModel}.

The engine's rows are named here by their MAPD fixed IDs (the same IDs the
committed CSVs carry): 9 penalty IDs over classification levels 1 to 7 (56
rates; MAPD gives no value for the 7 levels a casual Sunday ID doesn't
cover) and the 2 cl. 24.2 additions. A row is taken if it is an adult row
(employee_rate_type_code AD) in force on 1 July 2026 with a value. Anything
else (a rate missing, two in force, a description that isn't the expected
one, an amount that isn't a whole cent) stops the fetch and nothing is
written. Values are copied, never recalculated.

The key comes from .env (FWC_API_KEY), read by extraction/settings.py, the
one module that reads .env. It is never printed, logged, written, or put in a URL; error text is scrubbed of it.
"""

import argparse
import csv
import hashlib
import io
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

from award_agent.extraction.settings import FWC_KEY_NAME, MissingKeyError, load_api_key

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = REPO_ROOT / ".env"
OUT_DIR = REPO_ROOT / "data" / "mapd_api"
PROCESSED = REPO_ROOT / "data" / "processed"
SOURCES_MD = REPO_ROOT / "data" / "SOURCES.md"
HEADER = "Ocp-Apim-Subscription-Key"
BASE = "https://api.fwc.gov.au/api/v1"
AWARD = "MA000119"
EFFECTIVE = date(2026, 7, 1)
COVERAGE_END = date(2027, 6, 30)  # decision 16, as the engine loads them
LIMIT = 100  # the API's maximum page size
MAX_PAGES = 50
ADULT = "AD"
PENALTY_FILE = "ma000119_penalty_rates_2026.csv"
ADDITION_FILE = "ma000119_additions_2026.csv"
SECTION = "## MAPD API fetch (decision 48)"

# classification_level -> (the engine's level, MAPD's classification name)
LEVELS = {
    "Introductory Level": "Introductory",
    "Level 1": "Level 1",
    "Level 2": "Level 2",
    "Level 3": "Level 3",
    "Level 4": "Level 4",
    "Level 5": "Level 5",
    "Level 6": "Level 6",
}
LEVEL_BY_NUMBER = dict(enumerate(LEVELS.items(), start=1))

# penalty_fixed_id -> (clause, employment group, day kind, MAPD description, levels)
ALL_LEVELS = tuple(range(1, 8))
PENALTIES = {
    5083: ("B.1.1", "ft_pt", "weekday", "Ordinary hours", ALL_LEVELS),
    5084: ("B.1.1", "ft_pt", "saturday", "Saturday", ALL_LEVELS),
    5085: ("B.1.1", "ft_pt", "sunday", "Sunday", ALL_LEVELS),
    5086: ("B.1.1", "ft_pt", "public_holiday", "Public holiday", ALL_LEVELS),
    5094: ("B.1.3", "casual", "weekday", "Ordinary hours", ALL_LEVELS),
    5095: ("B.1.3", "casual", "saturday", "Saturday", ALL_LEVELS),
    5096: ("B.1.3", "casual", "sunday", "Sunday - Introductory to Level 2", (1, 2, 3)),
    5097: ("B.1.3", "casual", "sunday", "Sunday - Level 3 to 6", (4, 5, 6, 7)),
    5098: ("B.1.3", "casual", "public_holiday", "Public holiday", ALL_LEVELS),
}
PENALTY_IDS = tuple(PENALTIES)

# wage_allowance_fixed_id -> (clause, kind, days, window start, window end, MAPD description)
ADDITIONS = {
    11948: (
        "24.2",
        "early_morning",
        "mon-fri",
        "00:00",
        "06:00",
        "Penalty—Monday to Friday—midnight to 6.00 am",
    ),
    11947: (
        "24.2",
        "late_night",
        "mon-fri",
        "22:00",
        "24:00",
        "Penalty—Monday to Friday—10.00 pm to midnight",
    ),
}
ADDITION_IDS = tuple(ADDITIONS)

PENALTY_COLUMNS = [
    "award_code",
    "clause",
    "employment_group",
    "level",
    "day_kind",
    "hourly_rate",
    "percent",
    "mapd_classification",
    "mapd_penalty_description",
    "penalty_fixed_id",
    "version_number",
    "operative_from",
    "operative_to",
]
ADDITION_COLUMNS = [
    "award_code",
    "clause",
    "kind",
    "amount",
    "percent",
    "days",
    "window_start",
    "window_end",
    "payment_frequency",
    "mapd_allowance",
    "wage_allowance_fixed_id",
    "version_number",
    "operative_from",
    "operative_to",
]
NUMERIC = {"hourly_rate", "amount", "percent"}

Get = Callable[[str, dict], tuple[int, bytes]]


class FetchError(Exception):
    """Stops the fetch; nothing is written."""


# --- Values -----------------------------------------------------------------------


def money(value) -> str:
    """Decimal('67.7') -> '67.70'. Refuses anything that isn't a whole cent."""
    if value is None:
        raise FetchError("an amount is missing")
    value = Decimal(str(value))
    cents = value.quantize(Decimal("0.01"))
    if cents != value:
        raise FetchError(f"not a whole number of cents: {value}")
    return str(cents)


def number(value) -> str:
    """Decimal('125.0') -> '125'. Drops trailing zeros, never the value."""
    return format(Decimal(str(value)).normalize(), "f")


def _day(text: str | None) -> date | None:
    return date.fromisoformat(text[:10]) if text else None


def _in_force(row: dict, on: date) -> bool:
    start, end = _day(row.get("operative_from")), _day(row.get("operative_to"))
    return start is not None and start <= on and (end is None or end >= on)


# --- The requests -----------------------------------------------------------------


def urllib_get(url: str, headers: dict) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except urllib.error.URLError as e:
        raise FetchError(f"could not reach the API ({e.reason})") from None


@dataclass
class Fetched:
    penalties: list[dict] = field(default_factory=list)
    additions: list[dict] = field(default_factory=list)
    requests: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class Client:
    def __init__(self, get: Get, key: str) -> None:
        self.get = get
        self.key = key
        self.requests: list[dict] = []

    def scrub(self, text: str) -> str:
        return text.replace(self.key, "[key]") if self.key else text

    def json(self, path: str, query: dict | None = None) -> dict:
        url = f"{BASE}{path}" + (f"?{urlencode(query)}" if query else "")
        status, body = self.get(url, {HEADER: self.key, "Accept": "application/json"})
        self.requests.append(
            {"url": url, "status": status, "sha256": hashlib.sha256(body).hexdigest()}
        )
        if status != 200:
            raise FetchError(self.scrub(_status_text(status, body, url)))
        try:
            return json.loads(body, parse_float=Decimal)
        except ValueError:
            raise FetchError(f"the reply to {url} isn't JSON") from None


def _status_text(status: int, body: bytes, url: str) -> str:
    detail = ""
    try:
        data = json.loads(body)
        errors = data.get("errors") if isinstance(data, dict) else None
        if errors:
            detail = str(errors[0].get("detail") or errors[0].get("code") or "")
        elif isinstance(data, dict):
            detail = str(data.get("message") or "")
    except ValueError:
        pass
    detail = " ".join(detail.split())[:200]
    what = {
        401: "the API refused the key (HTTP 401): check FWC_API_KEY and that your subscription is approved",
        403: "the API refused the key (HTTP 403): check FWC_API_KEY and that your subscription is approved",
        429: "the API's rate limit (HTTP 429): wait a minute and run it again",
    }.get(status, f"HTTP {status} from {url}")
    return what + (f": {detail}" if detail else "")


# --- Selecting the engine's rows ---------------------------------------------------


def fetch(get: Get, key: str, *, on: date = EFFECTIVE) -> Fetched:
    client = Client(get, key)
    found = Fetched()
    for fixed, (clause, group, day_kind, description, levels) in PENALTIES.items():
        rows, page = [], 1
        while True:
            data = client.json(
                f"/awards/{AWARD}/penalties",
                {
                    "penalty_fixed_id": fixed,
                    "employee_rate_type_code": ADULT,
                    "page": page,
                    "limit": LIMIT,
                },
            )
            rows += data.get("results") or []
            if not (data.get("_meta") or {}).get("has_more_results"):
                break
            page += 1
            if page > MAX_PAGES:
                raise FetchError(f"penalty {fixed}: more than {MAX_PAGES} pages")
        current = [
            r
            for r in rows
            if r.get("penalty_fixed_id") == fixed
            and r.get("employee_rate_type_code") == ADULT
            and r.get("penalty_calculated_value") is not None
            and _in_force(r, on)
        ]
        by_level: dict[int, list[dict]] = {}
        for r in current:
            by_level.setdefault(r.get("classification_level"), []).append(r)
        for level in levels:
            name, engine_level = LEVEL_BY_NUMBER[level]
            got = by_level.pop(level, [])
            if not got:
                raise FetchError(
                    f"penalty {fixed} ({description}), {name}: no adult rate in "
                    f"force on {on.isoformat()}"
                )
            if len(got) > 1:
                raise FetchError(
                    f"penalty {fixed} ({description}), {name}: more than one rate "
                    f"in force on {on.isoformat()}"
                )
            (r,) = got
            if r.get("penalty_description") != description:
                raise FetchError(
                    f"penalty {fixed}: described as {r.get('penalty_description')!r}, "
                    f"not {description!r}"
                )
            found.penalties.append(
                {
                    "award_code": AWARD,
                    "clause": clause,
                    "employment_group": group,
                    "level": engine_level,
                    "day_kind": day_kind,
                    "hourly_rate": money(r["penalty_calculated_value"]),
                    "percent": number(r["rate"]),
                    "mapd_classification": name,
                    "mapd_penalty_description": r["penalty_description"],
                    "penalty_fixed_id": str(fixed),
                    "version_number": str(r["version_number"]),
                    "operative_from": _day(r["operative_from"]).isoformat(),
                    "operative_to": (
                        _day(r["operative_to"]).isoformat()
                        if r.get("operative_to")
                        else ""
                    ),
                }
            )
        if by_level:
            extra = ", ".join(str(k) for k in sorted(by_level, key=str))
            raise FetchError(
                f"penalty {fixed}: rates at levels it shouldn't cover ({extra})"
            )
        found.notes.append(
            f"penalty {fixed} ({description}): {page} page{'s' if page != 1 else ''}, "
            f"{len(rows)} adult rows, {len(levels)} in force with a value"
        )
    for fixed, (clause, kind, days, start, end, description) in ADDITIONS.items():
        data = client.json(f"/awards/{AWARD}/wage-allowances/{fixed}")
        r = data.get("result") or {}
        if r.get("wage_allowance_fixed_id") != fixed:
            raise FetchError(f"allowance {fixed}: the reply is for another allowance")
        if r.get("allowance") != description:
            raise FetchError(
                f"allowance {fixed}: described as {r.get('allowance')!r}, not {description!r}"
            )
        if r.get("clauses") != clause:
            raise FetchError(
                f"allowance {fixed}: clause {r.get('clauses')!r}, not {clause}"
            )
        if not _in_force(r, on):
            raise FetchError(
                f"allowance {fixed}: the current version isn't in force on {on.isoformat()} "
                f"(operative from {r.get('operative_from')})"
            )
        found.additions.append(
            {
                "award_code": AWARD,
                "clause": clause,
                "kind": kind,
                "amount": money(r["allowance_amount"]),
                "percent": number(r["rate"]),
                "days": days,
                "window_start": start,
                "window_end": end,
                "payment_frequency": r["payment_frequency"],
                "mapd_allowance": r["allowance"],
                "wage_allowance_fixed_id": str(fixed),
                "version_number": str(r["version_number"]),
                "operative_from": _day(r["operative_from"]).isoformat(),
                "operative_to": (
                    _day(r["operative_to"]).isoformat() if r.get("operative_to") else ""
                ),
            }
        )
        found.notes.append(
            f"allowance {fixed} ({kind}): version {r['version_number']}, operative from "
            f"{_day(r['operative_from']).isoformat()}"
        )
    found.penalties.sort(key=lambda x: (x["clause"], x["level"], x["day_kind"]))
    found.additions.sort(key=lambda x: x["kind"])
    found.requests = client.requests
    return found


# --- Writing and recording ---------------------------------------------------------


def _csv_bytes(columns: list[str], rows: list[dict]) -> bytes:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _shown(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.name


def write(found: Fetched, out_dir: Path, today: date) -> dict:
    files = {
        PENALTY_FILE: _csv_bytes(PENALTY_COLUMNS, found.penalties),
        ADDITION_FILE: _csv_bytes(ADDITION_COLUMNS, found.additions),
    }
    record = {
        "award": AWARD,
        "effective": EFFECTIVE.isoformat(),
        "fetched": today.isoformat(),
        "api": BASE,
        "definition": "Fair Work Commission Modern Awards Pay Database API 1.0 (OpenAPI 3.0.1)",
        "licence": "CC BY 4.0 (MAPD API Terms of Use, clause 2, 13 February 2023)",
        "rows": {"penalties": len(found.penalties), "additions": len(found.additions)},
        "files": {
            name: hashlib.sha256(data).hexdigest() for name, data in files.items()
        },
        "requests": found.requests,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (out_dir / name).write_bytes(data)
    (out_dir / "fetch.json").write_text(
        json.dumps(record, indent=2) + "\n", encoding="utf-8"
    )
    return record


def record_sources(sources_md: Path, record: dict) -> None:
    folder = "data/mapd_api"  # where the fetch is committed
    endpoints = {
        PENALTY_FILE: f"{BASE}/awards/{AWARD}/penalties (penalty_fixed_id "
        + ", ".join(str(i) for i in PENALTY_IDS)
        + "; employee_rate_type_code AD)",
        ADDITION_FILE: f"{BASE}/awards/{AWARD}/wage-allowances/{{id}} ("
        + ", ".join(str(i) for i in ADDITION_IDS)
        + ")",
    }
    lines = [
        SECTION,
        "",
        (
            "Fetched once through the Fair Work Commission's Modern Awards Pay Database API "
            f"by `scripts/fetch_mapd.py`, {len(record['requests'])} requests. Information "
            "provided by the MAPD API is licensed under CC BY 4.0 (Terms of Use clause 2, "
            "https://developer.fwc.gov.au/terms-of-use, last updated 13 February 2023). "
            "Changes: only the rows the rules engine uses are kept, under the engine's column "
            "names; no value is changed. Each response's sha256 is in "
            f"`{folder}/fetch.json`. The modern award prevails over this data (Terms of Use "
            "clause 5.2)."
        ),
        "",
        "| File | Endpoint | Fetched | Effective date | sha256 |",
        "|------|----------|---------|----------------|--------|",
    ]
    for name in (PENALTY_FILE, ADDITION_FILE):
        lines.append(
            f"| `{folder}/{name}` | {endpoints[name]} | {record['fetched']} | "
            f"In force on {record['effective']} | {record['files'][name]} |"
        )
    section = "\n".join(lines) + "\n"
    text = sources_md.read_text(encoding="utf-8")
    if SECTION in text:  # --overwrite: replace the earlier record
        head, rest = text.split(SECTION, 1)
        tail = rest.split("\n## ", 1)
        text = head + section + ("\n## " + tail[1] if len(tail) > 1 else "")
    else:
        text = text.rstrip("\n") + "\n\n" + section
    sources_md.write_text(text, encoding="utf-8")


# --- The equality gate ------------------------------------------------------------


def _read(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _same(column: str, a: str, b: str) -> bool:
    if column in NUMERIC and a and b:
        try:
            return Decimal(a) == Decimal(b)
        except ArithmeticError:
            return False
    return a == b


def compare(fetched_dir: Path, processed_dir: Path = PROCESSED) -> list[str]:
    """Every difference, value by value, between the fetched rows and the
    current CSVs; then whether the engine's rate book loads the same."""
    from award_agent.rules.rates import RateDataError, load_rate_book

    diffs: list[str] = []
    specs = (
        (PENALTY_FILE, ("penalty_fixed_id", "mapd_classification")),
        (ADDITION_FILE, ("wage_allowance_fixed_id",)),
    )
    for name, key in specs:
        new_path, old_path = Path(fetched_dir) / name, Path(processed_dir) / name
        if not new_path.is_file():
            diffs.append(f"{name}: not fetched")
            continue
        old = {tuple(r[k] for k in key): r for r in _read(old_path)}
        new = {tuple(r.get(k, "") for k in key): r for r in _read(new_path)}
        for k in sorted(old.keys() - new.keys()):
            diffs.append(f"{name} {'/'.join(k)}: missing from the fetch")
        for k in sorted(new.keys() - old.keys()):
            diffs.append(f"{name} {'/'.join(k)}: not in the current CSV")
        for k in sorted(old.keys() & new.keys()):
            for column, value in old[k].items():
                got = new[k].get(column)
                if got is None or not _same(column, value, got):
                    diffs.append(
                        f"{name} {'/'.join(k)} {column}: {got!r}, now {value!r}"
                    )
    if not diffs:
        try:
            books = [
                load_rate_book(
                    Path(d) / PENALTY_FILE, Path(d) / ADDITION_FILE, COVERAGE_END
                )
                for d in (fetched_dir, processed_dir)
            ]
        except RateDataError as e:
            return [f"the rate book doesn't load: {e}"]
        if books[0] != books[1]:
            diffs.append("the rate book loaded from the fetch differs")
    elif all((Path(fetched_dir) / n).is_file() for n, _ in specs):
        diffs.append("so the rate book loaded from the fetch differs")
    return diffs


# --- The command ------------------------------------------------------------------


def main(
    argv=None,
    *,
    env_file: Path = ENV_FILE,
    get: Get = urllib_get,
    out_dir: Path = OUT_DIR,
    sources_md: Path = SOURCES_MD,
    processed: Path = PROCESSED,
    out: Callable[[str], None] = print,
    today: date | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--overwrite", action="store_true", help="replace an earlier fetch"
    )
    args = parser.parse_args(argv)
    today = today or date.today()
    if (out_dir / PENALTY_FILE).exists() and not args.overwrite:
        out(
            f"Stopped: {_shown(out_dir)}/ already has a fetch (decision 48: one fetch). "
            "Pass --overwrite to replace it."
        )
        return 2
    try:
        key = load_api_key(Path(env_file), name=FWC_KEY_NAME).get_secret_value()
    except MissingKeyError:
        out(
            f"Stopped before any request: {FWC_KEY_NAME} isn't set in "
            f"{_shown(Path(env_file))}."
        )
        return 2
    out(
        f"MAPD API fetch: {AWARD}, the rates in force on {EFFECTIVE:%-d %B %Y}; "
        f"{len(PENALTY_IDS)} penalty IDs and {len(ADDITION_IDS)} allowances. The key is "
        f"read from .env ({FWC_KEY_NAME}) and sent only in the {HEADER} header."
    )
    try:
        found = fetch(get, key)
    except FetchError as e:
        out(f"Stopped: {str(e).replace(key, '[key]')}. Nothing was written.")
        return 1
    for note in found.notes:
        out(f"- {note}")
    out(
        f"Fetched {len(found.penalties)} rates and {len(found.additions)} additions "
        f"in {len(found.requests)} requests."
    )
    record = write(found, out_dir, today)
    for name in (PENALTY_FILE, ADDITION_FILE):
        out(f"Wrote {_shown(out_dir)}/{name} (sha256 {record['files'][name][:12]}…)")
    out(f"Wrote {_shown(out_dir)}/fetch.json (each response's sha256)")
    record_sources(sources_md, record)
    out(f"Recorded the fetch in {_shown(sources_md)}")
    if not (processed / PENALTY_FILE).is_file():  # the public repo (decision 55)
        out(
            "Equality gate: skipped, there are no website-download copies "
            "here to compare with (decision 55)."
        )
        return 0
    diffs = compare(out_dir, processed)
    if diffs:
        out(f"Equality gate: {len(diffs)} differences from {_shown(processed)}/:")
        for d in diffs:
            out(f"- {d}")
        return 1
    out(
        f"Equality gate: every value the engine uses is the same as in "
        f"{_shown(processed)}/ (56 rates, 2 additions, and the rate book loads the same)."
    )
    return 0
