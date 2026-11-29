"""OfflineModels: a Models adapter with no network, for DOCQA_ADAPTERS=memory.

It lets the API run end to end without keys. It is not a test double: tests
script each role instead (tests/fakes.py). Its answers quote the best passage,
so they always carry a valid [1] citation when the search found anything.
"""

from collections.abc import Sequence

from langchain_core.messages import AnyMessage

from docqa.answering.citations import NO_ANSWER
from docqa.answering.models import Grade
from docqa.domain import Passage

_QUOTE_CHARS = 200


class OfflineModels:
    def contextualize(self, history: Sequence[AnyMessage], question: str) -> str:
        return question

    def grade(self, question: str, passages: Sequence[Passage]) -> Grade:
        relevant = list(range(1, len(passages) + 1))
        return Grade(sufficient=bool(relevant), relevant=relevant)

    def rewrite(self, question: str, search_query: str) -> str:
        return search_query

    def write(self, question: str, passages: Sequence[Passage]) -> str:
        if not passages:
            return NO_ANSWER
        quote = " ".join(passages[0].text.split())[:_QUOTE_CHARS]
        return f"Offline mode, no model was called. The closest passage says: {quote} [1]"
