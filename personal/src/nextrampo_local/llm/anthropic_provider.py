"""Anthropic provider via the official SDK (structured outputs with Pydantic)."""

from __future__ import annotations

from pydantic import BaseModel

from .base import LLMError, ProviderResult

# Models that accept the server-side refusal fallback (beta). On a policy decline
# the API re-runs the request on a fallback model inside the same call.
_FALLBACK_MODELS = {
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
}
_NO_EFFORT_PREFIXES = ("claude-haiku-4", "claude-sonnet-4-5", "claude-3")


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, client=None) -> None:  # noqa: ANN001
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover - depends on optional extra
            raise LLMError(
                "Pacote 'anthropic' não instalado. Rode: uv sync --extra anthropic"
            ) from exc
        self._anthropic = anthropic
        # Credentials resolve from the environment (ANTHROPIC_API_KEY); never stored here.
        self.client = client or anthropic.Anthropic()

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
        kwargs: dict = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_format": schema,
        }
        if not model.startswith(_NO_EFFORT_PREFIXES):
            kwargs["output_config"] = {"effort": effort}
        if model in _FALLBACK_MODELS:
            kwargs["betas"] = ["server-side-fallback-2026-07-01"]
            kwargs["fallbacks"] = "default"
        a = self._anthropic
        try:
            response = self.client.beta.messages.parse(**kwargs)
        except a.AuthenticationError as exc:
            raise LLMError("Chave da Anthropic inválida ou ausente (ANTHROPIC_API_KEY).") from exc
        except a.RateLimitError as exc:
            raise LLMError(
                "Limite de requisições da Anthropic atingido; tente mais tarde."
            ) from exc
        except a.BadRequestError as exc:
            raise LLMError(f"Requisição rejeitada pela API: {exc.message}") from exc
        except a.APIStatusError as exc:
            raise LLMError(f"Erro da API da Anthropic (HTTP {exc.status_code}).") from exc
        except a.APIConnectionError as exc:
            raise LLMError("Sem conexão com a API da Anthropic.") from exc
        if response.stop_reason == "refusal":
            raise LLMError("O modelo recusou a solicitação.")
        if response.stop_reason == "max_tokens":
            raise LLMError("Resposta truncada (max_tokens).")
        parsed = response.parsed_output
        if parsed is None:
            raise LLMError("Resposta sem saída estruturada válida.")
        return ProviderResult(
            data=parsed,
            input_tokens=response.usage.input_tokens or 0,
            output_tokens=response.usage.output_tokens or 0,
            model=response.model,
        )
