"""Job sources: only official, documented APIs (plus single-page JSON-LD and manual import)."""

from __future__ import annotations

from nextrampo_local.sources.adzuna import AdzunaConnector
from nextrampo_local.sources.ashby import AshbyConnector
from nextrampo_local.sources.base import SourceConnector, SourceError
from nextrampo_local.sources.greenhouse import GreenhouseConnector
from nextrampo_local.sources.http import PoliteClient
from nextrampo_local.sources.lever import LeverConnector
from nextrampo_local.sources.remotive import RemotiveConnector

REGISTRY: dict[str, SourceConnector] = {
    c.kind: c
    for c in (
        GreenhouseConnector(),
        LeverConnector(),
        AshbyConnector(),
        AdzunaConnector(),
        RemotiveConnector(),
    )
}


def get_connector(kind: str) -> SourceConnector:
    key = (kind or "").strip().lower()
    try:
        return REGISTRY[key]
    except KeyError:
        raise ValueError(
            f"Tipo de fonte desconhecido: '{kind}'. Opções: {', '.join(sorted(REGISTRY))}."
        ) from None


__all__ = [
    "REGISTRY",
    "PoliteClient",
    "SourceConnector",
    "SourceError",
    "get_connector",
]
