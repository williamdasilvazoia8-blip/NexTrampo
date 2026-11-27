"""Ashby public Job Posting API (documented): all listed jobs of one job board.

Docs: https://developers.ashbyhq.com/docs/public-job-posting-api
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

API = "https://api.ashbyhq.com/posting-api/job-board/{board}"


class AshbyConnector:
    kind = "ashby"
    full_list = True
    default_min_interval_hours = 12.0
    attribution: str | None = None

    def validate_config(self, config: dict) -> dict:
        config = require_mapping(config)
        reject_unknown(config, ("board", "company"))
        board = required_slug(config, "board", ("jobs.ashbyhq.com",))
        return {"board": board, "company": optional_text(config, "company")}

    def fetch(self, config: dict, http: PoliteClient) -> list[JobPosting]:
        cfg = self.validate_config(config)
        url = API.format(board=path_segment(cfg["board"]))
        data = http.get_json(url, params={"includeCompensation": "true"})
        jobs = as_dict(data).get("jobs")
        if not isinstance(jobs, list):
            raise SourceError(f"Resposta inesperada do Ashby para o quadro '{cfg['board']}'.")
        return dedupe(map_items(jobs, lambda item: self._map(item, cfg)))

    def _map(self, item: dict, cfg: dict) -> JobPosting | None:
        if item.get("isListed") is False:
            return None
        job_url = clean_str(item.get("jobUrl"))
        primary = clean_str(item.get("location"))
        secondary = [
            clean_str(as_dict(s).get("location")) if isinstance(s, dict) else clean_str(s)
            for s in as_list(item.get("secondaryLocations"))
        ]
        locations = list(dict.fromkeys(x for x in [primary, *secondary] if x))
        address = as_dict(as_dict(item.get("address")).get("postalAddress"))
        countries = country_codes(address.get("addressCountry"))
        for loc in locations:
            countries += [c for c in detect_countries(loc) if c not in countries]

        mode = work_mode(item.get("workplaceType"))
        if mode is None and item.get("isRemote") is True:
            mode = "remote"

        description = clean_str(item.get("descriptionPlain")) or html_to_text(
            clean_str(item.get("descriptionHtml"))
        )
        salary = _salary(as_dict(item.get("compensation")))
        return build_posting(
            source=self.kind,
            external_id=clean_str(item.get("id")) or job_url,
            url=job_url,
            apply_url=item.get("applyUrl"),
            title=item.get("title"),
            company=cfg["company"] or cfg["board"],
            description_text=description,
            location="; ".join(locations) or None,
            countries=countries,
            work_mode=mode,
            employment_type=employment_type(item.get("employmentType")),
            posted_at=iso_date(item.get("publishedAt")),
            attribution=self.attribution,
            **salary,
        )


def _salary(compensation: dict) -> dict:
    """Structured salary from `summaryComponents` (or the first tier), if any."""
    components = as_list(compensation.get("summaryComponents"))
    if not components:
        for tier in as_list(compensation.get("compensationTiers")):
            components = as_list(as_dict(tier).get("components"))
            if components:
                break
    for comp in components:
        comp = as_dict(comp)
        if _compensation_type(comp.get("compensationType")) != "salary":
            continue
        low, high = to_float(comp.get("minValue")), to_float(comp.get("maxValue"))
        if low is None and high is None:
            continue
        return {
            "salary_min": low,
            "salary_max": high,
            "salary_currency": clean_str(comp.get("currencyCode")),
            "salary_period": salary_period(comp.get("interval")),
        }
    return {}


def _compensation_type(value: object) -> str:
    return (clean_str(value) or "").lower()
