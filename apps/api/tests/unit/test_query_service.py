"""Unit tests for ``RAGQueryService`` with fake retrieval and a fake LLM.

``tests/integration/test_ask.py`` covers the same service with the real
embedding model. These need no model download, so they can cover timing and
failure paths precisely.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from leasora_api.core.config import get_settings
from leasora_api.core.constants import REFUSAL_MESSAGE
from leasora_api.core.exceptions import RetrievalError, status_code_for
from leasora_api.services.rag.query_service import (
    STRUCTURED_OUTPUT_FALLBACK_MESSAGE,
    RAGQueryService,
)
from leasora_api.services.retrieval.bm25_index import BM25Cache
from leasora_api.services.retrieval.query_cache import QueryCache
from leasora_api.services.retrieval.semantic_cache import SemanticCache
from leasora_api.services.retrieval.vector_store import RetrievalResult

LEASE_ID = "lease_1"
RENT_TEXT = "Rent is due on the first day of each month. Late payments incur a 5% penalty."
QUESTION = "When is rent due?"


class FakeEmbedder:
    async def aembed_query(self, text: str) -> list[float]:
        return [1.0, 0.0]


class FakeStore:
    def __init__(self, texts: list[str], distance: float = 0.2) -> None:
        self.distance = distance
        self.chunks = [
            RetrievalResult(
                id=f"{LEASE_ID}::{i}",
                text=text,
                metadata={
                    "source": "lease_1.pdf",
                    "page": i + 1,
                    "clause_type": "rental_term",
                    "lease_id": LEASE_ID,
                },
                distance=distance,
            )
            for i, text in enumerate(texts)
        ]

    async def query(self, embedding: Any, top_k: int = 5, where: Any = None) -> list[RetrievalResult]:
        return self.chunks[:top_k]

    async def get_by_lease(self, lease_id: str) -> list[RetrievalResult]:
        return list(self.chunks)

    async def delete_by_lease(self, lease_id: str) -> None:
        self.chunks = []


class FakeLLM:
    """Returns queued outputs in order; repeats the last one."""

    model = "fake-model"

    def __init__(self, *outputs: dict[str, Any], on_call: Any = None) -> None:
        self.outputs = list(outputs)
        self.prompts: list[str] = []
        self.on_call = on_call

    def complete_structured(
        self, prompt: str, temperature: float = 0.3, timeout: float | None = None
    ) -> tuple[dict[str, Any], dict[str, int]]:
        self.prompts.append(prompt)
        if self.on_call:
            self.on_call()
        output = self.outputs.pop(0) if len(self.outputs) > 1 else self.outputs[0]
        return output, {}


def good_answer(**overrides: Any) -> dict[str, Any]:
    return {
        "answer": "Rent is due on the 1st.",
        "quote": "Rent is due on the first day of each month.",
        "signal": "standard",
        **overrides,
    }


def make_service(llm: FakeLLM, texts: list[str] | None = None, **kwargs: Any) -> RAGQueryService:
    return RAGQueryService(
        llm_client=llm,  # type: ignore[arg-type]
        embedder_=FakeEmbedder(),  # type: ignore[arg-type]
        vector_store=FakeStore(texts or [RENT_TEXT]),  # type: ignore[arg-type]
        query_cache_=kwargs.get("query_cache", QueryCache()),
        semantic_cache_=kwargs.get("semantic_cache", SemanticCache()),
        bm25_cache_=kwargs.get("bm25_cache", BM25Cache()),
    )


class TestAnswerCaching:
    async def test_malformed_model_output_is_retried_not_cached(self) -> None:
        llm = FakeLLM({"answer": "missing fields"}, good_answer())
        service = make_service(llm)

        first = await service.answer_question(LEASE_ID, QUESTION)
        second = await service.answer_question(LEASE_ID, QUESTION)

        assert first.answer == STRUCTURED_OUTPUT_FALLBACK_MESSAGE
        assert second.answer == "Rent is due on the 1st."

    async def test_guard_outage_is_not_cached_but_a_real_rejection_is(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(get_settings(), "answer_guard_enabled", True)
        guard = "leasora_api.services.rag.query_service.check_answer_grounded"

        llm = FakeLLM(good_answer())
        service = make_service(llm)
        with patch(guard, return_value=(False, ["judge_unavailable"])):
            assert (await service.answer_question(LEASE_ID, QUESTION)).answer == REFUSAL_MESSAGE
        with patch(guard, return_value=(True, [])):
            assert (await service.answer_question(LEASE_ID, QUESTION)).answer != REFUSAL_MESSAGE

        llm = FakeLLM(good_answer())
        service = make_service(llm)
        with patch(guard, return_value=(False, ["made-up claim"])):
            await service.answer_question(LEASE_ID, QUESTION)
            await service.answer_question(LEASE_ID, QUESTION)
        assert len(llm.prompts) == 1

    @pytest.mark.parametrize("semantic", [False, True])
    async def test_answer_in_flight_during_delete_is_not_served_afterwards(
        self, monkeypatch: pytest.MonkeyPatch, semantic: bool
    ) -> None:
        """Deleting a lease while its question is running must not leave the answer behind."""
        monkeypatch.setattr(get_settings(), "semantic_cache_enabled", semantic)
        query_cache, semantic_cache = QueryCache(), SemanticCache()

        def delete_lease_midway() -> None:
            query_cache.evict_lease(LEASE_ID)
            semantic_cache.evict_lease(LEASE_ID)

        llm = FakeLLM(good_answer(), on_call=delete_lease_midway)
        service = make_service(llm, query_cache=query_cache, semantic_cache=semantic_cache)

        await service.answer_question(LEASE_ID, QUESTION)
        service._vector_store.chunks = []  # type: ignore[attr-defined]
        after_delete = await service.answer_question(LEASE_ID, QUESTION)

        assert after_delete.answer == REFUSAL_MESSAGE
        assert after_delete.sources == []

    async def test_index_built_during_delete_is_not_kept(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(get_settings(), "hybrid_enabled", True)
        bm25_cache = BM25Cache()
        service = make_service(FakeLLM(good_answer()), bm25_cache=bm25_cache)
        load_chunks = service._vector_store.get_by_lease

        async def load_then_delete(lease_id: str) -> list[RetrievalResult]:
            chunks = await load_chunks(lease_id)
            bm25_cache.evict_lease(lease_id)
            return chunks

        monkeypatch.setattr(service._vector_store, "get_by_lease", load_then_delete)
        await service.answer_question(LEASE_ID, QUESTION)

        assert bm25_cache.get(LEASE_ID) is None


class TestQuoteVerification:
    """``quote`` is shown to the user as verbatim lease text, so it must be that."""

    @pytest.mark.parametrize(
        "quote",
        [
            "Rent is due on the first day of each month.",
            "rent is due on the  first day\nof each month",
            "\u201cRent is due on the first day of each month.\u201d",
            "Rent is due ... Late payments incur a 5% penalty.",
        ],
    )
    async def test_real_quote_is_kept(self, quote: str) -> None:
        service = make_service(FakeLLM(good_answer(quote=quote)))
        response = await service.answer_question(LEASE_ID, QUESTION)
        assert response.quote == quote

    @pytest.mark.parametrize(
        "quote",
        [
            "Rent is due on the fifteenth day of each month.",
            "Late payments incur a 5% penalty. ... Rent is due",  # out of order
            "",
            "...",
        ],
    )
    async def test_quote_missing_from_the_lease_is_dropped(self, quote: str) -> None:
        service = make_service(FakeLLM(good_answer(quote=quote)))
        response = await service.answer_question(LEASE_ID, QUESTION)
        assert response.quote is None
        assert response.answer == "Rent is due on the 1st."

    async def test_quote_must_come_from_one_clause(self) -> None:
        llm = FakeLLM(good_answer(quote="Pets are not allowed ... after midnight."))
        service = make_service(llm, texts=["Pets are not allowed.", "No noise after midnight."])
        assert (await service.answer_question(LEASE_ID, QUESTION)).quote is None

    async def test_verified_quote_is_still_redacted(self) -> None:
        text = "Call the manager at 555-123-4567 about repairs."
        service = make_service(FakeLLM(good_answer(quote=text)), texts=[text])
        response = await service.answer_question(LEASE_ID, QUESTION)
        assert response.quote == "Call the manager at [REDACTED_PHONE] about repairs."


@pytest.mark.parametrize(
    "answer",
    [
        "I don't have enough information in the lease to answer that.",
        "I don\u2019t have enough information in the lease to answer that.",
    ],
)
async def test_model_refusal_has_the_same_shape_as_a_gate_refusal(answer: str) -> None:
    """A refusal must not carry a high confidence score and unrelated sources."""
    service = make_service(FakeLLM(good_answer(answer=answer, quote="")))
    response = await service.answer_question(LEASE_ID, "Is there a pool?")
    assert response.answer == REFUSAL_MESSAGE
    assert response.sources == []
    assert response.confidence == 0.0
    assert response.signal is None


@pytest.mark.parametrize("broken", ["embedder", "store"])
async def test_search_outage_is_a_503_without_internal_details(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    async def fail(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("cannot reach https://internal.example")

    llm = FakeLLM(good_answer())
    service = make_service(llm)
    if broken == "embedder":
        monkeypatch.setattr(service._embedder, "aembed_query", fail)
    else:
        monkeypatch.setattr(service._vector_store, "query", fail)

    with pytest.raises(RetrievalError) as caught:
        await service.answer_question(LEASE_ID, QUESTION)

    assert status_code_for(caught.value) == 503
    assert "internal.example" not in caught.value.message
    assert llm.prompts == []
