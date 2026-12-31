"""The one-time MAPD API fetch (decision 48; docs/design/app.md 5.2), with a
stand-in for the API built from the response shapes in its OpenAPI
definition (GetPenaltiesByAwardIdResponse and
GetIndividualWageAllowanceByAwardIdResponse). No network calls."""

import csv
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from award_agent import mapd_api
from award_agent.rules import rates

ROOT = Path(__file__).resolve().parents[1]
PROCESSED = (
    ROOT / "data" / "processed"
)  # the website-download copies (private repo only)
CURRENT = rates.RATES_DIR  # the engine's rate files (decision 55)
PENALTIES = rates.PENALTY_RATES
ADDITIONS = rates.ADDITIONS
KEY = "test-subscription-key-0123456789"
LEVEL = {name: i for i, name in enumerate(mapd_api.LEVELS, start=1)}


def _rows(path):
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _num(text):
    return float(text) if "." in text else int(text)


def penalty_results() -> dict[int, list[dict]]:
    """What the API would hold for each penalty ID: the current rows (from
    the committed CSV), an older version of each, a junior row, and the
    rows MAPD marks as not applying (no value)."""
    out: dict[int, list[dict]] = {}
    for row in _rows(PENALTIES):
        fixed = int(row["penalty_fixed_id"])
        level = LEVEL[row["mapd_classification"]]
        current = {
            "penalty_fixed_id": fixed,
            "clause_fixed_id": 900 + (row["clause"] == "B.1.3"),
            "clause_description": "Adult rates",
            "classification_level": level,
            "penalty_description": row["mapd_penalty_description"],
            "rate": _num(row["percent"]),
            "employee_rate_type_code": "AD",
            "penalty_calculated_value": float(row["hourly_rate"]),
            "calculated_includes_all_purpose": False,
            "base_pay_rate_id": "BR1",
            "operative_from": "2026-07-01",
            "operative_to": None,
            "version_number": int(row["version_number"]),
            "published_year": 2026,
            "last_modified_datetime": "2026-06-20T00:00:00",
        }
        older = current | {
            "penalty_calculated_value": round(float(row["hourly_rate"]) * 0.96, 2),
            "operative_from": "2025-07-01",
            "operative_to": "2026-06-30",
            "version_number": int(row["version_number"]) - 1,
            "published_year": 2025,
        }
        junior = current | {
            "employee_rate_type_code": "JN",
            "penalty_calculated_value": 11.11,
        }
        out.setdefault(fixed, []).extend([older, current, junior])
    # MAPD marks these as not applying ("–"): no calculated value.
    for fixed, levels in ((5096, range(4, 8)), (5097, range(1, 4))):
        for level in levels:
            out[fixed].append(
                out[fixed][0]
                | {
                    "classification_level": level,
                    "penalty_calculated_value": None,
                    "operative_from": "2026-07-01",
                    "operative_to": None,
                }
            )
    return out


def allowance_results() -> dict[int, dict]:
    return {
        int(row["wage_allowance_fixed_id"]): {
            "wage_allowance_fixed_id": int(row["wage_allowance_fixed_id"]),
            "clause_fixed_id": 950,
            "clauses": row["clause"],
            "parent_allowance": "Penalties",
            "allowance": row["mapd_allowance"],
            "is_all_purpose": False,
            "rate": _num(row["percent"]),
            "rate_unit": "Percent",
            "base_pay_rate_id": "BR2",
            "allowance_amount": float(row["amount"]),
            "payment_frequency": row["payment_frequency"],
            "operative_from": "2026-07-01T00:00:00",
            "operative_to": None,
            "version_number": int(row["version_number"]),
            "last_modified_datetime": "2026-06-20T00:00:00",
            "published_year": 2026,
        }
        for row in _rows(ADDITIONS)
    }


class StandinAPI:
    """Answers GET requests as the definition documents, paging by limit."""

    def __init__(self, penalties=None, allowances=None, status=None, detail=""):
        self.penalties = penalty_results() if penalties is None else penalties
        self.allowances = allowance_results() if allowances is None else allowances
        self.status = status  # force every reply to this status
        self.detail = detail
        self.requests: list[tuple[str, dict]] = []

    def __call__(self, url: str, headers: dict) -> tuple[int, bytes]:
        self.requests.append((url, dict(headers)))
        if self.status is not None:
            body = {"errors": [{"id": "1", "detail": self.detail, "code": "Denied"}]}
            return self.status, json.dumps(body).encode()
        if headers.get("Ocp-Apim-Subscription-Key") != KEY:
            return 401, b'{"statusCode": 401, "message": "Access denied"}'
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        path = parts.path
        assert parts.scheme == "https" and parts.netloc == "api.fwc.gov.au"
        if path == "/api/v1/awards/MA000119/penalties":
            rows = self.penalties.get(int(query["penalty_fixed_id"]), [])
            codes = query.get("employee_rate_type_code", "").split(",")
            rows = [
                r for r in rows if not codes[0] or r["employee_rate_type_code"] in codes
            ]
            page, limit = int(query.get("page", 1)), int(query.get("limit", 10))
            assert limit <= 100
            chunk = rows[(page - 1) * limit : page * limit]
            pages = max(1, -(-len(rows) // limit))
            meta = {
                "current_page": page,
                "page_count": pages,
                "limit": limit,
                "result_count": len(rows),
                "first_row_on_page": (page - 1) * limit + 1,
                "last_row_on_page": (page - 1) * limit + len(chunk),
                "has_more_results": page < pages,
                "has_previous_results": page > 1,
            }
            body = {"_meta": meta, "results": chunk, "_links": []}
            return 200, json.dumps(body).encode()
        prefix = "/api/v1/awards/MA000119/wage-allowances/"
        if path.startswith(prefix):
            item = self.allowances.get(int(path[len(prefix) :]))
            if item is None:
                return 404, b'{"errors": [{"detail": "Not found"}]}'
            return 200, json.dumps({"_meta": {}, "result": item, "_links": []}).encode()
        return 404, b"{}"


@pytest.fixture
def env(tmp_path):
    path = tmp_path / ".env"
    path.write_text(f"ANTHROPIC_API_KEY=not-this-one\nFWC_API_KEY={KEY}\n")
    return path


@pytest.fixture
def sources(tmp_path):
    path = tmp_path / "SOURCES.md"
    path.write_text("# Data sources\n\nThe existing text.\n")
    return path


def run(tmp_path, env, sources, api, argv=()):
    out: list[str] = []
    code = mapd_api.main(
        list(argv),
        env_file=env,
        get=api,
        out_dir=tmp_path / "mapd_api",
        sources_md=sources,
        out=out.append,
        today=date(2026, 12, 26),
    )
    return code, out


# --- The fetch --------------------------------------------------------------------


def test_the_fetch_writes_the_engines_rows_identical_to_the_current_csvs(
    tmp_path, env, sources
):
    api = StandinAPI()
    code, out = run(tmp_path, env, sources, api)
    assert code == 0, out
    folder = tmp_path / "mapd_api"
    # Byte for byte the same as data/processed/: same rows, same columns.
    assert (folder / PENALTIES.name).read_bytes() == PENALTIES.read_bytes()
    assert (folder / ADDITIONS.name).read_bytes() == ADDITIONS.read_bytes()
    assert mapd_api.compare(folder, CURRENT) == []
    assert "56 rates and 2 additions" in "\n".join(out)


def test_without_the_website_copies_the_gate_is_skipped(tmp_path, env, sources):
    """The public repo has data/mapd_api/ only (decision 55): the fetch still
    writes and records, and says the equality gate wasn't run."""
    out: list[str] = []
    code = mapd_api.main(
        [],
        env_file=env,
        get=StandinAPI(),
        out_dir=tmp_path / "mapd_api",
        sources_md=sources,
        processed=tmp_path / "no-website-copies",
        today=date(2026, 12, 25),
        out=out.append,
    )
    assert code == 0, out
    assert out[-1] == (
        "Equality gate: skipped, there are no website-download copies "
        "here to compare with (decision 55)."
    )


def test_only_the_engines_ids_are_asked_for(tmp_path, env, sources):
    api = StandinAPI()
    run(tmp_path, env, sources, api)
    asked = set()
    for url, _ in api.requests:
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        if parts.path.endswith("/penalties"):
            asked.add(("penalty", int(query["penalty_fixed_id"][0])))
            assert query["employee_rate_type_code"] == ["AD"]
            assert query["limit"] == ["100"]
        else:
            asked.add(("allowance", int(parts.path.rsplit("/", 1)[1])))
    assert asked == {("penalty", i) for i in mapd_api.PENALTY_IDS} | {
        ("allowance", i) for i in mapd_api.ADDITION_IDS
    }


def test_pages_are_followed(tmp_path, env, sources):
    """Each penalty ID has 21 rows here; at limit 100 that's one page, so
    the stand-in is given 120 old versions for one ID to need two."""
    penalties = penalty_results()
    old = penalties[5083][0]
    penalties[5083] = [
        old | {"operative_from": f"{y}-07-01", "operative_to": f"{y + 1}-06-30"}
        for y in range(2000, 2015)
        for _ in range(8)
    ] + penalties[5083]
    api = StandinAPI(penalties=penalties)
    code, out = run(tmp_path, env, sources, api)
    assert code == 0, out
    pages = [u for u, _ in api.requests if "penalty_fixed_id=5083" in u]
    assert len(pages) == 2 and "page=2" in pages[1]


def test_the_key_goes_in_the_header_only_and_is_never_printed(tmp_path, env, sources):
    api = StandinAPI()
    code, out = run(tmp_path, env, sources, api)
    assert code == 0
    for url, headers in api.requests:
        assert KEY not in url and "subscription-key" not in url
        assert headers["Ocp-Apim-Subscription-Key"] == KEY
        assert headers["Accept"] == "application/json"
    written = (
        "".join(p.read_text() for p in (tmp_path / "mapd_api").iterdir())
        + sources.read_text()
    )
    assert KEY not in "\n".join(out) and KEY not in written


def test_sources_md_records_the_fetch(tmp_path, env, sources):
    run(tmp_path, env, sources, StandinAPI())
    text = sources.read_text()
    assert text.startswith("# Data sources\n\nThe existing text.\n")
    assert "## MAPD API fetch (decision 48)" in text
    record = json.loads((tmp_path / "mapd_api" / "fetch.json").read_text())
    assert record["fetched"] == "2026-12-26" and record["effective"] == "2026-07-01"
    assert len(record["requests"]) == 11
    assert all(len(r["sha256"]) == 64 for r in record["requests"])
    for name in (PENALTIES.name, ADDITIONS.name):
        line = next(x for x in text.splitlines() if f"`data/mapd_api/{name}`" in x)
        assert "https://api.fwc.gov.au/api/v1/awards/MA000119/" in line
        assert "2026-12-26" in line and "2026-07-01" in line
        assert record["files"][name] in line  # its sha256
    assert "CC BY 4.0" in text


# --- Refusals: nothing is written --------------------------------------------------


def nothing_written(tmp_path, sources):
    return (
        not (tmp_path / "mapd_api").exists()
        and "MAPD API fetch" not in sources.read_text()
    )


def test_a_missing_key_stops_before_any_request(tmp_path, sources):
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=x\n")
    api = StandinAPI()
    code, out = run(tmp_path, env, sources, api)
    assert code == 2 and api.requests == []
    assert any("FWC_API_KEY" in line for line in out)
    assert nothing_written(tmp_path, sources)


@pytest.mark.parametrize(
    ("status", "words"),
    [(401, "refused the key"), (429, "rate limit"), (500, "HTTP 500")],
)
def test_an_api_error_stops_with_one_line_and_never_shows_the_key(
    tmp_path, env, sources, status, words
):
    api = StandinAPI(status=status, detail=f"bad key {KEY}")
    code, out = run(tmp_path, env, sources, api)
    assert code == 1 and len(api.requests) == 1
    assert any(line.startswith("Stopped:") and words in line for line in out), out
    assert KEY not in "\n".join(out)
    assert nothing_written(tmp_path, sources)


def test_a_missing_rate_stops_and_writes_nothing(tmp_path, env, sources):
    penalties = penalty_results()
    penalties[5086] = [r for r in penalties[5086] if r["classification_level"] != 3]
    code, out = run(tmp_path, env, sources, StandinAPI(penalties=penalties))
    assert code == 1
    assert any("5086" in line and "Level 2" in line for line in out), out
    assert nothing_written(tmp_path, sources)


def test_two_rows_in_force_for_one_rate_stop(tmp_path, env, sources):
    penalties = penalty_results()
    penalties[5084].append(penalties[5084][1] | {"version_number": 99})
    code, out = run(tmp_path, env, sources, StandinAPI(penalties=penalties))
    assert code == 1 and any("more than one" in line for line in out), out
    assert nothing_written(tmp_path, sources)


def test_a_description_that_isnt_the_engines_stops(tmp_path, env, sources):
    allowances = allowance_results()
    allowances[11947]["allowance"] = "Something else"
    code, out = run(tmp_path, env, sources, StandinAPI(allowances=allowances))
    assert code == 1 and any("11947" in line for line in out), out
    assert nothing_written(tmp_path, sources)


def test_an_amount_that_isnt_a_whole_cent_stops(tmp_path, env, sources):
    penalties = penalty_results()
    penalties[5083][1]["penalty_calculated_value"] = 25.745
    code, out = run(tmp_path, env, sources, StandinAPI(penalties=penalties))
    assert code == 1 and any("whole number of cents" in line for line in out), out


def test_a_second_fetch_is_refused_without_overwrite(tmp_path, env, sources):
    assert run(tmp_path, env, sources, StandinAPI())[0] == 0
    api = StandinAPI()
    code, out = run(tmp_path, env, sources, api)
    assert code == 2 and api.requests == []
    assert any("--overwrite" in line for line in out)


# --- The equality gate --------------------------------------------------------------


def test_compare_names_every_engine_value_that_differs(tmp_path):
    folder = tmp_path / "fetched"
    folder.mkdir()
    rows = _rows(PENALTIES)
    rows[0]["hourly_rate"] = "99.99"
    rows[1]["operative_from"] = "2026-07-02"
    with (folder / PENALTIES.name).open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    (folder / ADDITIONS.name).write_bytes(ADDITIONS.read_bytes())
    diffs = mapd_api.compare(folder, CURRENT)
    assert any("hourly_rate" in d and "99.99" in d for d in diffs)
    assert any("operative_from" in d for d in diffs)
    assert any("rate book" in d for d in diffs)


def test_compare_treats_equal_numbers_as_equal(tmp_path):
    folder = tmp_path / "fetched"
    folder.mkdir()
    text = ADDITIONS.read_text().replace(",15,", ",15.0,")
    (folder / ADDITIONS.name).write_text(text)
    (folder / PENALTIES.name).write_bytes(PENALTIES.read_bytes())
    assert mapd_api.compare(folder, CURRENT) == []


@pytest.mark.skipif(
    not (PROCESSED / PENALTIES.name).is_file(),
    reason="the website-download copies are in the private repo only (decision 55)",
)
def test_the_fetched_rates_equal_the_current_csvs():
    """The equality gate: every value the engine uses is the same in the
    API-fetched rows (data/mapd_api/) as in the website-download copies."""
    assert mapd_api.compare(mapd_api.OUT_DIR, PROCESSED) == []


def test_amounts_are_parsed_exactly():
    assert mapd_api.money(Decimal("25.74")) == "25.74"
    assert mapd_api.money(Decimal("67.7")) == "67.70"
    with pytest.raises(mapd_api.FetchError):
        mapd_api.money(Decimal("25.745"))
    assert mapd_api.number(Decimal("125.0")) == "125"


def test_the_fwc_key_is_read_by_the_one_env_reader(env):
    from award_agent.extraction.settings import FWC_KEY_NAME, load_api_key

    key = load_api_key(env, name=FWC_KEY_NAME)
    assert key.get_secret_value() == KEY and KEY not in repr(key)
