"""Greenhouse Job Board API (public, documented): all open jobs of one board.

Docs: https://developers.greenhouse.io/job-board.html
"""

from __future__ import annotations

from nextrampo_local.models import JobPosting
from nextrampo_local.sources._normalize import (
    as_dict,
    build_posting,
    clean_str,
    dedupe,
    iso_date,
    map_items,
    optional_text,
    path_segment,
    reject_unknown,
    require_mapping,
    required_slug,
)
from nextrampo_local.sources.base import SourceError
from nextrampo_local.sources.http import PoliteClient
from nextrampo_local.text import html_to_text

API = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"


class GreenhouseConnector:
    kind = "greenhouse"
    full_list = True
    default_min_interval_hours = 12.0
    attribution: str | None = None

    def validate_config(self, config: dict) -> dict:
        config = require_mapping(config)
        reject_unknown(config, ("board_token", "company"))
        token = required_slug(
            config,
            "board_token",
            ("boards.greenhouse.io", "job-boards.greenhouse.io", "boards-api.greenhouse.io"),
        )
        return {"board_token": token, "company": optional_text(config, "company")}

    def fetch(self, config: dict, http: PoliteClient) -> list[JobPosting]:
        cfg = self.validate_config(config)
        url = API.format(token=path_segment(cfg["board_token"]))
        data = http.get_json(url, params={"content": "true"})
        jobs = as_dict(data).get("jobs")
        if not isinstance(jobs, list):
            raise SourceError(
                f"Resposta inesperada do Greenhouse para o quadro '{cfg['board_token']}'."
            )
        return dedupe(map_items(jobs, lambda item: self._map(item, cfg)))

    def _map(self, item: dict, cfg: dict) -> JobPosting | None:
        url = clean_str(item.get("absolute_url"))
        return build_posting(
            source=self.kind,
            external_id=item.get("id"),
            url=url,
            apply_url=url,
            title=item.get("title"),
            company=cfg["company"] or clean_str(item.get("company_name")) or cfg["board_token"],
            description_text=html_to_text(clean_str(item.get("content"))),
            location=clean_str(as_dict(item.get("location")).get("name")),
            posted_at=iso_date(item.get("first_published")) or iso_date(item.get("updated_at")),
            attribution=self.attribution,
        )
