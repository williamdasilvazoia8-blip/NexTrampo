"""Local models through Ollama's HTTP API (structured output via JSON Schema)."""

from __future__ import annotations

import httpx
from pydantic import BaseModel, ValidationError

from .base import LLMError, ProviderResult


class OllamaProvider:
    name = "ollama"

    def __init__(self, base_url: str = "http://localhost:11434", transport=None) -> None:  # noqa: ANN001
        self.client = httpx.Client(base_url=base_url, timeout=600.0, transport=transport)

    def complete(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema: type[BaseModel],
        effort: str,
        max_tokens: int,
    ) -> ProviderResult:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "format": schema.model_json_schema(),
            "stream": False,
            "options": {"temperature": 0, "num_predict": max_tokens},
        }
        try:
            response = self.client.post("/api/chat", json=payload)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise LLMError(f"Falha ao chamar o Ollama: {exc.__class__.__name__}") from exc
        body = response.json()
        content = (body.get("message") or {}).get("content", "")
        try:
            data = schema.model_validate_json(content)
        except ValidationError as exc:
            raise LLMError("O modelo local devolveu JSON fora do schema.") from exc
        return ProviderResult(
            data=data,
            input_tokens=int(body.get("prompt_eval_count") or 0),
            output_tokens=int(body.get("eval_count") or 0),
            model=model,
        )
