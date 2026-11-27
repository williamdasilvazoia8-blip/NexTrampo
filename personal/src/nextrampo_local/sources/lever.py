"""Lever Postings API (public, documented): all published postings of one site.

Docs: https://github.com/lever/postings-api
"""

from __future__ import annotations

from nextrampo_local.models import JobPosting
from nextrampo_local.sources._normalize import (
    as_dict,
    as_list,
    build_posting,
    clean_str,
    country_codes,
    dedupe,
    employment_type,
    iso_date,
    map_items,
    optional_text,
    path_segment,
    reject_unknown,
    require_mapping,
    required_slug,
    salary_period,
    to_float,
    work_mode,
)
from nextrampo_local.sources.base import SourceError
from nextrampo_local.sources.http import PoliteClient
from nextrampo_local.text import detect_countries, html_to_text

HOSTS = {"global": "https://api.lever.co", "eu": "https://api.eu.lever.co"}


class LeverConnector:
    kind = "lever"
    full_list = True
    default_min_interval_hours = 12.0
    attribution: str | None = None

    def validate_config(self, config: dict) -> dict:
        config = require_mapping(config)
        reject_unknown(config, ("site", "company", "region"))
        region = optional_text(config, "region")
        site_url = optional_text(config, "site") or ""
        if region is None and "jobs.eu.lever.co" in site_url:
            region = "eu"
        region = (region or "global").lower()
        if region not in HOSTS:
            raise ValueError("O campo 'region' deve ser 'global' ou 'eu'.")
        site = required_slug(config, "site", ("jobs.lever.co", "jobs.eu.lever.co"))
        return {"site": site, "company": optional_text(config, "company"), "region": region}

    def fetch(self, config: dict, http: PoliteClient) -> list[JobPosting]:
        cfg = self.validate_config(config)
        url = f"{HOSTS[cfg['region']]}/v0/postings/{path_segment(cfg['site'])}"
        data = http.get_json(url, params={"mode": "json"})
        if not isinstance(data, list):
            raise SourceError(f"Resposta inesperada do Lever para o site '{cfg['site']}'.")
        return dedupe(map_items(data, lambda item: self._map(item, cfg)))

    def _map(self, item: dict, cfg: dict) -> JobPosting | None:
        categories = as_dict(item.get("categories"))
        location = clean_str(categories.get("location"))
        all_locations = [
            s for s in (clean_str(x) for x in as_list(categories.get("allLocations"))) if s
        ]
        countries = country_codes(item.get("country")) or detect_countries(
            "; ".join([location or "", *all_locations])
        )
        salary = as_dict(item.get("salaryRange"))
        return build_posting(
            source=self.kind,
            external_id=item.get("id"),
            url=item.get("hostedUrl"),
            apply_url=item.get("applyUrl"),
            title=item.get("text"),
            company=cfg["company"] or cfg["site"],
            description_text=_description(item),
            location=location,
            countries=countries,
            work_mode=work_mode(item.get("workplaceType")),
            employment_type=employment_type(categories.get("commitment")),
            salary_min=to_float(salary.get("min")),
            salary_max=to_float(salary.get("max")),
            salary_currency=clean_str(salary.get("currency")),
            salary_period=salary_period(salary.get("interval")),
            posted_at=iso_date(item.get("createdAt")),
            attribution=self.attribution,
        )


def _description(item: dict) -> str:
    parts: list[str] = []
    intro = clean_str(item.get("descriptionPlain")) or html_to_text(
        clean_str(item.get("description"))
    )
    if intro:
        parts.append(intro)
    for block in as_list(item.get("lists")):
        block = as_dict(block)
        heading = clean_str(block.get("text"))
        body = html_to_text(clean_str(block.get("content")))
        section = "\n".join(p for p in (heading, body) if p)
        if section:
            parts.append(section)
    closing = clean_str(item.get("additionalPlain")) or html_to_text(
        clean_str(item.get("additional"))
    )
    if closing:
        parts.append(closing)
    return "\n\n".join(parts)
