"""Single entry point for LLM calls: cache, monthly budget, usage log, contact guard."""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime
from typing import TypeVar

from pydantic import BaseModel

from .. import db
from ..config import Settings
from ..text import sha256
from .base import BudgetExceeded, LLMError, LLMProvider, LLMUnavailable

T = TypeVar("T", bound=BaseModel)

MAX_TOKENS = 16000


def build_provider(settings: Settings) -> LLMProvider | None:
    if settings.provider == "anthropic":
        from .anthropic_provider import AnthropicProvider

        return AnthropicProvider()
    if settings.provider == "ollama":
        from .ollama_provider import OllamaProvider

        return OllamaProvider(settings.ollama_url)
    return None


class LLMGateway:
    def __init__(
        self,
        conn: sqlite3.Connection,
        settings: Settings,
        provider: LLMProvider | None,
        forbidden: list[str] | None = None,
    ) -> None:
        self.conn = conn
        self.settings = settings
        self.provider = provider
        self.forbidden = [f for f in (forbidden or []) if f and len(f) >= 6]

    @property
    def available(self) -> bool:
        return self.provider is not None

    # ------------------------------------------------------------------ budget

    def month_spend(self) -> float:
        start = datetime.now(UTC).strftime("%Y-%m-01")
        row = self.conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls WHERE created_at >= ?", (start,)
        ).fetchone()
        return float(row[0])

    def _cost(self, model: str, tokens_in: int, tokens_out: int) -> float:
        price_in, price_out = self.settings.prices.get(model, (0.0, 0.0))
        return (tokens_in * price_in + tokens_out * price_out) / 1_000_000

    # ------------------------------------------------------------------ guard

    def _check_payload(self, text: str) -> None:
        runs = [re.sub(r"\D", "", m) for m in re.findall(r"[\d(+][\d\s().+-]{7,}\d", text)]
        low = text.lower()
        for term in self.forbidden:
            plain = re.sub(r"\D", "", term)
            leaked_phone = len(plain) >= 8 and any(plain[-8:] in run for run in runs)
            if term.lower() in low or leaked_phone:
                raise LLMError("Bloqueado: o conteúdo enviado à IA continha dado de contato.")

    # ------------------------------------------------------------------ call

    def generate(
        self, task: str, schema: type[T], system: str, user: str, prompt_version: str
    ) -> T:
        if self.provider is None:
            raise LLMUnavailable("Nenhum provedor de IA configurado (llm.provider = none).")
        model = self.settings.model_for(task)
        key = sha256(task, prompt_version, self.provider.name, model, schema.__name__, system, user)
        cached = self.conn.execute(
            "SELECT response FROM llm_cache WHERE key = ?", (key,)
        ).fetchone()
        if cached:
            self._log(task, model, 0, 0, 0.0, cached=True, status="ok")
            return schema.model_validate_json(cached["response"])
        if self.month_spend() >= self.settings.monthly_budget_usd:
            raise BudgetExceeded(
                f"Orçamento mensal de IA atingido (US$ {self.settings.monthly_budget_usd:.2f})."
            )
        self._check_payload(system + "\n" + user)
        try:
            result = self.provider.complete(
                model=model,
                system=system,
                user=user,
                schema=schema,
                effort=self.settings.effort_for(task),
                max_tokens=MAX_TOKENS,
            )
        except LLMError:
            self._log(task, model, 0, 0, 0.0, cached=False, status="error")
            self.conn.commit()
            raise
        cost = self._cost(model, result.input_tokens, result.output_tokens)
        self._log(task, model, result.input_tokens, result.output_tokens, cost, False, "ok")
        self.conn.execute(
            "INSERT OR REPLACE INTO llm_cache (key, task, response, created_at) VALUES (?,?,?,?)",
            (key, task, result.data.model_dump_json(), db.now()),
        )
        self.conn.commit()
        return schema.model_validate(result.data.model_dump())

    def _log(self, task, model, tin, tout, cost, cached, status) -> None:  # noqa: ANN001
        self.conn.execute(
            "INSERT INTO llm_calls (task, provider, model, input_tokens, output_tokens, cost_usd,"
            " cached, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                task,
                self.provider.name if self.provider else "none",
                model,
                tin,
                tout,
                cost,
                int(cached),
                status,
                db.now(),
            ),
        )
