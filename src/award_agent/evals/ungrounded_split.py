"""Ungrounded numbers, split fairly (2026-12-24).

`ungrounded_numbers` (baseline.py) lists the numbers in an explanation that are
in neither our structured result nor the documents. This splits them into:

- `in_sources`: in the pay guide or the award text, so true but not from our
  result. A clause number counts only if the award has that clause and the
  sentence citing it shares a content word with the clause's own first line
  (the pay guide cites no clause numbers, so a clause the model names comes
  from its own memory);
- `invented`: found nowhere, the model's own working or a made-up value;
- `case_dates`: a date of the case itself (a day of the pay period or the day
  after it: the shifts, the morning after a shift that crossed midnight, the
  public holidays the baseline was given), which the strict count misses when
  it is written without a year or in another form; taken back out.

The pay guide and the award are git-ignored (data/raw/), so this runs locally,
never in CI. A heuristic: the report lists every item so it can be checked.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
NUMBER_WORDS = dict(
    zip(
        [
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
        ],
        range(1, 13),
        strict=True,
    )
)
GENERIC = {
    "employer",
    "employee",
    "employees",
    "must",
    "paid",
    "with",
    "that",
    "this",
    "from",
    "under",
    "their",
    "other",
    "than",
    "applicable",
    "adult",
    "apprentice",
    "each",
    "hour",
    "hours",
    "work",
    "worked",
}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("’", "'")).lower()


def _stem(word: str) -> str:
    return word[:-1] if word.endswith("s") and len(word) > 4 else word


def _content_words(text: str) -> set[str]:
    return {
        _stem(w)
        for w in re.findall(r"[a-z]+", text.lower())
        if len(w) >= 4 and w not in GENERIC
    }


@dataclass(frozen=True)
class Sources:
    text: str  # the pay guide and the award, normalised
    clause_heads: dict[str, set[str]]  # "24" or "24.2" -> content words of its line

    @classmethod
    def from_texts(cls, guide: str, award: str) -> "Sources":
        heads: dict[str, set[str]] = {}
        for line in award.splitlines():
            m = re.match(r"\s*(\d+(?:\.\d+)*)\.?\s+(\S.*)", line)
            if m and not re.search(r"\.{5,}", line):  # not a contents line
                words = _content_words(" ".join(m[2].split()[:12]))
                heads.setdefault(m[1], set()).update(words)
        return cls(text=_norm(f"{guide}\n{award}"), clause_heads=heads)

    @classmethod
    def load(cls, guide_pdf: Path, award_pdf: Path) -> "Sources":
        import pypdfium2 as pdfium

        def text(path: Path) -> str:
            pdf = pdfium.PdfDocument(str(path))
            return "\n".join(
                pdf[i].get_textpage().get_text_range() for i in range(len(pdf))
            )

        return cls.from_texts(text(guide_pdf), text(award_pdf))

    def has(self, *forms: str) -> bool:
        return any(
            re.search(rf"(?<![\w.]){re.escape(f.lower())}(?![\w%]|\.\d)", self.text)
            for f in forms
        )


@dataclass(frozen=True)
class Split:
    in_sources: tuple[str, ...] = ()
    invented: tuple[str, ...] = ()
    case_dates: tuple[str, ...] = ()


def _sentence(text: str, item: str) -> str:
    at = text.find(item)
    if at < 0:
        return text
    start = max(text.rfind(". ", 0, at), text.rfind("\n", 0, at)) + 1
    ends = [i for i in (text.find(". ", at), text.find("\n", at)) if i >= 0]
    return text[start : min(ends) if ends else len(text)]


def _time_forms(h: int, m: int) -> list[str]:
    h12, ap = (h % 12 or 12), ("am" if h < 12 else "pm")
    forms = [f"{h:02d}:{m:02d}"]
    for sep in (".", ":"):
        forms += [f"{h12}{sep}{m:02d} {ap}", f"{h12}{sep}{m:02d}{ap}"]
    if m == 0:
        forms += [f"{h12} {ap}", f"{h12}{ap}"]
        if h == 0:
            forms.append("midnight")
        if h == 12:
            forms += ["midday", "noon"]
    return forms


def _month(word: str) -> int | None:
    word = word.lower()
    for n, name in enumerate(MONTHS, start=1):
        if word in (name, name[:3]):
            return n
    return None


def _kind(item: str, text: str, sources: Sources, case_dates: set[date]) -> str:
    """'sources', 'invented' or 'case_dates' for one item."""
    raw = item.strip().rstrip(".")
    low = raw.lower()
    if m := re.fullmatch(r"clauses?\s+(.+)", low):
        numbers = re.findall(r"\d+(?:\.\d+)*", m[1])
        words = _content_words(_sentence(text, item))
        ok = numbers and all(
            n in sources.clause_heads and sources.clause_heads[n] & words
            for n in numbers
        )
        return "sources" if ok else "invented"
    if m := re.fullmatch(r"(\d{1,2})(?::(\d\d))?\s*([ap]m)?", low):
        if m[2] is None and m[3] is None:  # a bare number
            return "sources" if sources.has(low) else "invented"
        h, mins = int(m[1]), int(m[2] or 0)
        if m[3] == "pm" and h != 12:
            h += 12
        if m[3] == "am" and h == 12:
            h = 0
        return "sources" if sources.has(*_time_forms(h, mins)) else "invented"
    if m := re.fullmatch(r"(?:[a-z]+day )?(\d{1,2}) ([a-z]+)(?: (\d{4}))?", low):
        month = _month(m[2])
        if month is not None:
            day = int(m[1])
            if any(
                (d.month, d.day) == (month, day)
                and (m[3] is None or d.year == int(m[3]))
                for d in case_dates
            ):
                return "case_dates"
            name = MONTHS[month - 1]
            year = f" {m[3]}" if m[3] else ""
            forms = [f"{day} {name}{year}", f"{day:02d} {name}{year}"]
            return "sources" if sources.has(*forms) else "invented"
    if m := re.fullmatch(r"([a-z]+|\d+) (hours?|minutes?)", low):
        n = NUMBER_WORDS.get(m[1], m[1])
        unit = m[2].rstrip("s")
        forms = [f"{n} {unit}", f"{n} {unit}s", low]
        return "sources" if sources.has(*forms) else "invented"
    if m := re.fullmatch(r"\$?([\d,]+(?:\.\d+)?)(%?)", low):
        bare = m[1].replace(",", "")
        forms = {m[1] + m[2], bare + m[2]}
        return "sources" if sources.has(*forms) else "invented"
    return "sources" if sources.has(low) else "invented"


def split_ungrounded(
    text: str,
    items: Sequence[str],
    sources: Sources,
    case_dates: Iterable[date] = (),
) -> Split:
    dates = set(case_dates)
    out: dict[str, list[str]] = {"sources": [], "invented": [], "case_dates": []}
    for item in items:
        out[_kind(item, text, sources, dates)].append(item)
    return Split(
        in_sources=tuple(out["sources"]),
        invented=tuple(out["invented"]),
        case_dates=tuple(out["case_dates"]),
    )
