"""Score a v1 baseline run (evals/v1/run_v1.mts output) with v2's metrics. SPENDS
CREDIT unless --no-judge (the refusal and correctness judges).

    uv run python -m evals.v1 ../evals/results/v1-<UTC>.jsonl [--no-judge]

Writes the .json next to the .jsonl and prints the summary. v1 differs from v2 in
ways the scoring has to bridge:

- Citations: v1 names source files in its prose, not page markers. A citation is
  a corpus file name the answer mentions, scored at document level only.
- Refusal: v1's prompt asks for "you don't know based on the documents
  provided", but v1 often wraps that in explanation. An answer is a refusal
  when it opens with the sentence or is short and contains it, or, when
  judging, when the judge finds it declines the question.
- Citation accuracy at page level is n/a: v1 has no pages.
- Faithfulness: not judged. With no markers there is no claim-to-passage link.
- Tokens: v1's answerQuestion does not return usage.
"""

import argparse
import json
import re
from pathlib import Path

from langchain_core.callbacks import get_usage_metadata_callback

from docqa.settings import Settings
from docqa.wiring import build_judge_model
from evals.golden import GoldenItem, load_golden
from evals.judges import Judge
from evals.run import format_summary
from evals.scoring import CitedPage, Result, summarize

APOSTROPHES = "'\N{RIGHT SINGLE QUOTATION MARK}"
REFUSAL = re.compile(rf"(do not|don[{APOSTROPHES}]t) know based on the documents", re.IGNORECASE)
SHORT_REFUSAL_CHARS = 300


def is_refusal(text: str) -> bool:
    head = text.strip()[:120]
    return bool(REFUSAL.search(head)) or (
        len(text.strip()) < SHORT_REFUSAL_CHARS and bool(REFUSAL.search(text))
    )


def cited_documents(text: str, names: set[str]) -> list[CitedPage]:
    """Corpus documents the answer names, in order of first mention."""
    found = sorted((text.find(name), name) for name in names if name in text)
    return [CitedPage(document=name, page=None) for _, name in found]


def to_result(item: GoldenItem, record: dict[str, object], names: set[str]) -> Result:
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


def judge_result(judge: Judge, item: GoldenItem, by_id: dict[str, GoldenItem], r: Result) -> Result:
    """Refusal check for answers the phrase rule let through, then correctness."""
    if r.error or r.refused:
        return r
    update: dict[str, object] = {}
    notes: list[str] = []
    with get_usage_metadata_callback() as usage:
        try:
            declined = judge.declined(item.question, r.text)
            if declined and declined.passed:
                update |= {"refused": True, "citations": []}
                notes.append(f"declined: {declined.reason}")
            elif item.expect == "answer":
                previous = by_id[item.after].question if item.after else None
                verdict = judge.correct(item.question, item.reference, r.text, previous)
                update["correct"] = verdict.passed if verdict else None
                notes.append(
                    f"correctness: {verdict.reason if verdict else 'no parseable verdict'}"
                )
        except Exception as error:
            notes.append(f"judge error: {type(error).__name__}: {error}"[:300])
    tokens = {m: u["input_tokens"] + u["output_tokens"] for m, u in usage.usage_metadata.items()}
    return r.model_copy(update=update | {"judge_notes": " | ".join(notes), "judge_tokens": tokens})


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("run", type=Path, help="the v1-<UTC>.jsonl from run_v1.mts")
    parser.add_argument("--no-judge", action="store_true")
    args = parser.parse_args()

    golden = load_golden()
    by_id = {item.id: item for item in golden}
    names = {s.document for item in golden for s in item.sources}
    lines = args.run.read_text(encoding="utf-8").splitlines()
    records: list[dict[str, object]] = [json.loads(line) for line in lines if line.strip()]
    items = [by_id[str(r["id"])] for r in records]
    results = [to_result(by_id[str(r["id"])], r, names) for r in records]

    settings = Settings()
    if not args.no_judge:
        judge = Judge(build_judge_model(settings))
        results = [judge_result(judge, by_id[r.id], by_id, r) for r in results]

    summary = summarize(items, results).model_copy(update={"citation_accuracy": None})
    record = {
        "run": args.run.name,
        "system": "v1 rag-doc-qa@8db1204 (claude-sonnet-5, voyage-3-lite 512, top-k 4)",
        "judge": None
        if args.no_judge
        else f"{settings.docqa_judge_model} ({settings.docqa_judge_effort})",
        "summary": summary.model_dump(),
        "results": [r.model_dump() for r in results],
    }
    out = args.run.with_suffix(".json")
    out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"{format_summary(summary)}\n\nwrote {out}")


if __name__ == "__main__":
    main()
