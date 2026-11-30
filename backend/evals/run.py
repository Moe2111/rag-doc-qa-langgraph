"""Run the golden set in-process against the sample workspace. SPENDS CREDIT.

    uv run python -m evals.run                     # all 40, judged
    uv run python -m evals.run --ids csf-tiers     # a subset
    uv run python -m evals.run --no-judge          # answers only, no judge calls

Writes evals/results/v2-<UTC time>.json at the repo root after every question
(so an interrupted run keeps what it paid for; "complete" says whether it
finished) and prints the summary. The workspace is DOCQA_SAMPLE_WORKSPACE unless
--workspace is given; seed it first with scripts/seed_sample.py.
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langchain_core.callbacks import UsageMetadataCallbackHandler, get_usage_metadata_callback

from docqa.corpus import Corpus
from docqa.domain import AskRequest, Citation, DocumentId, WorkspaceId
from docqa.settings import Settings
from docqa.wiring import Core, build_core, build_judge_model, configure_tracing
from evals.golden import GOLDEN_PATH, GoldenItem, load_golden
from evals.judges import CitedPassage, Judge
from evals.scoring import CitedPage, Result, Summary, summarize

RESULTS_DIR = GOLDEN_PATH.parent / "results"
REPO_ROOT = GOLDEN_PATH.parents[1]
PASSAGE_SEARCH_K = 50


def full_passage(corpus: Corpus, ws: WorkspaceId, citation: Citation) -> CitedPassage | None:
    """The whole cited chunk: search its document with the snippet and take the
    passage on the cited page that starts with it. None when no passage does,
    so faithfulness is never judged against the snippet alone."""
    hits = corpus.search(ws, citation.snippet, k=PASSAGE_SEARCH_K, only=[citation.document_id])
    for passage in hits:
        if passage.page == citation.page and passage.text.startswith(citation.snippet):
            return CitedPassage(
                n=citation.n, document=citation.name, page=citation.page, text=passage.text
            )
    return None


def document_ids(core: Core, ws: WorkspaceId, items: Sequence[GoldenItem]) -> dict[str, DocumentId]:
    """Document name -> id for every document the golden set names. Raises
    ValueError when the workspace lacks one, so a run never starts against the
    wrong data."""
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


def _tokens(usage: UsageMetadataCallbackHandler) -> dict[str, int]:
    return {m: u["input_tokens"] + u["output_tokens"] for m, u in usage.usage_metadata.items()}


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
        return _failed(item, f"the earlier turn {item.after} did not run", {})
    request = AskRequest(
        workspace=ws,
        question=item.question,
        thread_id=threads.get(item.after) if item.after else None,
        document_ids=[ids[name] for name in item.documents] if item.documents is not None else None,
    )
    with get_usage_metadata_callback() as usage:
        try:
            started = time.perf_counter()
            answer = core.answerer.ask(request, metadata={"eval_run": run_id, "golden_id": item.id})
            seconds = time.perf_counter() - started
        except Exception as error:  # one failed question must not lose the run
            return _failed(item, f"{type(error).__name__}: {error}"[:300], _tokens(usage))
    threads[item.id] = answer.thread_id
    result = Result(
        id=item.id,
        category=item.category,
        expect=item.expect,
        refused=answer.refused,
        text=answer.text,
        citations=[CitedPage(document=c.name, page=c.page) for c in answer.citations],
        seconds=round(seconds, 2),
        tokens=_tokens(usage),
        thread_id=answer.thread_id,
    )
    if judge is None or answer.refused:
        return result
    return _judge(core, ws, item, judge, by_id, answer.text, answer.citations, result)


def _judge(
    core: Core,
    ws: WorkspaceId,
    item: GoldenItem,
    judge: Judge,
    by_id: dict[str, GoldenItem],
    text: str,
    citations: Sequence[Citation],
    result: Result,
) -> Result:
    """Judge a paid-for answer. A judge failure leaves the verdict None and is
    noted; it never turns the answer into an error."""
    notes: list[str] = []
    correct: bool | None = None
    faithful: bool | None = None
    with get_usage_metadata_callback() as usage:
        try:
            if item.expect == "answer":
                previous = by_id[item.after].question if item.after else None
                verdict = judge.correct(item.question, item.reference, text, previous)
                correct = verdict.passed if verdict else None
                notes.append(
                    f"correctness: {verdict.reason if verdict else 'no parseable verdict'}"
                )
            found = [full_passage(core.corpus, ws, c) for c in citations]
            passages = [p for p in found if p is not None]
            if len(passages) < len(found):
                missing = [c.n for c, p in zip(citations, found, strict=True) if p is None]
                notes.append(f"faithfulness: not judged, passage not found for {missing}")
            else:
                verdict = judge.faithful(text, passages)
                faithful = verdict.passed if verdict else None
                notes.append(
                    f"faithfulness: {verdict.reason if verdict else 'no parseable verdict'}"
                )
        except Exception as error:
            notes.append(f"judge error: {type(error).__name__}: {error}"[:300])
    return result.model_copy(
        update={
            "correct": correct,
            "faithful": faithful,
            "judge_notes": " | ".join(notes),
            "judge_tokens": _tokens(usage),
        }
    )


def _failed(item: GoldenItem, error: str, tokens: dict[str, int]) -> Result:
    return Result(
        id=item.id,
        category=item.category,
        expect=item.expect,
        refused=False,
        text="",
        citations=[],
        seconds=0,
        tokens=tokens,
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
        f"{pct(summary.citation_accuracy_document)} (document)",
        f"correctness {pct(summary.correctness)}, faithfulness {pct(summary.faithfulness)}",
        f"latency p50 {sec(summary.latency_p50)}, p95 {sec(summary.latency_p95)}",
        f"tokens {summary.tokens}, judge {summary.judge_tokens}",
        "by category: " + ", ".join(f"{k} {pct(v)}" for k, v in summary.by_category.items()),
    ]
    return "\n".join(lines)


def git_commit() -> str:
    """HEAD, with "+dirty" when the working tree has changes; "unknown" outside git."""

    executable = shutil.which("git")
    if executable is None:
        return "unknown"

    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 -- fixed git arguments, no user input
            [executable, *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        head = git("rev-parse", "HEAD")
        dirty = git("status", "--porcelain", "--untracked-files=no")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return f"{head}+dirty" if dirty else head


def select(items: list[GoldenItem], ids: Sequence[str]) -> list[GoldenItem]:
    """The items named, plus the earlier turns their follow-ups need. Raises
    ValueError on an unknown id."""
    unknown = sorted(set(ids) - {item.id for item in items})
    if unknown:
        raise ValueError(f"unknown golden ids: {', '.join(unknown)}")
    wanted = set(ids)
    for item in reversed(items):
        if item.id in wanted and item.after:
            wanted.add(item.after)
    return [item for item in items if item.id in wanted]


def main() -> None:
    reconfigure: Any = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(errors="replace")  # a cp1252 pipe must not abort a paid run
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--workspace", type=uuid.UUID, default=None)
    parser.add_argument("--ids", nargs="+", default=None, help="run only these golden ids")
    parser.add_argument("--no-judge", action="store_true")
    args = parser.parse_args()

    settings = Settings()
    workspace = args.workspace or settings.docqa_sample_workspace
    if workspace is None:
        parser.error("set DOCQA_SAMPLE_WORKSPACE or pass --workspace")

    items = load_golden()
    if args.ids:
        try:
            items = select(items, args.ids)
        except ValueError as error:
            parser.error(str(error))

    configure_tracing(settings)
    core = build_core(settings)
    judge = None if args.no_judge else Judge(build_judge_model(settings))
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"v2-{run_id}.json"
    header: dict[str, Any] = {
        "run_id": run_id,
        "commit": git_commit(),
        "version": settings.docqa_version,
        "writer": f"{settings.docqa_writer_model} ({settings.docqa_writer_effort})",
        "small": f"{settings.docqa_small_model} ({settings.docqa_small_effort})",
        "judge": None
        if judge is None
        else f"{settings.docqa_judge_model} ({settings.docqa_judge_effort})",
        "embedding": f"{settings.docqa_embedding_model} ({settings.docqa_embedding_dim})",
        "top_k": settings.docqa_top_k,
        "max_rewrites": settings.docqa_max_rewrites,
    }
    done: list[Result] = []

    def write(*, complete: bool) -> Summary:
        summary = summarize(items, done)
        record = header | {
            "complete": complete,
            "summary": summary.model_dump(),
            "results": [r.model_dump() for r in done],
        }
        out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
        return summary

    def progress(result: Result) -> None:
        done.append(result)
        write(complete=False)
        status = result.error or ("refused" if result.refused else "answered")
        verdict = "" if result.correct is None else f" correct={result.correct}"
        if result.faithful is not None:
            verdict += f" faithful={result.faithful}"
        print(f"{result.id:32} {status}{verdict} {result.seconds}s", flush=True)

    run_items(core, WorkspaceId(str(workspace)), items, judge, run_id=run_id, on_result=progress)
    summary = write(complete=True)
    print(f"\n{format_summary(summary)}\n\nwrote {Path(out).relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
