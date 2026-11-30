"""Checkpoints revive our state types from an explicit allowlist (wiring.CHECKPOINT_TYPES),
not from LangGraph's permissive default, which it will lock down in a future release."""

from collections.abc import Iterator
from typing import Any, get_args, get_type_hints

from langgraph.checkpoint.serde.event_hooks import SerdeEvent, register_serde_event_listener
from pydantic import BaseModel

from docqa.answering import Grade
from docqa.answering.graph import AnswerState
from docqa.domain import Answer, AskRequest, Citation, DocumentId, Passage, Upload, WorkspaceId
from docqa.settings import Settings
from docqa.wiring import CHECKPOINT_TYPES, build_core, checkpoint_serde

WS = WorkspaceId("00000000-0000-4000-8000-000000000002")
TEXT = "The lighthouse keeper logged every storm. " * 40


class NotOurs(BaseModel):
    x: int


def _models_in(annotation: Any) -> Iterator[type[BaseModel]]:
    """Our Pydantic classes anywhere inside a type annotation."""
    if (
        isinstance(annotation, type)
        and issubclass(annotation, BaseModel)
        and annotation.__module__.startswith("docqa.")
    ):
        yield annotation
    for arg in get_args(annotation):
        yield from _models_in(arg)


def test_every_model_in_the_answer_state_is_on_the_allowlist() -> None:
    hints = get_type_hints(AnswerState, include_extras=True)

    in_state = {model for hint in hints.values() for model in _models_in(hint)}

    assert in_state == set(CHECKPOINT_TYPES)


def test_each_listed_type_round_trips_as_itself() -> None:
    serde = checkpoint_serde()
    values: list[BaseModel] = [
        Answer(
            thread_id="t",
            text="Storms [1].",
            refused=False,
            citations=[Citation(n=1, document_id=DocumentId("d"), name="a", page=1, snippet="s")],
        ),
        Grade(sufficient=True, relevant=[1]),
        Passage(document_id=DocumentId("d"), name="a", page=1, text="t", score=0.5),
    ]

    revived = [serde.loads_typed(serde.dumps_typed(v)) for v in values]

    assert revived == values
    assert [type(r) for r in revived] == [type(v) for v in values]


def test_an_unlisted_type_is_not_revived() -> None:
    serde = checkpoint_serde()

    revived = serde.loads_typed(serde.dumps_typed(NotOurs(x=1)))

    assert not isinstance(revived, NotOurs)


def test_a_follow_up_revives_its_checkpoint_without_serde_events() -> None:
    core = build_core(Settings.model_validate({"docqa_adapters": "memory"}))
    core.library.add(WS, Upload(name="a.txt", content_type="text/plain", data=TEXT.encode()))
    first = core.answerer.ask(AskRequest(workspace=WS, question="What did the keeper log?"))
    assert not first.refused  # the turn stores passages, a grade and an answer
    events: list[SerdeEvent] = []
    unregister = register_serde_event_listener(events.append)  # no dedup, unlike the logs

    try:
        core.answerer.ask(AskRequest(workspace=WS, question="And then?", thread_id=first.thread_id))
    finally:
        unregister()

    assert [e for e in events if e["module"].startswith("docqa")] == []
