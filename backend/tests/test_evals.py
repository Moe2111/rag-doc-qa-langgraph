"""The free parts of the evals: the golden set, scoring, and the runner with
memory adapters (no network, no judge)."""

from pathlib import Path

import pytest

from docqa.domain import AskRequest, Upload, WorkspaceId
from docqa.settings import Settings
from docqa.wiring import Core, build_core
from evals.golden import GoldenItem, Source, load_golden
from evals.judges import CitedPassage, Judge, Verdict
from evals.run import full_passage, run_items, select
from evals.scoring import CitedPage, Result, citations_correct, summarize
from evals.v1 import cited_documents, is_refusal, judge_result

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


def test_unjudged_answers_leave_correctness_and_categories_unscored() -> None:
    items = [item("a1"), item("r1", "refuse")]
    results = [
        result("a1", "answer", refused=False),
        result("r1", "refuse", refused=True, category="unanswerable_known"),
    ]

    summary = summarize(items, results)

    assert summary.correctness is None
    assert summary.by_category == {"single": None, "unanswerable_known": 1.0}


def test_citation_on_the_right_document_but_wrong_page_counts_only_at_document_level() -> None:
    cited = [CitedPage(document="a.txt", page=1), CitedPage(document="a.txt", page=9)]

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
    assert results[1].thread_id is not None
    assert results[1].thread_id == results[0].thread_id
    assert results[1].citations[0].document == "a.txt"


def test_runner_will_not_start_when_the_workspace_lacks_a_golden_document() -> None:
    with pytest.raises(ValueError, match=r"lacks a\.txt"):
        run_items(memory_core(), WS, [item("q1")], None, run_id="t")


class FailingJudge(Judge):
    """Raises on correctness and gives no verdict on faithfulness."""

    def __init__(self) -> None:
        pass

    def correct(
        self, question: str, reference: str, answer: str, previous: str | None
    ) -> Verdict | None:
        raise RuntimeError("overloaded")

    def faithful(self, answer: str, passages: object) -> Verdict | None:
        return None


def test_a_judge_failure_keeps_the_answer_and_leaves_the_verdict_unset() -> None:
    core = memory_core()
    core.library.add(WS, Upload(name="a.txt", content_type="text/plain", data=LONG_TEXT.encode()))

    [r] = run_items(core, WS, [item("q1")], FailingJudge(), run_id="t")

    assert (r.error, r.refused, r.correct, r.faithful) == (None, False, None, None)
    assert r.citations
    assert "judge error: RuntimeError: overloaded" in r.judge_notes


def test_select_rejects_unknown_ids_and_pulls_in_parents() -> None:
    items = [item("q1"), item("q2", after="q1"), item("q3")]

    assert [i.id for i in select(items, ["q2"])] == ["q1", "q2"]
    with pytest.raises(ValueError, match="unknown golden ids: q9"):
        select(items, ["q2", "q9"])


def test_full_passage_recovers_the_whole_cited_chunk_from_its_snippet() -> None:
    core = memory_core()
    core.library.add(WS, Upload(name="a.txt", content_type="text/plain", data=LONG_TEXT.encode()))
    answer = core.answerer.ask(AskRequest(workspace=WS, question="What did the keeper log?"))
    citation = answer.citations[0]

    passage = full_passage(core.corpus, WS, citation)

    assert isinstance(passage, CitedPassage)
    assert (passage.n, passage.document, passage.page) == (citation.n, "a.txt", citation.page)
    assert len(passage.text) > len(citation.snippet)
    assert passage.text.startswith(citation.snippet)


def test_v1_refusal_is_the_opening_sentence_or_a_short_answer_containing_it() -> None:
    assert is_refusal("I don\N{RIGHT SINGLE QUOTATION MARK}t know based on the documents provided.")
    assert is_refusal("The context is silent. I do not know based on the documents provided.")
    long_partial = "Tiers describe rigor. " * 30 + "I don't know based on the documents provided."
    assert not is_refusal(long_partial)


def test_v1_citations_are_the_corpus_documents_the_answer_names() -> None:
    names = {"a.pdf", "b.pdf", "c.pdf"}

    cited = cited_documents("Per b.pdf and a.pdf (also b.pdf).", names)

    assert cited == [CitedPage(document="b.pdf", page=None), CitedPage(document="a.pdf", page=None)]


def test_v1_citations_count_unknown_source_tags_as_documents() -> None:
    cited = cited_documents("Yes (source: a.pdf). Also (source: unknown, x.txt).", {"a.pdf"})

    assert [c.document for c in cited] == ["a.pdf", "unknown", "x.txt"]


class SilentJudge(Judge):
    """Gives no verdict on anything."""

    def __init__(self) -> None:
        pass

    def declined(self, question: str, answer: str) -> Verdict | None:
        return None


def test_v1_answer_without_a_refusal_verdict_is_an_error_not_an_answer() -> None:
    golden = item("r1", "refuse")
    phrase = result("r1", "refuse", refused=False, text="Article 17 is the right to erasure.")

    judged = judge_result(SilentJudge(), golden, {"r1": golden}, phrase, {"a.txt"})

    assert judged.error == "refusal not judged: no parseable verdict"
