"""LLM judges: correctness against the reference, faithfulness against the cited
passages (the full passages, not the 200-character display snippets)."""

from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

CORRECTNESS = """You grade answers from a document Q&A system against a reference answer.

PASS when the answer states the reference's key facts and contradicts none of them. Extra
correct detail, different wording and a different order are fine. FAIL when a key fact is
missing or wrong, or the answer hedges instead of answering.

Give a one-sentence reason, then the verdict."""

FAITHFULNESS = """You check whether an answer from a document Q&A system is supported by the
passages it cites. Marker [n] in the answer refers to passage n.

PASS when every factual claim in the answer is supported by the passage its marker points to
(or, for unmarked connective sentences, by the cited passages together). FAIL when any claim
goes beyond the passages, even if it is true in the real world, or a marker points to a
passage that does not support its sentence.

Give a one-sentence reason, then the verdict."""


class Verdict(BaseModel):
    reason: str = Field(description="One sentence")
    passed: bool


def correctness_input(question: str, reference: str, answer: str, previous: str | None) -> str:
    context = f"Previous question in the conversation: {previous}\n\n" if previous else ""
    return f"{context}Question: {question}\n\nReference answer: {reference}\n\nAnswer: {answer}"


def faithfulness_input(answer: str, passages: Sequence[tuple[int, str]]) -> str:
    numbered = "\n\n".join(f"[{n}] {text}" for n, text in passages)
    return f"Passages:\n\n{numbered}\n\nAnswer: {answer}"


class Judge:
    def __init__(self, model: BaseChatModel) -> None:
        self._model = model.with_structured_output(Verdict, method="json_schema", include_raw=True)

    def _verdict(self, system: str, user: str) -> Verdict:
        result = self._model.invoke([SystemMessage(system), HumanMessage(user)])
        parsed = result.get("parsed") if isinstance(result, dict) else None
        if isinstance(parsed, Verdict):
            return parsed
        return Verdict(reason="the judge returned no parseable verdict", passed=False)

    def correct(self, question: str, reference: str, answer: str, previous: str | None) -> Verdict:
        return self._verdict(CORRECTNESS, correctness_input(question, reference, answer, previous))

    def faithful(self, answer: str, passages: Sequence[tuple[int, str]]) -> Verdict:
        return self._verdict(FAITHFULNESS, faithfulness_input(answer, passages))
