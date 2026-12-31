"""The rate inventory (docs/design/app.md 5.1, decisions 23 and 48).

    uv run python scripts/rate_inventory.py          # summary, and files outside the design's list
    uv run python scripts/rate_inventory.py --all    # every file with a rate value

Lists every tracked file (git ls-files) that contains a rate value from the
two MAPD CSVs, so the list of files derived from MAPD is complete rather than
remembered. A rate value is a dollar amount in either CSV (the 39 hourly
rates and the 2 additions), found as a whole amount ("32.13", not "132.13" or
"4.42.0"). Percentages aren't searched: 125 or 150 are too common to mean MAPD.

Text files are read as text, PDFs through their text layer. Images can't be
searched and are reported as not scanned. evals/heldout/ is counted but never
opened (CLAUDE.md): design 5.1 already lists the whole folder as derived.

Amounts worked out from a rate (8 h at $32.13 is $257.04) aren't found; the
folders design 5.1 lists as derived cover those (cases, recordings, fixtures).
"""

import argparse
import csv
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from award_agent.rules.rates import ADDITIONS as RATE_ADDITIONS
from award_agent.rules.rates import PENALTY_RATES

REPO_ROOT = Path(__file__).resolve().parents[2]
PENALTIES = PENALTY_RATES  # data/mapd_api/ (decision 55)
ADDITIONS = RATE_ADDITIONS
HELDOUT = "evals/heldout/"
IMAGES = (".jpg", ".jpeg", ".png", ".gif", ".webp")
# Design 5.1's list of files derived from MAPD, as path prefixes.
DESIGN_GROUPS = (
    "data/processed/ma000119_",
    "data/synthetic/",
    "docs/samples/",
    "tests/extraction/recordings/",
    "tests/agent/recordings/",
    "tests/evals/recordings/",
    "evals/runs/",
    "tests/agent/data/",
    "tests/fixtures/",
)


def rate_values(penalties: Path, additions: Path) -> dict[str, list[str]]:
    """Every dollar amount in the two CSVs, with where it comes from."""
    values: dict[str, list[str]] = {}
    with penalties.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            where = f"{row['level']} {row['day_kind']} ({row['clause']})"
            values.setdefault(row["hourly_rate"], []).append(where)
    with additions.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            values.setdefault(row["amount"], []).append(
                f"{row['kind']} ({row['clause']})"
            )
    return values


def _pattern(values) -> re.Pattern:
    names = "|".join(re.escape(v) for v in sorted(values, key=len, reverse=True))
    return re.compile(rf"(?<![\w.])({names})(?!\w|\.\d)")


def find_values(text: str, values) -> set[str]:
    return set(_pattern(values).findall(text))


@dataclass
class Found:
    hits: dict[str, set[str]] = field(default_factory=dict)
    not_scanned: list[str] = field(default_factory=list)
    heldout: int = 0


def _pdf_text(path: Path) -> str:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(path))
    return "\n".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))


def scan(root: Path, paths: Sequence[str], values) -> Found:
    pattern = _pattern(values)
    found = Found()
    for name in paths:
        if name.startswith(HELDOUT):
            found.heldout += 1  # never opened
            continue
        path = Path(root) / name
        if name.lower().endswith(IMAGES):
            found.not_scanned.append(name)
            continue
        if name.lower().endswith(".pdf"):
            text = _pdf_text(path)
        else:
            with path.open("rb") as f:
                data = f.read()
            if b"\0" in data:
                found.not_scanned.append(name)
                continue
            text = data.decode("utf-8", errors="replace")
        got = set(pattern.findall(text))
        if got:
            found.hits[name] = got
    return found


def group_of(name: str) -> str | None:
    for prefix in DESIGN_GROUPS:
        if name.startswith(prefix):
            return prefix if prefix.endswith("/") else prefix + "*.csv"
    return None


def _top(name: str) -> str:
    return name.split("/")[0] + "/" if "/" in name else name


def _values_text(got: set[str]) -> str:
    return ", ".join(sorted(got, key=float))


def report(found: Found, *, tracked: int, every_file: bool = False) -> list[str]:
    lines = [
        f"Tracked files: {tracked}; with a rate value: {len(found.hits)}",
        "",
        "In the folders design 5.1 lists as derived from MAPD:",
        "",
        "| Group | Files with a rate value |",
        "|---|---|",
    ]
    for prefix in DESIGN_GROUPS:
        label = prefix if prefix.endswith("/") else prefix + "*.csv"
        n = sum(group_of(name) == label for name in found.hits)
        lines.append(f"| {label} | {n} |")
    outside = sorted(n for n in found.hits if group_of(n) is None)
    lines += ["", f"Outside those folders: {len(outside)} files"]
    lines += [f"- {n}: {_values_text(found.hits[n])}" for n in outside]
    if every_file:
        lines += ["", "Every file with a rate value:"]
        lines += [f"- {n}: {_values_text(found.hits[n])}" for n in sorted(found.hits)]
    if found.not_scanned:
        tops = sorted(
            {_top(n) if group_of(n) is None else group_of(n) for n in found.not_scanned}
        )
        lines += [
            "",
            f"Not scanned (images): {len(found.not_scanned)}, all in {', '.join(tops)}"
            if len(tops) <= 3
            else f"Not scanned (images): {len(found.not_scanned)}",
        ]
    lines += [
        "",
        f"evals/heldout/: {found.heldout} tracked files, derived by design (decision 23), not opened",
    ]
    return lines


def default_git(args: Sequence[str]) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout


def main(
    argv=None,
    *,
    root: Path = REPO_ROOT,
    git: Callable[[Sequence[str]], str] = default_git,
    penalties: Path = PENALTIES,
    additions: Path = ADDITIONS,
    out: Callable[[str], None] = print,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--all", action="store_true", help="name every file")
    args = parser.parse_args(argv)
    paths = [p for p in git(["ls-files"]).splitlines() if p]
    values = rate_values(penalties, additions)
    found = scan(root, paths, values)
    for line in report(found, tracked=len(paths), every_file=args.all):
        out(line)
    return 0
