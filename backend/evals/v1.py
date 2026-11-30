"""The v1 baseline: run rag-doc-qa@8db1204 on the golden set and score it with v2's
metrics. SPENDS CREDIT (except `score --no-judge`).

    uv run python -m evals.v1 ingest --v1-dir ../../rag-doc-qa-v1-baseline
    uv run python -m evals.v1 ask    --v1-dir ../../rag-doc-qa-v1-baseline [--ids ...]
    uv run python -m evals.v1 score  ../evals/results/v1-<UTC>.jsonl [--no-judge]

`ingest` and `ask` run evals/v1/run_v1.mts in the v1 checkout. It takes the
Pinecone settings from the checkout's .env.local (an index whose name contains
"eval", never the live demo's) and the Anthropic and Voyage keys from Settings,
passed in its environment. `score` writes the .json next to the .jsonl after
every item. v1 differs from v2 in ways the scoring has to bridge:

- Refusal: v1's prompt asks for "you don't know based on the documents
  provided", but v1 often wraps that in explanation. When judging, the judge
  decides whether each answer declines the question; a missing verdict makes
  the item an error, never an answer. Without the judge, an answer is a
  refusal when it opens with the sentence or is short and contains it.
- Citations: v1 names source files in prose. A citation is a corpus document the
  answer names, or any other "(source: X)" it gives (scored as a miss), counted
  once per answer. Page-level accuracy is n/a: v1 has no pages.
- Faithfulness: not judged. With no markers there is no claim-to-passage link.
- Tokens: v1's answerQuestion does not return usage.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from langchain_core.callbacks import get_usage_metadata_callback

from docqa.settings import Settings
from docqa.wiring import build_judge_model
from evals.golden import GOLDEN_PATH, GoldenItem, load_golden
from evals.judges import Judge
from evals.run import format_summary
from evals.scoring import CitedPage, Result, Summary, summarize

RUNNER = GOLDEN_PATH.parent / "v1" / "run_v1.mts"
APOSTROPHES = "'\N{RIGHT SINGLE QUOTATION MARK}"
REFUSAL = rf"(do not|don[{APOSTROPHES}]t) know based on the documents"
OPENS_WITH_REFUSAL = re.compile(rf"\s*(I\s+)?{REFUSAL}", re.IGNORECASE)
CONTAINS_REFUSAL = re.compile(REFUSAL, re.IGNORECASE)
SOURCE_TAG = re.compile(r"\(source:\s*([^)]+)\)", re.IGNORECASE)
SHORT_REFUSAL_CHARS = 300


def is_refusal(text: str) -> bool:
    """The phrase rule: opens with v1's sentence, or is short and contains it."""
    return bool(OPENS_WITH_REFUSAL.match(text)) or (
        len(text.strip()) < SHORT_REFUSAL_CHARS and bool(CONTAINS_REFUSAL.search(text))
    )


def cited_documents(text: str, names: set[str]) -> list[CitedPage]:
    """Each document the answer cites, once, in order of first mention: corpus
    names anywhere, plus any other name in a "(source: X)" tag."""
    mentions = [(text.find(name), name) for name in names if name in text]
    for tag in SOURCE_TAG.finditer(text):
        for name in (n.strip() for n in tag.group(1).split(",")):
            if name and name not in names:
                mentions.append((tag.start(1), name))
    first: dict[str, int] = {}
    for at, name in mentions:
        first[name] = min(at, first.get(name, at))
    return [CitedPage(document=name, page=None) for name in sorted(first, key=first.__getitem__)]


def to_result(item: GoldenItem, record: dict[str, object], names: set[str]) -> Result:
    """The phrase-rule outcome; judge_result replaces the refusal decision."""
    error = record.get("error")
    text = str(record.get("answer", ""))
    refused = error is None and is_refusal(text)
    return Result(
        id=item.id,
        category=item.category,
        expect=item.expect,
        refused=refused,
        text=text,
        citations=[] if refused or error else cited_documents(text, names),
        seconds=round(float(str(record.get("seconds", 0))), 2),
        tokens={},
        error=None if error is None else str(error),
    )


def judge_result(
    judge: Judge, item: GoldenItem, by_id: dict[str, GoldenItem], r: Result, names: set[str]
) -> Result:
    """The judge decides refusal for every answer, then correctness for answers to
    answerable questions. No refusal verdict makes the item an error."""
    if r.error:
        return r
    update: dict[str, object] = {}
    notes = [f"phrase rule: {'refused' if r.refused else 'answered'}"]
    with get_usage_metadata_callback() as usage:
        try:
            declined = judge.declined(item.question, r.text)
            if declined is None:
                update["error"] = "refusal not judged: no parseable verdict"
            else:
                notes.append(f"declined={declined.passed}: {declined.reason}")
                refused = declined.passed
                update |= {
                    "refused": refused,
                    "citations": [] if refused else cited_documents(r.text, names),
                }
                if not refused and item.expect == "answer":
                    previous = by_id[item.after].question if item.after else None
                    verdict = judge.correct(item.question, item.reference, r.text, previous)
                    update["correct"] = verdict.passed if verdict else None
                    reason = verdict.reason if verdict else "no parseable verdict"
                    notes.append(f"correctness: {reason}")
        except Exception as error:
            update["error"] = f"judge error: {type(error).__name__}: {error}"[:300]
    tokens = {m: u["input_tokens"] + u["output_tokens"] for m, u in usage.usage_metadata.items()}
    return r.model_copy(update=update | {"judge_notes": " | ".join(notes), "judge_tokens": tokens})


def phrase_rule_recall(results: list[Result]) -> float | None:
    """Refusal recall had refusals been decided by the phrase rule alone."""
    should = [r for r in results if r.error is None and r.expect == "refuse"]
    hits = sum(r.judge_notes.startswith("phrase rule: refused") for r in should)
    return hits / len(should) if should else None


def run_runner(command: str, v1_dir: Path, ids: list[str]) -> None:
    """run_v1.mts in the v1 checkout, with the two API keys from Settings."""
    settings = Settings()
    keys = {
        "ANTHROPIC_API_KEY": settings.anthropic_api_key,
        "VOYAGE_API_KEY": settings.voyage_api_key,
    }
    missing = [name for name, key in keys.items() if key is None]
    node = shutil.which("node")
    tsx = v1_dir / "node_modules" / "tsx" / "dist" / "cli.mjs"
    if missing or node is None or not tsx.exists():
        sys.exit(f"cannot run: missing {missing or 'node or tsx in the v1 checkout'}")
    env = os.environ | {name: key.get_secret_value() for name, key in keys.items() if key}
    subprocess.run(  # noqa: S603 -- fixed node, tsx and runner paths
        [node, str(tsx), str(RUNNER), command, *ids], cwd=v1_dir, env=env, check=True
    )


def score(run: Path, *, use_judge: bool) -> None:
    golden = load_golden()
    by_id = {item.id: item for item in golden}
    names = {s.document for item in golden for s in item.sources}
    lines: list[dict[str, object]] = [
        json.loads(line) for line in run.read_text(encoding="utf-8").splitlines() if line
    ]
    empty: dict[str, object] = {}
    header = next((r["header"] for r in lines if "header" in r), empty)
    records = [r for r in lines if "header" not in r]
    items = [by_id[str(r["id"])] for r in records]

    settings = Settings()
    judge = Judge(build_judge_model(settings)) if use_judge else None
    out = run.with_suffix(".json")
    done: list[Result] = []

    def write(*, complete: bool) -> Summary:
        summary = summarize(items, done).model_copy(update={"citation_accuracy": None})
        record = {
            "run": run.name,
            "v1": header,
            "judge": None
            if judge is None
            else f"{settings.docqa_judge_model} ({settings.docqa_judge_effort})",
            "complete": complete,
            "refusal_recall_phrase_rule_only": phrase_rule_recall(done) if judge else None,
            "summary": summary.model_dump(),
            "results": [r.model_dump() for r in done],
        }
        out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
        return summary

    for raw in records:
        item = by_id[str(raw["id"])]
        result = to_result(item, raw, names)
        if judge is not None:
            result = judge_result(judge, item, by_id, result, names)
        done.append(result)
        write(complete=False)
        print(f"{result.id:32} {result.error or ('refused' if result.refused else 'answered')}")
    summary = write(complete=True)
    print(f"\n{format_summary(summary)}\n\nwrote {out}")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("ingest", "ask"):
        p = sub.add_parser(name)
        p.add_argument("--v1-dir", type=Path, required=True, help="rag-doc-qa@8db1204 checkout")
        if name == "ask":
            p.add_argument("--ids", nargs="+", default=[])
    p = sub.add_parser("score")
    p.add_argument("run", type=Path, help="a v1-<UTC>.jsonl from ask")
    p.add_argument("--no-judge", action="store_true")
    args = parser.parse_args()

    if args.command == "score":
        score(args.run, use_judge=not args.no_judge)
    else:
        run_runner(args.command, args.v1_dir.resolve(), getattr(args, "ids", []))


if __name__ == "__main__":
    main()
