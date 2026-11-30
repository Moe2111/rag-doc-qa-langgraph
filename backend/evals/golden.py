"""The golden set: evals/golden.jsonl at the repo root, one question per line."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

GOLDEN_PATH = Path(__file__).resolve().parents[2] / "evals" / "golden.jsonl"

Category = Literal[
    "single", "multi", "unanswerable_known", "unanswerable_obscure", "follow_up", "filtered"
]


class Source(BaseModel):
    """Pages are 1-based PDF page indexes, the numbering the loader stores."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document: str
    pages: list[int]


class GoldenItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    category: Category
    question: str
    documents: list[str] | None  # file names; None searches the whole workspace
    after: str | None  # id of an earlier item whose thread this question continues
    expect: Literal["answer", "refuse"]
    reference: str
    sources: list[Source]


def load_golden(path: Path = GOLDEN_PATH) -> list[GoldenItem]:
    """Raises ValueError for a duplicate id, an `after` that is not an earlier
    item, or `sources` that disagree with `expect`."""
    items: list[GoldenItem] = []
    seen: set[str] = set()
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        item = GoldenItem.model_validate_json(line)
        if item.id in seen:
            raise ValueError(f"line {line_number}: duplicate id {item.id}")
        if item.after is not None and item.after not in seen:
            raise ValueError(f"line {line_number}: after={item.after} is not an earlier item")
        if (item.expect == "refuse") != (not item.sources):
            raise ValueError(f"line {line_number}: answerable items need sources, refusals none")
        seen.add(item.id)
        items.append(item)
    return items
