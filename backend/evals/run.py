"""Run the golden set in-process against the sample workspace. SPENDS CREDIT.

    uv run python -m evals.run                     # all 40, judged
    uv run python -m evals.run --ids csf-tiers     # a subset
    uv run python -m evals.run --no-judge          # answers only, no judge calls

Writes evals/results/v2-<UTC time>.json at the repo root and prints the summary.
The workspace is DOCQA_SAMPLE_WORKSPACE unless --workspace is given; seed it
first with scripts/seed_sample.py.
"""

import argparse
import json
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from langchain_core.callbacks import get_usage_metadata_callback

from docqa.corpus import Corpus
from docqa.domain import AskRequest, Citation, DocumentId, WorkspaceId
from docqa.settings import Settings
from docqa.wiring import Core, build_core, build_judge_model, configure_tracing
from evals.golden import GOLDEN_PATH, GoldenItem, load_golden
from evals.judges import Judge
from evals.scoring import CitedSource, Result, Summary, summarize

RESULTS_DIR = GOLDEN_PATH.parent / "results"


def full_passage(corpus: Corpus, ws: WorkspaceId, citation: Citation) -> str:
    """The whole cited chunk: search its document with the snippet and take the
    passage that starts with it. Falls back to the snippet if none does."""
    for passage in corpus.search(ws, citation.snippet, k=8, only=[citation.document_id]):
        if passage.page == citation.page and passage.text.startswith(citation.snippet):
            return passage.text
    return citation.snippet


def document_ids(core: Core, ws: WorkspaceId, items: Sequence[GoldenItem]) -> dict[str, DocumentId]:
    """File name -> id for every document the golden set names. Raises ValueError
    when the workspace lacks one, so a run never starts against the wrong data."""
    ids = {info.name: info.document_id for info in core.library.list(ws)}
    named = {s.document for item in items for s in item.sources}
    named |= {name for item in items for name in item.documents or []}
    missing = sorted(named - ids.keys())
    if missing:
        raise ValueError(f"workspace {ws} lacks {', '.join(missing)}: run scripts/seed_sample.py")
    return ids


def run_items(
    core: Core,
    ws: WorkspaceId,
    items: Sequence[GoldenItem],
    judge: Judge | None,
    *,
    run_id: str,
    on_result: Callable[[Result], None] = lambda _: None,
) -> list[Result]:
    ids = document_ids(core, ws, items)
    by_id = {item.id: item for item in items}
    threads: dict[str, str] = {}
    results: list[Result] = []
    for item in items:
        result = _run_one(core, ws, item, judge, ids, by_id, threads, run_id)
        results.append(result)
        on_result(result)
    return results


def _run_one(
    core: Core,
    ws: WorkspaceId,
    item: GoldenItem,
    judge: Judge | None,
    ids: dict[str, DocumentId],
    by_id: dict[str, GoldenItem],
    threads: dict[str, str],
    run_id: str,
) -> Result:
    if item.after is not None and item.after not in threads:
        return _failed(item, f"the earlier turn {item.after} did not run")
    request = AskRequest(
        workspace=ws,
        question=item.question,
        thread_id=threads.get(item.after) if item.after else None,
        document_ids=[ids[name] for name in item.documents] if item.documents else None,
    )
    try:
        with get_usage_metadata_callback() as usage:
            started = time.perf_counter()
            answer = core.answerer.ask(request, metadata={"eval_run": run_id, "golden_id": item.id})
            seconds = time.perf_counter() - started
        threads[item.id] = answer.thread_id
        result = Result(
            id=item.id,
            category=item.category,
            expect=item.expect,
            refused=answer.refused,
            text=answer.text,
            citations=[CitedSource(document=c.name, page=c.page) for c in answer.citations],
            seconds=round(seconds, 2),
            tokens={
                m: u["input_tokens"] + u["output_tokens"] for m, u in usage.usage_metadata.items()
            },
        )
        if judge is None or answer.refused:
            return result
        notes: list[str] = []
        correct: bool | None = None
        if item.expect == "answer":
            previous = by_id[item.after].question if item.after else None
            verdict = judge.correct(item.question, item.reference, answer.text, previous)
            correct, notes = verdict.passed, [*notes, f"correctness: {verdict.reason}"]
        passages = [(c.n, full_passage(core.corpus, ws, c)) for c in answer.citations]
        verdict = judge.faithful(answer.text, passages)
        notes.append(f"faithfulness: {verdict.reason}")
        return result.model_copy(
            update={
                "correct": correct,
                "faithful": verdict.passed,
                "judge_notes": " | ".join(notes),
            }
        )
    except Exception as error:  # one failed question must not lose the run
        return _failed(item, f"{type(error).__name__}: {error}"[:300])


def _failed(item: GoldenItem, error: str) -> Result:
    return Result(
        id=item.id,
        category=item.category,
        expect=item.expect,
        refused=False,
        text="",
        citations=[],
        seconds=0,
        tokens={},
        error=error,
    )


def format_summary(summary: Summary) -> str:
    def pct(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.0%}"

    def sec(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.1f}s"

    lines = [
        f"questions {summary.questions}, errors {summary.errors}",
        f"refusal precision {pct(summary.refusal_precision)}, recall {pct(summary.refusal_recall)}",
        f"answered {pct(summary.answered_rate)} of answerable",
        f"citation accuracy {pct(summary.citation_accuracy)} (page), "
        f"{pct(summary.citation_accuracy_file)} (file)",
        f"correctness {pct(summary.correctness)}, faithfulness {pct(summary.faithfulness)}",
        f"latency p50 {sec(summary.latency_p50)}, p95 {sec(summary.latency_p95)}",
        f"tokens {summary.tokens}",
        "by category: " + ", ".join(f"{k} {pct(v)}" for k, v in summary.by_category.items()),
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--workspace", type=uuid.UUID, default=None)
    parser.add_argument("--ids", nargs="+", default=None, help="run only these golden ids")
    parser.add_argument("--no-judge", action="store_true")
    args = parser.parse_args()

    settings = Settings()
    workspace = args.workspace or settings.docqa_sample_workspace
    if workspace is None:
        parser.error("set DOCQA_SAMPLE_WORKSPACE or pass --workspace")
    configure_tracing(settings)

    items = load_golden()
    if args.ids:
        wanted = set(args.ids)
        # A follow-up needs its earlier turn: pull parents in.
        for item in reversed(items):
            if item.id in wanted and item.after:
                wanted.add(item.after)
        items = [item for item in items if item.id in wanted]

    core = build_core(settings)
    judge = None if args.no_judge else Judge(build_judge_model(settings))
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    def progress(result: Result) -> None:
        status = result.error or ("refused" if result.refused else "answered")
        verdict = "" if result.correct is None else f" correct={result.correct}"
        print(f"{result.id:32} {status}{verdict} {result.seconds}s", flush=True)

    results = run_items(
        core, WorkspaceId(str(workspace)), items, judge, run_id=run_id, on_result=progress
    )
    summary = summarize(items, results)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"v2-{run_id}.json"
    record = {
        "run_id": run_id,
        "version": settings.docqa_version,
        "writer": f"{settings.docqa_writer_model} ({settings.docqa_writer_effort})",
        "small": f"{settings.docqa_small_model} ({settings.docqa_small_effort})",
        "judge": None
        if judge is None
        else f"{settings.docqa_judge_model} ({settings.docqa_judge_effort})",
        "top_k": settings.docqa_top_k,
        "summary": summary.model_dump(),
        "results": [r.model_dump() for r in results],
    }
    out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"\n{format_summary(summary)}\n\nwrote {Path(out).relative_to(GOLDEN_PATH.parents[1])}")


if __name__ == "__main__":
    main()
