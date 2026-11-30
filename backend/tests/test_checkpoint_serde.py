"""Checkpoints revive our state types from an explicit allowlist (wiring.CHECKPOINT_TYPES),
not from LangGraph's permissive default, which it will lock down in a future release."""

import logging

import pytest
from pydantic import BaseModel

from docqa.domain import Answer, AskRequest, Citation, DocumentId, Upload, WorkspaceId
from docqa.settings import Settings
from docqa.wiring import build_core, checkpoint_serde

WS = WorkspaceId("00000000-0000-4000-8000-000000000002")
TEXT = "The lighthouse keeper logged every storm. " * 40


class NotOurs(BaseModel):
    x: int


def test_a_follow_up_revives_the_checkpoint_without_unregistered_types(
    caplog: pytest.LogCaptureFixture,
) -> None:
    core = build_core(Settings.model_validate({"docqa_adapters": "memory"}))
    core.library.add(WS, Upload(name="a.txt", content_type="text/plain", data=TEXT.encode()))
    first = core.answerer.ask(AskRequest(workspace=WS, question="What did the keeper log?"))
    assert not first.refused  # the turn stores passages, a grade and an answer

    with caplog.at_level(logging.WARNING):
        core.answerer.ask(AskRequest(workspace=WS, question="And then?", thread_id=first.thread_id))

    assert not [r for r in caplog.records if "unregistered type" in r.getMessage()]


def test_listed_types_round_trip_and_unlisted_ones_are_not_revived() -> None:
    serde = checkpoint_serde()
    answer = Answer(
        thread_id="t",
        text="Storms [1].",
        refused=False,
        citations=[Citation(n=1, document_id=DocumentId("d"), name="a.txt", page=1, snippet="s")],
    )

    assert serde.loads_typed(serde.dumps_typed(answer)) == answer
    assert not isinstance(serde.loads_typed(serde.dumps_typed(NotOurs(x=1))), NotOurs)
