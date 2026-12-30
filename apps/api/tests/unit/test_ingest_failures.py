"""Failure and concurrency behavior of the ingest pipeline and upload route.

Uses fakes for the parser, embedder and vector store, so no model is needed.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from leasora_api.core.config import get_settings
from leasora_api.core.exceptions import IngestError, IngestUnavailableError, ParseError
from leasora_api.services.ingest.pdf_parser import PDFParser
from leasora_api.services.ingest.pipeline import IngestPipeline
from leasora_api.services.retrieval.bm25_index import BM25Cache
from leasora_api.services.retrieval.query_cache import QueryCache
from leasora_api.services.retrieval.semantic_cache import SemanticCache
from leasora_api.services.retrieval.vector_store import ChromaStore

SECRET_DETAIL = "/srv/models/token at https://internal.example"


class FakeParser:
    def parse(self, pdf_path: str) -> list[tuple[int, str]]:
        return [(1, "Rent is due on the first."), (2, "No pets are allowed.")]


class FakeEmbedder:
    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]


class FakeStore:
    def __init__(self) -> None:
        self.rows: dict[str, str] = {}

    async def add(self, ids: list[str], documents: list[str], **_: Any) -> None:
        self.rows.update(zip(ids, documents, strict=True))

    async def get_by_lease(self, lease_id: str) -> list[dict[str, Any]]:
        return [{"id": key} for key in self.rows if key.startswith(f"{lease_id}::")]

    async def delete_by_lease(self, lease_id: str) -> None:
        self.rows = {k: v for k, v in self.rows.items() if not k.startswith(f"{lease_id}::")}


def make_pipeline(**overrides: Any) -> IngestPipeline:
    return IngestPipeline(
        pdf_parser_=overrides.get("parser", FakeParser()),
        embedder_=overrides.get("embedder", FakeEmbedder()),
        vector_store=overrides.get("store", FakeStore()),
        query_cache_=QueryCache(),
        semantic_cache_=SemanticCache(),
        bm25_cache_=BM25Cache(),
    )


async def test_parsing_does_not_block_other_requests() -> None:
    """The parser waits for work that only the event loop can do."""
    loop_ran = threading.Event()

    class WaitingParser(FakeParser):
        saw_loop_run = False

        def parse(self, pdf_path: str) -> list[tuple[int, str]]:
            WaitingParser.saw_loop_run = loop_ran.wait(timeout=2)
            return super().parse(pdf_path)

    async def other_request() -> None:
        loop_ran.set()

    await asyncio.gather(
        make_pipeline(parser=WaitingParser()).ingest("a.pdf", lease_id="lease_1"),
        other_request(),
    )
    assert WaitingParser.saw_loop_run


async def test_embedding_outage_is_not_blamed_on_the_file() -> None:
    class BrokenEmbedder(FakeEmbedder):
        async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
            raise OSError(SECRET_DETAIL)

    with pytest.raises(IngestUnavailableError) as caught:
        await make_pipeline(embedder=BrokenEmbedder()).ingest("a.pdf", lease_id="lease_1")
    assert SECRET_DETAIL not in caught.value.message


async def test_storage_failure_leaves_no_partial_chunks() -> None:
    class HalfBrokenStore(FakeStore):
        async def add(self, ids: list[str], documents: list[str], **_: Any) -> None:
            self.rows[ids[0]] = documents[0]
            raise RuntimeError("disk full")

    store = HalfBrokenStore()
    with pytest.raises(IngestUnavailableError):
        await make_pipeline(store=store).ingest("a.pdf", lease_id="lease_1")
    assert store.rows == {}


async def test_long_document_is_stored_in_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ChromaStore(persist_dir=str(tmp_path / "chroma"), collection_name="batches")
    collection = store._ensure_collection()
    real_add = collection.add

    def add_with_limit(**kwargs: Any) -> None:
        assert len(kwargs["ids"]) <= 2, "Chroma rejects batches over its limit"
        real_add(**kwargs)

    monkeypatch.setattr(collection, "add", add_with_limit)
    monkeypatch.setattr(store._client, "get_max_batch_size", lambda: 2)
    count = 5
    await store.add(
        ids=[f"lease_1::{i}" for i in range(count)],
        embeddings=[[1.0, float(i)] for i in range(count)],
        documents=[f"clause {i}" for i in range(count)],
        metadatas=[{"lease_id": "lease_1", "page": i} for i in range(count)],
    )
    chunks = await store.get_by_lease("lease_1")
    assert {(c["text"], c["metadata"]["page"]) for c in chunks} == {
        (f"clause {i}", i) for i in range(count)
    }


@pytest.mark.parametrize(
    ("cause", "message"),
    [("password", "password-protected"), ("broken", "damaged")],
)
def test_unreadable_pdf_gets_a_useful_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: str, message: str
) -> None:
    import pdfplumber
    from pdfminer.pdfdocument import PDFPasswordIncorrect
    from pdfplumber.utils.exceptions import PdfminerException

    def fail(_path: Path) -> None:
        raise PdfminerException(
            PDFPasswordIncorrect() if cause == "password" else ValueError(SECRET_DETAIL)
        )

    monkeypatch.setattr(pdfplumber, "open", fail)
    pdf = tmp_path / "lease.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    with pytest.raises(ParseError, match=message) as caught:
        PDFParser().parse(str(pdf))
    assert SECRET_DETAIL not in caught.value.message


class TestUploadRoute:
    @pytest.fixture
    def store(self, app: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeStore:
        store = FakeStore()
        monkeypatch.setattr(get_settings(), "upload_dir", str(tmp_path / "uploads"))
        monkeypatch.setattr(
            "leasora_api.http.routes.upload.pipeline", make_pipeline(store=store)
        )
        monkeypatch.setattr("leasora_api.services.ingest.retention.chroma", store)
        return store

    def post(self, app: Any) -> Any:
        return TestClient(app, raise_server_exceptions=False).post(
            "/upload",
            files={"file": ("lease.pdf", b"%PDF-1.4 test", "application/pdf")},
            data={"name": "My Lease"},
        )

    def test_failed_record_write_removes_the_lease_text(
        self, app: Any, store: FakeStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """No record means no way to list, delete or expire the lease."""

        class BrokenLeaseStore:
            def add(self, **_: Any) -> None:
                raise OSError("disk full")

        monkeypatch.setattr("leasora_api.http.routes.upload.lease_store", BrokenLeaseStore())
        assert self.post(app).status_code == 500
        assert store.rows == {}
        assert list((tmp_path / "uploads").iterdir()) == []

    def test_embedding_outage_returns_503(
        self, app: Any, store: FakeStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        class BrokenEmbedder(FakeEmbedder):
            async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
                raise OSError(SECRET_DETAIL)

        monkeypatch.setattr(
            "leasora_api.http.routes.upload.pipeline",
            make_pipeline(store=store, embedder=BrokenEmbedder()),
        )
        response = self.post(app)
        assert response.status_code == 503
        assert SECRET_DETAIL not in response.text
        assert list((tmp_path / "uploads").iterdir()) == []

    def test_unusable_file_is_still_a_400(
        self, app: Any, store: FakeStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class ScannedParser(FakeParser):
            def parse(self, pdf_path: str) -> list[tuple[int, str]]:
                raise ParseError("This PDF appears to be scanned.")

        monkeypatch.setattr(
            "leasora_api.http.routes.upload.pipeline",
            make_pipeline(store=store, parser=ScannedParser()),
        )
        response = self.post(app)
        assert response.status_code == 400
        assert "scanned" in response.json()["detail"]
        assert response.json()["error_code"] == IngestError.__name__
