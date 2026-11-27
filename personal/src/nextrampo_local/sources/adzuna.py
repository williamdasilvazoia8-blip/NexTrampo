"""Adzuna Search API (official, key-based job search).

Terms (https://developer.adzuna.com/docs/terms_of_service): personal use for job
searching is permitted; commercial use requires a licence agreement with Adzuna.
Attribution is required: every displayed advert must be labelled as coming from
Adzuna (this connector sets `attribution = "Jobs by Adzuna"` on each posting).

Credentials are read ONLY from the environment variables ADZUNA_APP_ID and
ADZUNA_APP_KEY and are never logged nor included in error messages.
"""

from __future__ import annotations

import os

from nextrampo_local.models import JobPosting
from nextrampo_local.sources._normalize import (
    as_dict,
    build_posting,
    clean_str,
    dedupe,
    employment_type,
    is_truthy,
    iso_date,
    map_items,
    optional_int,
    optional_text,
    reject_unknown,
    require_mapping,
    to_float,
)
from nextrampo_local.sources.base import SourceError
from nextrampo_local.sources.http import PoliteClient
from nextrampo_local.text import html_to_text

API = "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"
RESULTS_PER_PAGE = 50

CURRENCIES = {
    "gb": "GBP", "us": "USD", "at": "EUR", "au": "AUD", "be": "EUR", "br": "BRL",
    "ca": "CAD", "ch": "CHF", "de": "EUR", "es": "EUR", "fr": "EUR", "in": "INR",
    "it": "EUR", "mx": "MXN", "nl": "EUR", "nz": "NZD", "pl": "PLN", "sg": "SGD",
    "za": "ZAR",
}  # fmt: skip
COUNTRIES = tuple(CURRENCIES)


def _credentials() -> tuple[str, str]:
    app_id = (os.environ.get("ADZUNA_APP_ID") or "").strip()
    app_key = (os.environ.get("ADZUNA_APP_KEY") or "").strip()
    if not app_id or not app_key:
        raise SourceError(
            "Credenciais do Adzuna ausentes: defina as variáveis de ambiente "
            "ADZUNA_APP_ID e ADZUNA_APP_KEY (cadastro gratuito em developer.adzuna.com)."
        )
    return app_id, app_key


class AdzunaConnector:
    kind = "adzuna"
    full_list = False
    default_min_interval_hours = 12.0
    attribution: str | None = "Jobs by Adzuna"

    def validate_config(self, config: dict) -> dict:
        config = require_mapping(config)
        reject_unknown(config, ("country", "what", "where", "max_pages", "max_days_old"))
        country = (optional_text(config, "country") or "").lower()
        if country not in CURRENCIES:
            raise ValueError(
                f"País inválido para o Adzuna: '{config.get('country')}'. "
                f"Use um destes: {', '.join(COUNTRIES)}."
            )
        what = optional_text(config, "what")
        if not what:
            raise ValueError("O campo 'what' (termos de busca) é obrigatório.")
        return {
            "country": country,
            "what": what,
            "where": optional_text(config, "where"),
            "max_pages": optional_int(config, "max_pages", minimum=1, maximum=5, default=2),
            "max_days_old": optional_int(config, "max_days_old", minimum=1),
        }

    def fetch(self, config: dict, http: PoliteClient) -> list[JobPosting]:
        cfg = self.validate_config(config)
        app_id, app_key = _credentials()
        postings: list[JobPosting] = []
        for page in range(1, cfg["max_pages"] + 1):
            params = {
                "app_id": app_id,
                "app_key": app_key,
                "what": cfg["what"],
                "where": cfg["where"],
                "results_per_page": RESULTS_PER_PAGE,
                "max_days_old": cfg["max_days_old"],
                "content-type": "application/json",
            }
            data = http.get_json(API.format(country=cfg["country"], page=page), params=params)
            results = as_dict(data).get("results")
            if not isinstance(results, list):
                raise SourceError("Resposta inesperada do Adzuna (campo 'results' ausente).")
            postings += map_items(results, lambda item: self._map(item, cfg))
            count = as_dict(data).get("count")
            reached_end = isinstance(count, int) and count <= page * RESULTS_PER_PAGE
            if len(results) < RESULTS_PER_PAGE or reached_end:
                break
        return dedupe(postings)

    def _map(self, item: dict, cfg: dict) -> JobPosting | None:
        country = cfg["country"]
        predicted = is_truthy(item.get("salary_is_predicted"))
        salary_min = None if predicted else to_float(item.get("salary_min"))
        salary_max = None if predicted else to_float(item.get("salary_max"))
        return build_posting(
            source=self.kind,
            external_id=item.get("id"),
            url=item.get("redirect_url"),
            title=html_to_text(clean_str(item.get("title"))),
            company=clean_str(as_dict(item.get("company")).get("display_name")),
            # Adzuna only returns a snippet of the description, not the full text.
            description_text=html_to_text(clean_str(item.get("description"))),
            location=clean_str(as_dict(item.get("location")).get("display_name")),
            countries=[country.upper()],
            employment_type=employment_type(item.get("contract_type"), item.get("contract_time")),
            salary_min=salary_min,
            salary_max=salary_max,
            salary_currency=CURRENCIES[country],
            # Adzuna's public docs (search/overview pages, checked 2026-11) do not state the
            # period of salary_min/salary_max. They are commonly annual, but since that is
            # not documented we leave the period unknown instead of guessing "year".
            salary_period=None,
            posted_at=iso_date(item.get("created")),
            attribution=self.attribution,
        )
