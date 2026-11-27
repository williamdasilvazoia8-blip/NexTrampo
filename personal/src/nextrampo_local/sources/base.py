"""Connector contract shared by every job source."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from nextrampo_local.models import JobPosting
    from nextrampo_local.sources.http import PoliteClient


class SourceError(Exception):
    """A source could not be read (network, HTTP status, bad payload, policy block).

    Messages are in Portuguese, meant for the end user, and never carry secrets
    such as API keys or query strings.
    """


@runtime_checkable
class SourceConnector(Protocol):
    kind: str
    full_list: bool  # True when fetch() returns ALL open jobs of a board (ATS)
    default_min_interval_hours: float
    attribution: str | None  # text the UI must show next to these jobs

    def validate_config(self, config: dict) -> dict:
        """Return the normalized config; raise ValueError (PT message) when invalid."""
        ...

    def fetch(self, config: dict, http: PoliteClient) -> list[JobPosting]:
        """Fetch and normalize postings; raise SourceError when the source fails."""
        ...
