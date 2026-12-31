"""The live extraction command (docs/design/extraction.md section 7.3).

    uv run python scripts/run_extraction.py --set dev --cases 20 --model claude-opus-5-5
    uv run python scripts/run_extraction.py --set dev --case-ids DEV-0043 DEV-0052 --model claude-haiku-5-5

Before any call it prints the estimated cost, and it stops if .env or the
key is missing. More than 20 cases needs --confirm-full-run (decision 30).
--max-cost stops a run before a call would take it over the limit. Answers
are cached by model, settings, prompt, schema and document, so an unchanged
case costs nothing the second time.

Each run writes evals/runs/extraction/<run-id>/calls.jsonl (one line per
call: tokens, latency, cost, cached or not) and summary.json (the section 6
metrics). --record also writes each model response to
tests/extraction/recordings/<model>/ for replay tests. Nothing written holds the key.

The agent sees only the rendered documents. The scorer also reads
agent_inputs(case) and the answer key (score.answer_key).
"""

import argparse
import asyncio
import hashlib
import json
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from award_agent.extraction.agent import (
    PROMPT_VERSION,
    SCHEMA_VERSION,
    SCHEMAS,
    Document,
    DocumentResult,
    cache_settings,
    extract_document,
    live_model,
)
from award_agent.extraction.cache import CACHE_DIR, ResponseCache, cache_key
from award_agent.extraction.costs import (
    call_cost,
    call_cost_high,
    estimate,
    load_prices,
    scrub,
)
from award_agent.extraction.score import (
    answer_key,
    median,
    percentile,
    score_case,
    summarise,
)
from award_agent.extraction.settings import ENV_FILE, MissingKeyError, load_api_key
from award_agent.rendering.truth import PayslipTruth, RosterTruth
from award_agent.rules.holidays import load_public_holidays
from award_agent.rules.rates import MAPD_2026_COVERAGE_END, load_rate_book
from award_agent.synthetic.generate import default_inputs
from award_agent.synthetic.load import agent_inputs, load_cases

REPO_ROOT = Path(__file__).resolve().parents[3]
DEV_DIR = REPO_ROOT / "data" / "synthetic" / "dev"
RENDERED_DIR = DEV_DIR / "rendered"
RUNS_DIR = REPO_ROOT / "evals" / "runs" / "extraction"
RECORDINGS_DIR = REPO_ROOT / "tests" / "extraction" / "recordings"
SLICE = 20  # decision 30: develop in 20-case slices
KINDS = ("payslip", "roster")
MEDIA = {".pdf": "application/pdf", ".jpg": "image/jpeg"}
TRUTH = {"payslip": PayslipTruth, "roster": RosterTruth}


class RenderedMissingError(RuntimeError):
    pass


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _not_negative(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("can't be negative")
    return value


def parse_options(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="run_extraction.py", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--set", dest="set_name", choices=["dev"], required=True)
    pick = parser.add_mutually_exclusive_group(required=True)
    pick.add_argument("--cases", type=_positive, help="how many cases, from --offset")
    pick.add_argument(
        "--case-ids",
        nargs="+",
        metavar="CASE_ID",
        help="run these cases, in this order",
    )
    parser.add_argument(
        "--offset",
        type=_not_negative,
        default=None,
        help="with --cases: skip this many first",
    )
    parser.add_argument("--model", choices=sorted(load_prices()), required=True)
    parser.add_argument("--max-cost", type=Decimal, default=Decimal("5.00"), help="USD")
    parser.add_argument(
        "--no-cache", action="store_true", help="don't reuse cached answers"
    )
    parser.add_argument("--confirm-full-run", action="store_true")
    parser.add_argument(
        "--record", action="store_true", help="save responses for replay tests"
    )
    args = parser.parse_args(argv)
    if args.case_ids is not None:
        if args.offset is not None:
            parser.error("--offset goes with --cases, not --case-ids")
        repeated = sorted({c for c in args.case_ids if args.case_ids.count(c) > 1})
        if repeated:
            parser.error(f"case named more than once: {', '.join(repeated)}")
        unknown = [c for c in args.case_ids if c not in dev_case_ids()]
        if unknown:
            parser.error(f"not in the dev set: {', '.join(unknown)}")
    count = len(args.case_ids) if args.case_ids is not None else args.cases
    if count > SLICE and not args.confirm_full_run:
        parser.error(
            f"a run of more than {SLICE} cases needs --confirm-full-run "
            "(decision 30: develop in 20-case slices)"
        )
    return args


def dev_case_ids() -> list[str]:
    manifest = json.loads((DEV_DIR / "manifest.json").read_text(encoding="utf-8"))
    return [name.removesuffix(".json") for name in manifest["cases"]]


def pick_cases(args: argparse.Namespace) -> list:
    cases = load_cases(DEV_DIR)
    if args.case_ids is not None:
        by_id = {case.case_id: case for case in cases}
        return [by_id[case_id] for case_id in args.case_ids]
    offset = args.offset or 0
    return cases[offset : offset + args.cases]


def rendered_documents(folder: Path) -> Callable:
    """Each case's documents and truth from render_documents.py's output,
    checked against its manifest."""
    manifest_path = folder / "manifest.json"
    if not manifest_path.is_file():
        raise RenderedMissingError(
            f"no rendered documents in {folder}: run "
            "uv run python scripts/render_documents.py --set dev"
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    source = hashlib.sha256((DEV_DIR / "manifest.json").read_bytes()).hexdigest()
    if manifest["source_manifest"] != source:
        raise RenderedMissingError(
            "the rendered documents are from another dev set: render again"
        )

    def load(case) -> dict:
        out = {}
        for kind in KINDS:
            (path,) = [
                folder / case.case_id / f"{kind}{ext}"
                for ext in MEDIA
                if (folder / case.case_id / f"{kind}{ext}").is_file()
            ]
            data = path.read_bytes()
            if (
                hashlib.sha256(data).hexdigest()
                != manifest["files"][f"{case.case_id}/{path.name}"]
            ):
                raise RenderedMissingError(f"{path} doesn't match the render manifest")
            truth_path = folder / case.case_id / f"{kind}.truth.json"
            truth = TRUTH[kind].model_validate_json(truth_path.read_bytes())
            out[kind] = (Document(kind, data, MEDIA[path.suffix]), truth)
        return out

    return load


def _usage(r: DocumentResult) -> dict:
    return {
        "input_tokens": r.input_tokens,
        "output_tokens": r.output_tokens,
        "cache_read_tokens": r.cache_read_tokens,
        "cache_write_tokens": r.cache_write_tokens,
        "requests": r.requests,
    }


class CallLog:
    def __init__(self, path: Path) -> None:
        self.path = path

    def write(self, record: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(scrub(json.dumps(record, sort_keys=True, default=str)) + "\n")


def main(
    argv: Sequence[str] | None = None,
    *,
    env_file: Path = ENV_FILE,
    runs_dir: Path = RUNS_DIR,
    cache_dir: Path = CACHE_DIR,
    recordings_dir: Path = RECORDINGS_DIR,
    rendered_dir: Path = RENDERED_DIR,
    documents: Callable | None = None,
    make_model: Callable | None = None,
    out: Callable = print,
) -> int:
    """`documents(case)` gives each document and its truth; `make_model(case_id,
    kind)` gives the model to call. Both default to the real ones; tests pass
    stand-ins."""
    args = parse_options(argv)
    price = load_prices()[args.model]
    cases = pick_cases(args)
    try:
        documents = documents or rendered_documents(rendered_dir)
        docs = {case.case_id: documents(case) for case in cases}
    except RenderedMissingError as e:
        out(f"Stopped: {e}")
        return 2

    cache = ResponseCache(cache_dir, enabled=not args.no_cache)
    keys = {
        (cid, kind): cache_key(
            model=args.model,
            settings=cache_settings(),
            prompt_version=PROMPT_VERSION,
            schema_version=SCHEMA_VERSION,
            document=kind,
            data=pair[kind][0].data,
        )
        for cid, pair in docs.items()
        for kind in KINDS
    }
    cached = sum(cache.get(k) is not None for k in keys.values())
    to_call = len(keys) - cached
    low, high = estimate(price, to_call)
    out(
        f"Estimated cost: ${low:.2f}–${high:.2f} for {to_call} calls ({cached} cached) "
        f"on {args.model}; this run stops before passing ${args.max_cost:.2f} (--max-cost)"
    )

    if make_model is None and to_call:
        try:
            key = load_api_key(env_file)
        except MissingKeyError as e:
            out(f"Stopped before the first call: {scrub(str(e))}")
            return 2
        model = live_model(args.model, key)

        def make_model(case_id: str, kind: str):
            return model

    rate_book = load_rate_book(
        *(default_inputs()[k] for k in ("rates", "additions")), MAPD_2026_COVERAGE_END
    )
    calendar = load_public_holidays(default_inputs()["holidays"])
    run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-{args.model}"
    run_dir = Path(runs_dir) / run_id
    log = CallLog(run_dir / "calls.jsonl")
    spent = Decimal(0)
    pydantic_spent = Decimal(0)
    tokens = {"input": 0, "output": 0}
    latencies: list[float] = []
    scores = []
    stopped = None

    for case in cases:
        pair = docs[case.case_id]
        outputs, fresh_kinds = {}, []
        for kind in KINDS:
            entry = cache.get(keys[(case.case_id, kind)])
            if entry is None:
                fresh_kinds.append(kind)
                continue
            outputs[kind] = SCHEMAS[kind].model_validate(entry["output"])
            log.write(
                {
                    "case_id": case.case_id,
                    "document": kind,
                    "model": args.model,
                    **entry["usage"],
                    "latency_s": entry["latency_s"],
                    "cost_usd": "0",
                    "pydantic_ai_cost_usd": None,
                    "from_cache": True,
                }
            )
        if fresh_kinds:
            if spent + len(fresh_kinds) * call_cost_high(price) > args.max_cost:
                stopped = f"the next call could take the run over ${args.max_cost:.2f} (--max-cost)"
                break
            started = time.perf_counter()
            results = asyncio.run(
                _gather(
                    [
                        extract_document(pair[kind][0], make_model(case.case_id, kind))
                        for kind in fresh_kinds
                    ]
                )
            )
            latency = time.perf_counter() - started
            errors = []
            for kind, result in zip(fresh_kinds, results, strict=True):
                if isinstance(result, BaseException):
                    errors.append(result)
                    log.write(
                        {
                            "case_id": case.case_id,
                            "document": kind,
                            "model": args.model,
                            "error": f"{type(result).__name__}: {result}",
                        }
                    )
                    continue
                cost = call_cost(price, result.input_tokens, result.output_tokens)
                spent += cost
                pydantic_spent += result.pydantic_ai_cost or 0
                tokens["input"] += result.input_tokens
                tokens["output"] += result.output_tokens
                outputs[kind] = result.output
                log.write(
                    {
                        "case_id": case.case_id,
                        "document": kind,
                        "model": args.model,
                        **_usage(result),
                        "latency_s": round(result.latency_s, 3),
                        "cost_usd": str(cost),
                        "pydantic_ai_cost_usd": str(result.pydantic_ai_cost)
                        if result.pydantic_ai_cost is not None
                        else None,
                        "from_cache": False,
                    }
                )
                cache.put(
                    keys[(case.case_id, kind)],
                    {
                        "output": json.loads(result.output.model_dump_json()),
                        "usage": _usage(result),
                        "latency_s": round(result.latency_s, 3),
                    },
                )
                if args.record:
                    _record(
                        Path(recordings_dir)
                        / args.model,  # never overwrite another model's
                        case.case_id,
                        kind,
                        args.model,
                        result,
                    )
            if errors:
                stopped = scrub(
                    f"a call failed: {type(errors[0]).__name__}: {errors[0]}"
                )
                break
            if len(fresh_kinds) == len(KINDS):
                latencies.append(latency)
        scores.append(
            score_case(
                case_id=case.case_id,
                inputs=agent_inputs(case),
                key=answer_key(case),
                payslip_truth=pair["payslip"][1],
                roster_truth=pair["roster"][1],
                payslip=outputs["payslip"],
                roster=outputs["roster"],
                rate_book=rate_book,
                calendar=calendar,
            )
        )

    summary = {
        "run": {
            "run_id": run_id,
            "set": args.set_name,
            "model": args.model,
            "cases": len(scores),
            "offset": None if args.case_ids is not None else (args.offset or 0),
            "case_ids": [case.case_id for case in cases],
            "prompt_version": PROMPT_VERSION,
            "schema_version": SCHEMA_VERSION,
            "cache_used": not args.no_cache,
            "max_cost_usd": str(args.max_cost),
            "stopped": stopped,
        },
        **summarise(scores),
        "latency": {
            "cases_timed": len(latencies),
            "p50_s": median(latencies),
            "p95_s": percentile(latencies, 95),
        },
        "tokens": tokens,
        "cost": {
            "total_usd": str(spent),
            "per_case_usd": str(spent / len(scores)) if scores else None,
            "pydantic_ai_total_usd": str(pydantic_spent),
            "prices": {"source": price.source, "read_on": str(price.read_on)},
        },
    }
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "summary.json").write_text(
        scrub(json.dumps(summary, indent=2, sort_keys=True, default=str)) + "\n",
        encoding="utf-8",
    )
    _report(summary, run_dir, out)
    if stopped:
        out(f"Stopped: {stopped}")
        return 1
    return 0


async def _gather(calls):
    return await asyncio.gather(*calls, return_exceptions=True)


def _record(
    folder: Path, case_id: str, kind: str, model: str, result: DocumentResult
) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    record = {
        "case_id": case_id,
        "document": kind,
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "usage": _usage(result),
        "responses": json.loads(result.recording),
    }
    text = scrub(json.dumps(record, indent=2, sort_keys=True))
    (folder / f"{case_id}-{kind}.json").write_text(text + "\n", encoding="utf-8")


def _report(summary: dict, run_dir: Path, out: Callable) -> None:
    run = summary["run"]
    if not run["cases"]:
        out(f"No case was scored. Log: {run_dir}")
        return
    layer2 = summary["fields"]["layer2"]["all"]
    verdict = summary["verdict"]
    out(
        f"{run['cases']} cases on {run['model']}: field accuracy {layer2['accuracy']:.1%}, "
        f"inventions {layer2['inventions']}, all fields exact "
        f"{summary['cases']['all_fields_exact']:.1%}"
    )
    out(
        f"Verdicts: {verdict['effects']}; missed underpayments "
        f"{verdict['missed_underpayments']}"
    )
    latency = summary["latency"]
    if latency["cases_timed"]:
        out(
            f"Latency per case: p50 {latency['p50_s']:.1f} s, p95 {latency['p95_s']:.1f} s"
        )
    out(f"Cost: ${Decimal(summary['cost']['total_usd']):.2f}. Log: {run_dir}")
