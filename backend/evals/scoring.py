"""Per-question results and the metrics scored in code (ARCHITECTURE.md, "Evals").

Refusal is the positive class: precision is how often a refusal was right,
recall how many of the questions that should be refused were. Citation accuracy
counts a citation correct when its document and page are among the item's
sources; the document-level variant ignores the page, for comparison with v1.
"""

import math
from collections import Counter, defaultdict
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from evals.golden import Category, GoldenItem


class CitedPage(BaseModel):
    """Where one citation in an answer points: a document name and page."""

    model_config = ConfigDict(frozen=True)

    document: str
    page: int | None


class Result(BaseModel):
    """One golden item's outcome. Judge fields are None when not judged."""

    id: str
    category: Category
    expect: str
    refused: bool
    text: str
    citations: list[CitedPage]
    seconds: float
    tokens: dict[str, int]  # model name -> input + output tokens, the writer's and grader's
    judge_tokens: dict[str, int] = {}
    thread_id: str | None = None
    correct: bool | None = None
    faithful: bool | None = None
    judge_notes: str = ""
    error: str | None = None


class Summary(BaseModel):
    questions: int
    errors: int
    refusal_precision: float | None
    refusal_recall: float | None
    answered_rate: float | None  # answerable questions that got an answer
    citation_accuracy: float | None
    citation_accuracy_document: float | None
    correctness: float | None  # answerable questions judged correct; a refusal counts as wrong
    faithfulness: float | None  # answers judged faithful to their cited passages
    latency_p50: float | None
    latency_p95: float | None
    tokens: dict[str, int]
    judge_tokens: dict[str, int]
    by_category: dict[str, float | None]  # share of items handled right: correct answer or refusal


def _ratio(hits: int, total: int) -> float | None:
    return hits / total if total else None


def _percentile(values: Sequence[float], q: float) -> float | None:
    """Nearest-rank percentile."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def citations_correct(item: GoldenItem, result: Result) -> tuple[int, int, int]:
    """(page-level hits, document-level hits, citations) for one answer."""
    pages = {(s.document, p) for s in item.sources for p in s.pages}
    documents = {s.document for s in item.sources}
    page_hits = sum((c.document, c.page) in pages for c in result.citations)
    document_hits = sum(c.document in documents for c in result.citations)
    return page_hits, document_hits, len(result.citations)


def handled_right(result: Result) -> bool:
    """A refusal when one was expected, or an answer the judge passed."""
    if result.expect == "refuse":
        return result.refused
    return not result.refused and result.correct is True


def _all_judged(results: Sequence[Result]) -> bool:
    """Every answered, answerable result has a correctness verdict."""
    return all(r.expect == "refuse" or r.refused or r.correct is not None for r in results)


def summarize(items: Sequence[GoldenItem], results: Sequence[Result]) -> Summary:
    by_id = {item.id: item for item in items}
    ok = [r for r in results if r.error is None]
    should_refuse = [r for r in ok if r.expect == "refuse"]
    answerable = [r for r in ok if r.expect == "answer"]
    refused = [r for r in ok if r.refused]

    page_hits = document_hits = cited = 0
    for r in answerable:
        if not r.refused:
            p, d, n = citations_correct(by_id[r.id], r)
            page_hits, document_hits, cited = page_hits + p, document_hits + d, cited + n

    judged_faithful = [r for r in ok if r.faithful is not None]
    tokens: Counter[str] = Counter()
    judge_tokens: Counter[str] = Counter()
    for r in results:
        tokens.update(r.tokens)
        judge_tokens.update(r.judge_tokens)

    groups: defaultdict[str, list[Result]] = defaultdict(list)
    for r in ok:
        groups[r.category].append(r)

    return Summary(
        questions=len(results),
        errors=len(results) - len(ok),
        refusal_precision=_ratio(sum(r.expect == "refuse" for r in refused), len(refused)),
        refusal_recall=_ratio(sum(r.refused for r in should_refuse), len(should_refuse)),
        answered_rate=_ratio(sum(not r.refused for r in answerable), len(answerable)),
        citation_accuracy=_ratio(page_hits, cited),
        citation_accuracy_document=_ratio(document_hits, cited),
        correctness=_ratio(sum(handled_right(r) for r in answerable), len(answerable))
        if _all_judged(answerable)
        else None,
        faithfulness=_ratio(sum(r.faithful is True for r in judged_faithful), len(judged_faithful)),
        latency_p50=_percentile([r.seconds for r in ok], 0.5),
        latency_p95=_percentile([r.seconds for r in ok], 0.95),
        tokens=dict(tokens),
        judge_tokens=dict(judge_tokens),
        by_category={
            category: _ratio(sum(handled_right(r) for r in rs), len(rs))
            if _all_judged(rs)
            else None
            for category, rs in sorted(groups.items())
        },
    )
