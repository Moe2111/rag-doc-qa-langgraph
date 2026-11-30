"""Seed the read-only sample workspace with the eval corpus. SPENDS VOYAGE CREDIT
(about 70k tokens), writes to the live database and S3.

    uv run python scripts/seed_sample.py              # DOCQA_SAMPLE_WORKSPACE
    uv run python scripts/seed_sample.py --workspace <uuid>

Safe to re-run: an unchanged file is skipped by its content hash. The OWASP PDF
is 10.7 MB, so this builds the library with a larger limit than the API's 10 MB.
"""

import argparse
import uuid
from pathlib import Path

from docqa.domain import Upload, WorkspaceId
from docqa.settings import Settings
from docqa.wiring import build_core

CORPUS = Path(__file__).resolve().parents[2] / "evals" / "corpus"
SEED_MAX_BYTES = 20_000_000


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--workspace", type=uuid.UUID, default=None)
    args = parser.parse_args()

    settings = Settings()
    if settings.docqa_adapters != "live":
        parser.error("DOCQA_ADAPTERS is not 'live': this would seed a throwaway memory store")
    workspace = args.workspace or settings.docqa_sample_workspace
    if workspace is None:
        parser.error("set DOCQA_SAMPLE_WORKSPACE or pass --workspace")
    ws = WorkspaceId(str(workspace))

    library = build_core(settings, max_upload_bytes=SEED_MAX_BYTES).library
    for path in sorted(CORPUS.glob("*.pdf")):
        upload = Upload(name=path.name, content_type="application/pdf", data=path.read_bytes())
        info = library.add(ws, upload)
        print(f"{info.name}: {info.pages} pages, {info.chunks} chunks, id {info.document_id}")
    print(f"workspace {ws}: {len(library.list(ws))} documents")


if __name__ == "__main__":
    main()
