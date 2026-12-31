"""One rates folder (decision 55): every rate the code reads comes from
data/mapd_api/, the files fetched through the MAPD API (decision 48). The
website-download copies in data/processed/ stay in this private repo only,
read by the website pipeline (scripts/extract_rates.py) and the equality gate."""

import json
import re
from pathlib import Path

from award_agent.rules import rates
from award_agent.synthetic import generate

ROOT = Path(__file__).resolve().parents[1]
WEBSITE_ONLY = {  # the website pipeline and the gate comparing the two copies
    "scripts/extract_rates.py",
    "src/award_agent/mapd_api.py",
    "tests/test_mapd_api.py",
    "tests/test_rates_source.py",
    "src/award_agent/inventory.py",
    "src/award_agent/publish.py",  # names the website copies to leave them out
    "tests/test_publish.py",  # names the old folder as a group (design 5.1)
}
OLD = re.compile(r"processed.*ma000119|PROCESSED\s*/\s*\"ma000119")


def test_the_rates_folder_is_the_mapd_api_extract():
    assert rates.RATES_DIR == ROOT / "data" / "mapd_api"
    assert rates.PENALTY_RATES == rates.RATES_DIR / "ma000119_penalty_rates_2026.csv"
    assert rates.ADDITIONS == rates.RATES_DIR / "ma000119_additions_2026.csv"
    assert rates.default_rate_book().coverage_end == rates.MAPD_2026_COVERAGE_END
    from award_agent import inventory

    assert (inventory.PENALTIES, inventory.ADDITIONS) == (
        rates.PENALTY_RATES,
        rates.ADDITIONS,
    )


def test_no_code_reads_the_website_copies():
    bad = []
    for folder in ("src", "scripts", "tests"):
        for path in (ROOT / folder).rglob("*.py"):
            name = path.relative_to(ROOT).as_posix()
            if name in WEBSITE_ONLY:
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if OLD.search(line):
                    bad.append(f"{name}:{n}")
    assert bad == []


def test_the_generator_and_the_dev_set_name_the_mapd_api_files():
    assert generate.INPUT_FILES["rates"] == Path(
        "data/mapd_api/ma000119_penalty_rates_2026.csv"
    )
    assert generate.INPUT_FILES["additions"] == Path(
        "data/mapd_api/ma000119_additions_2026.csv"
    )
    manifest = json.loads(
        (ROOT / "data/synthetic/dev/manifest.json").read_text(encoding="utf-8")
    )
    assert "data/mapd_api/ma000119_penalty_rates_2026.csv" in manifest["inputs"]
    assert not any("processed/ma000119" in k for k in manifest["inputs"])
