"""Deterministic provider for tests: returns queued responses per schema."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable

from pydantic import BaseModel

from .base import LLMError, ProviderResult


class FakeProvider:
    name = "fake"

    def __init__(self) -> None:
        self.queue: dict[str, deque] = defaultdict(deque)
        self.calls: list[dict] = []

    def push(self, schema: type[BaseModel], response: BaseModel | dict | Callable) -> None:
        self.queue[schema.__name__].append(response)

    def complete(self, *, model, system, user, schema, effort, max_tokens):  # noqa: ANN001
        self.calls.append({"model": model, "system": system, "user": user, "schema": schema})
        if not self.queue[schema.__name__]:
            raise LLMError(f"FakeProvider sem resposta para {schema.__name__}")
        item = self.queue[schema.__name__].popleft()
        if callable(item) and not isinstance(item, BaseModel):
            item = item(user)
        data = item if isinstance(item, BaseModel) else schema.model_validate(item)
        return ProviderResult(data=data, input_tokens=1000, output_tokens=200, model=model)
