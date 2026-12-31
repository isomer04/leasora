"""Application-wide constants for maintainability."""

APP_VERSION = "0.2.0"

# Feature flags for incomplete integrations (marked for future work)
UPLOAD_INTEGRATION_MESSAGE = (
    "Lease uploaded and being analyzed - integrate with ingest service"
)
EVALUATION_INTEGRATION_MESSAGE = "Evaluation service integration pending"

# The wording ``prompts/answer_question.md`` tells the model to use when the
# retrieved clauses are on topic but don't hold the answer.
MODEL_REFUSAL_PREFIX = "I don't have enough information in the lease to answer that"

# Canonical refusal message: returned when retrieval confidence is too low
# to ground an answer (verbatim, with no LLM call, so those refusals are
# deterministic and cheap) and when the model itself declines.
REFUSAL_MESSAGE = (
    f"{MODEL_REFUSAL_PREFIX}. "
    "Please try a different question or upload a lease that covers this topic."
)
