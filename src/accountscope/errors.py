"""Domain exceptions.

Each carries a ``user_message`` written for a salesperson, not a developer.
The API maps these to status codes in one place, and the dashboard renders
``user_message`` verbatim — which is how the failure states in the spec end up
identical in every interface.
"""

from __future__ import annotations


class AccountScopeError(Exception):
    """Base class. ``user_message`` is safe to show in the UI."""

    status_code = 500
    code = "internal_error"
    user_message = "Something went wrong. Please try again."

    def __init__(self, detail: str | None = None, *, user_message: str | None = None) -> None:
        super().__init__(detail or self.user_message)
        self.detail = detail or self.user_message
        if user_message:
            self.user_message = user_message


class AccountNotFoundError(AccountScopeError):
    status_code = 404
    code = "account_not_found"
    user_message = "That account is not in the queue. Import it from the sheet first."


class RunNotFoundError(AccountScopeError):
    status_code = 404
    code = "run_not_found"
    user_message = "That research run no longer exists."


class SignalNotFoundError(AccountScopeError):
    status_code = 404
    code = "signal_not_found"
    user_message = "That signal is not part of this research run."


class NoSourcesFoundError(AccountScopeError):
    status_code = 422
    code = "no_sources_found"
    user_message = (
        "Web search returned no usable sources. Try again or enter a source URL manually."
    )


class SearchUnavailableError(AccountScopeError):
    status_code = 503
    code = "search_unavailable"
    user_message = (
        "Web search is rate limiting requests right now. Wait a minute and try again."
    )


class InvalidModelOutputError(AccountScopeError):
    status_code = 502
    code = "invalid_model_output"
    user_message = "The model returned an invalid structure. One automatic repair attempt failed."


class LLMUnavailableError(AccountScopeError):
    status_code = 503
    code = "llm_unavailable"
    user_message = (
        "The local model is not reachable. Start it with 'ollama serve' and try again."
    )


class SheetsUnavailableError(AccountScopeError):
    status_code = 503
    code = "sheets_unavailable"
    user_message = (
        "The research run was saved locally but could not be published. "
        "Retry publishing without rerunning research."
    )


class NothingToPublishError(AccountScopeError):
    status_code = 409
    code = "nothing_to_publish"
    user_message = "Approve at least one signal before publishing to the sheet."


class InvalidReviewTransitionError(AccountScopeError):
    status_code = 409
    code = "invalid_review_transition"
    user_message = "That review action is not valid for this signal."
