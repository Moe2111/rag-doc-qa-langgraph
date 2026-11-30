"""LLM judges: correctness against the reference, faithfulness against the cited
passages (the full passages, not the 200-character display snippets)."""

from collections.abc import Sequence
from html import escape

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field

CORRECTNESS = """You grade answers from a document Q&A system against a reference answer.

PASS when the answer states the reference's key facts and contradicts none of them. Extra
correct detail, different wording and a different order are fine. FAIL when a key fact is
missing or wrong, or the answer hedges instead of answering.

Give a one-sentence reason, then the verdict."""

FAITHFULNESS = """You check whether an answer from a document Q&A system is supported by the
passages it cites. Marker [n] in the answer refers to passage n. Each passage carries the
name of its document and its page, and the answer may name them.

PASS when every factual claim in the answer is supported by the passage its marker points to
(or, for unmarked connective sentences, by the cited passages together). FAIL when any claim
goes beyond the passages, even if it is true in the real world, or a marker points to a
passage that does not support its sentence.

Give a one-sentence reason, then the verdict."""


DECLINED = """You read answers from a document Q&A system that is told to say it doesn't know
when its documents lack the answer.

PASS when the answer declines to give what the question asks for, saying or implying the
documents don't contain it, even if it adds related material or explains what the documents
do cover. FAIL when it answers the core of the question, even partially or with hedges.

Give a one-sentence reason, then the verdict."""


class Verdict(BaseModel):
    reason: str = Field(description="One sentence")
    passed: bool


class CitedPassage(BaseModel):
    """What the writer saw for marker [n]: the full passage with its document and page."""

    model_config = ConfigDict(frozen=True)

    n: int
    document: str
    page: int | None
    text: str


def correctness_input(question: str, reference: str, answer: str, previous: str | None) -> str:
    context = f"Previous question in the conversation: {previous}\n\n" if previous else ""
    return f"{context}Question: {question}\n\nReference answer: {reference}\n\nAnswer: {answer}"


def faithfulness_input(answer: str, passages: Sequence[CitedPassage]) -> str:
    """The passages in the form the writer received them (prompts.passages_block)."""
    items = [
        f'<passage n="{p.n}" document="{escape(p.document)}" page="{p.page or ""}">\n'
        f"{escape(p.text, quote=False)}\n</passage>"
        for p in passages
    ]
    return "<passages>\n" + "\n".join(items) + f"\n</passages>\n\nAnswer: {answer}"


class Judge:
    def __init__(self, model: BaseChatModel) -> None:
        self._model = model.with_structured_output(Verdict, method="json_schema", include_raw=True)

    def _verdict(self, system: str, user: str) -> Verdict | None:
        """None when the judge gave no parseable verdict: not the system's failure."""
        result = self._model.invoke([SystemMessage(system), HumanMessage(user)])
        parsed = result.get("parsed") if isinstance(result, dict) else None
        return parsed if isinstance(parsed, Verdict) else None

    def correct(
        self, question: str, reference: str, answer: str, previous: str | None
    ) -> Verdict | None:
        return self._verdict(CORRECTNESS, correctness_input(question, reference, answer, previous))

    def declined(self, question: str, answer: str) -> Verdict | None:
        """For free-text refusals (the v1 baseline): did the answer decline?"""
        return self._verdict(DECLINED, f"Question: {question}\n\nAnswer: {answer}")

    def faithful(self, answer: str, passages: Sequence[CitedPassage]) -> Verdict | None:
        return self._verdict(FAITHFULNESS, faithfulness_input(answer, passages))
