"""Provider-neutral contract. Add a provider by implementing `LLMProvider`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel


class LLMError(Exception):
    """A call failed (network, refusal, invalid output)."""


class LLMUnavailable(LLMError):
    """No provider configured; callers fall back to deterministic logic."""


class BudgetExceeded(LLMError):
    """Monthly budget reached; callers fall back to deterministic logic."""


@dataclass
class ProviderResult:
    data: BaseModel
    input_tokens: int
    output_tokens: int
    model: str


class LLMProvider(Protocol):
    name: str

    def complete(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema: type[BaseModel],
        effort: str,
        max_tokens: int,
    ) -> ProviderResult: ...
