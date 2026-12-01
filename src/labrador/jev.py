"""Jev, TypeSafe's model, through its library. One request holds one item and the eleven questions.

The library tries again after a timeout, a connection error or a 5xx. A 429 comes back to
the run, which waits and sends fewer at once. Every other refusal comes back at once.
"""

from dataclasses import dataclass
from decimal import Decimal

from typesafe_sdk import (
    RetryPolicy,
    TypeSafeAPIConnectionError,
    TypeSafeAPIError,
    TypeSafeAuthenticationError,
    TypeSafeInternalServerError,
    TypeSafeClient,
    TypeSafeError,
    TypeSafePermissionDeniedError,
    TypeSafeRateLimitError,
)


class KeyRefused(Exception):
    """TypeSafe does not take the key, or there is none. Nothing works until it is put right."""


class Busy(Exception):
    """A 429. wait is how long the answer asks for, in seconds, or None when it names no time."""

    def __init__(self, wait: float | None):
        super().__init__(f"Jev answered 429, wait {wait} seconds" if wait is not None else "Jev answered 429")
        self.wait = wait


class Down(Exception):
    """No answer from Jev after the library's tries: a timeout, a lost connection or a 5xx. The item is not at fault."""


class Failed(Exception):
    """Jev answered, and not with what the filter can use: a 4xx, or an answer that lacks something."""


@dataclass(frozen=True)
class Answer:
    # Each question's probability of yes, as Jev wrote it.
    answers: dict[str, Decimal]
    tokens: int | None


class Jev:
    def __init__(self, settings, key: str | None, questions, transport=None):
        self.settings = settings
        self.questions = questions
        if not key:
            raise KeyRefused("there is no TYPESAFE_API_KEY")
        try:
            self.client = TypeSafeClient(
                api_key=key,
                model=settings.jev_model,
                timeout=settings.jev_request_seconds,
                transport=transport,
                retry=RetryPolicy(
                    max_retries=settings.jev_retries,
                    backoff_initial=settings.jev_retry_seconds,
                    timeout=settings.jev_retry_budget_seconds,
                    # A 429 is the run's to handle. The library's default would retry it too.
                    http_statuses={408, *range(500, 600)},
                ),
            )
        except TypeSafeError as error:
            raise KeyRefused(str(error)) from None

    def ask(self, state) -> Answer:
        try:
            response = self.client.system_one(state, self.questions.asked)
        except (TypeSafeAuthenticationError, TypeSafePermissionDeniedError) as error:
            raise KeyRefused(f"TypeSafe refused the key: {error.status}") from None
        except TypeSafeRateLimitError as error:
            raise Busy(error.retry_after_ms / 1000 if error.retry_after_ms is not None else None) from None
        except (TypeSafeInternalServerError, TypeSafeAPIConnectionError) as error:
            raise Down(f"{type(error).__name__}: {error}") from None
        except TypeSafeAPIError as error:
            if error.status == 408:
                raise Down(f"{type(error).__name__}: {error}") from None
            raise Failed(f"{type(error).__name__}: {error}") from None
        except TypeSafeError as error:
            raise Failed(f"{type(error).__name__}: {error}") from None
        if response.model != self.settings.jev_model:
            raise Failed(f"Jev answered as {response.model}, and the filter asked {self.settings.jev_model}")
        answers = {}
        for name in self.questions.asked:
            answer = response.answers.get(name)
            value = getattr(answer, "noul", None)
            if value is None or not 0 <= value <= 1:
                raise Failed(f"Jev's answer has no probability for {name}")
            answers[name] = Decimal(str(value))
        return Answer(answers, response.usage.input_tokens if response.usage else None)
