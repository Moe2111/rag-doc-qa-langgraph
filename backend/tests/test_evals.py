"""The free parts of the evals: the golden set, scoring, and the runner with
memory adapters (no network, no judge)."""

from pathlib import Path

import pytest

from docqa.domain import AskRequest, Upload, WorkspaceId
from docqa.settings import Settings
from docqa.wiring import Core, build_core
from evals.golden import GoldenItem, Source, load_golden
from evals.run import full_passage, run_items
from evals.scoring import CitedSource, Result, citations_correct, summarize

WS = WorkspaceId("00000000-0000-4000-8000-000000000001")
LONG_TEXT = "The lighthouse keeper logged every storm. " * 40


def memory_core() -> Core:
    return build_core(Settings.model_validate({"docqa_adapters": "memory"}))


def item(id: str, expect: str = "answer", **fields: object) -> GoldenItem:
    sources = [] if expect == "refuse" else [Source(document="a.txt", pages=[1])]
    values: dict[str, object] = {
        "id": id, "category": "single", "question": "What did the keeper log?",
        "documents": None, "after": None, "expect": expect, "reference": "Storms.",
        "sources": sources,
    }  # fmt: skip
    return GoldenItem.model_validate(values | fields)


def result(id: str, expect: str, *, refused: bool, **fields: object) -> Result:
    values: dict[str, object] = {
        "id": id, "category": "single", "expect": expect, "refused": refused,
        "text": "", "citations": [], "seconds": 1.0, "tokens": {},
    }  # fmt: skip
    return Result.model_validate(values | fields)


def test_golden_set_loads_with_every_category() -> None:
    items = load_golden()

    assert len(items) == 40
    assert {i.category for i in items} == {
        "single", "multi", "unanswerable_known", "unanswerable_obscure", "follow_up", "filtered"
    }  # fmt: skip


def test_golden_set_rejects_a_follow_up_before_its_parent(tmp_path: Path) -> None:
    path = tmp_path / "golden.jsonl"
    path.write_text(item("b", after="a").model_dump_json() + "\n" + item("a").model_dump_json())

    with pytest.raises(ValueError, match="not an earlier item"):
        load_golden(path)


def test_refusal_precision_and_recall_treat_refusal_as_positive() -> None:
    items = [item("r1", "refuse"), item("r2", "refuse"), item("a1"), item("a2")]
    results = [
        result("r1", "refuse", refused=True),
        result("r2", "refuse", refused=False),  # missed refusal
        result("a1", "answer", refused=True),  # false refusal
        result("a2", "answer", refused=False, correct=True),
    ]

    summary = summarize(items, results)

    assert summary.refusal_precision == 0.5
    assert summary.refusal_recall == 0.5
    assert summary.answered_rate == 0.5


def test_a_refused_answerable_question_counts_as_incorrect() -> None:
    items = [item("a1"), item("a2")]
    results = [
        result("a1", "answer", refused=True),
        result("a2", "answer", refused=False, correct=True),
    ]

    assert summarize(items, results).correctness == 0.5


def test_citation_on_the_right_file_but_wrong_page_counts_only_at_file_level() -> None:
    cited = [CitedSource(document="a.txt", page=1), CitedSource(document="a.txt", page=9)]

    hits = citations_correct(item("a1"), result("a1", "answer", refused=False, citations=cited))

    assert hits == (1, 2, 2)


def test_errored_questions_are_left_out_of_the_metrics() -> None:
    items = [item("a1"), item("a2")]
    results = [
        result("a1", "answer", refused=False, correct=True),
        result("a2", "answer", refused=False, error="APIError: boom"),
    ]

    summary = summarize(items, results)

    assert (summary.errors, summary.correctness) == (1, 1.0)


def test_runner_answers_follow_ups_in_their_parents_thread() -> None:
    core = memory_core()
    core.library.add(WS, Upload(name="a.txt", content_type="text/plain", data=LONG_TEXT.encode()))

    results = run_items(core, WS, [item("q1"), item("q2", after="q1")], None, run_id="t")

    assert [r.error for r in results] == [None, None]
    assert results[1].citations[0].document == "a.txt"


def test_runner_will_not_start_when_the_workspace_lacks_a_golden_document() -> None:
    with pytest.raises(ValueError, match=r"lacks a\.txt"):
        run_items(memory_core(), WS, [item("q1")], None, run_id="t")


def test_full_passage_recovers_the_whole_cited_chunk_from_its_snippet() -> None:
    core = memory_core()
    core.library.add(WS, Upload(name="a.txt", content_type="text/plain", data=LONG_TEXT.encode()))
    answer = core.answerer.ask(AskRequest(workspace=WS, question="What did the keeper log?"))
    citation = answer.citations[0]

    text = full_passage(core.corpus, WS, citation)

    assert len(text) > len(citation.snippet)
    assert text.startswith(citation.snippet)
