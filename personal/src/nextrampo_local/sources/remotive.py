"""Remotive public remote-jobs API.

Docs/terms: https://github.com/remotive-com/remote-jobs-api — results must credit
Remotive as the source and link back to the Remotive job URL; they advise at most
a few requests per day (hence `default_min_interval_hours = 6`).
"""

from __future__ import annotations

from nextrampo_local.models import JobPosting
from nextrampo_local.sources._normalize import (
    as_dict,
    build_posting,
    clean_str,
    dedupe,
    employment_type,
    iso_date,
    map_items,
    optional_int,
    optional_text,
    reject_unknown,
    require_mapping,
)
from nextrampo_local.sources.base import SourceError
from nextrampo_local.sources.http import PoliteClient
from nextrampo_local.text import detect_countries, html_to_text

API = "https://remotive.com/api/remote-jobs"


class RemotiveConnector:
    kind = "remotive"
    full_list = False
    default_min_interval_hours = 6.0
    attribution: str | None = "Remotive"

    def validate_config(self, config: dict) -> dict:
        config = require_mapping(config)
        reject_unknown(config, ("search", "category", "limit"))
        return {
            "search": optional_text(config, "search"),
            "category": optional_text(config, "category"),
            "limit": optional_int(config, "limit", minimum=1, maximum=1000),
        }

    def fetch(self, config: dict, http: PoliteClient) -> list[JobPosting]:
        cfg = self.validate_config(config)
        data = http.get_json(API, params=cfg)
        jobs = as_dict(data).get("jobs")
        if not isinstance(jobs, list):
            raise SourceError("Resposta inesperada do Remotive (campo 'jobs' ausente).")
        return dedupe(map_items(jobs, self._map))

    def _map(self, item: dict) -> JobPosting | None:
        location = clean_str(item.get("candidate_required_location"))
        description = html_to_text(clean_str(item.get("description")))
        salary = clean_str(item.get("salary"))
        if salary:
            # Free text ("$60k - $80k", "competitive"...): kept verbatim, never parsed.
            description = f"{description}\n\nSalário informado: {salary}".strip()
        return build_posting(
            source=self.kind,
            external_id=item.get("id"),
            url=item.get("url"),
            title=item.get("title"),
            company=clean_str(item.get("company_name")),
            description_text=description,
            location=location,
            countries=detect_countries(location),
            work_mode="remote",
            employment_type=employment_type(item.get("job_type")),
            posted_at=iso_date(item.get("publication_date")),
            attribution=self.attribution,
        )
