import pytest

from leasora_api.core.exceptions import (
    IngestError,
    LeasoraError,
    LLMError,
    NotFoundError,
    ValidationError,
    status_code_for,
)
from leasora_api.services.llm.groq_client import _CircuitOpenError


def test_validation_error():
    exc = ValidationError("Invalid input")
    assert exc.error_code == "ValidationError"
    assert exc.message == "Invalid input"


def test_not_found_error():
    exc = NotFoundError("Not found")
    assert exc.error_code == "NotFoundError"
    assert exc.message == "Not found"


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (ValidationError("x"), 422),
        (NotFoundError("x"), 404),
        (IngestError("x"), 400),
        (LLMError("x"), 503),
        (_CircuitOpenError("x"), 503),
        (LeasoraError("x"), 500),
    ],
)
def test_status_code_covers_subclasses(error: LeasoraError, status: int) -> None:
    assert status_code_for(error) == status
