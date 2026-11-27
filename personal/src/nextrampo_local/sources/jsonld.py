"""Import ONE job page that publishes schema.org `JobPosting` JSON-LD.

Not a crawler: it fetches a single URL the user provided, only when robots.txt
allows it and the domain is not one whose terms forbid automated access.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from nextrampo_local.models import JobPosting
from nextrampo_local.sources._normalize import (
    as_dict,
    as_list,
    build_posting,
    clean_str,
    country_codes,
    employment_type,
    iso_date,
    salary_period,
    to_float,
)
from nextrampo_local.sources.base import SourceError
from nextrampo_local.sources.http import PoliteClient
from nextrampo_local.text import canonical_url, html_to_text, sha256

# Their terms of service forbid automated access / aggregation of postings.
BLOCKED_DOMAINS: tuple[str, ...] = ("linkedin.com", "indeed.com", "gupy.io")

_PASTE_HINT = "Copie o texto da descrição da vaga e use o importador manual."

_SCHEMA_EMPLOYMENT = {
    "FULL_TIME": "employee",
    "PART_TIME": "employee",
    "CONTRACTOR": "contractor",
    "INTERN": "internship",
    "TEMPORARY": "temporary",
}
_SCHEMA_PERIOD = {"HOUR": "hour", "MONTH": "month", "YEAR": "year"}


def is_blocked_domain(url: str, blocked_domains: tuple[str, ...] = BLOCKED_DOMAINS) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in blocked_domains)


def fetch_jobposting_url(
    url: str, http: PoliteClient, blocked_domains: tuple[str, ...] = BLOCKED_DOMAINS
) -> JobPosting:
    url = (url or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise SourceError(f"URL inválida: informe um endereço http(s) completo. {_PASTE_HINT}")
    if is_blocked_domain(url, blocked_domains):
        raise SourceError(
            f"Os termos de uso de {parts.hostname} não permitem acesso automatizado. {_PASTE_HINT}"
        )
    if not http.allowed_by_robots(url):
        raise SourceError(
            f"O robots.txt de {parts.hostname} não permite (ou não confirmou) o acesso "
            f"automatizado a esta página. {_PASTE_HINT}"
        )
    response = http.get(url, accept="text/html,application/xhtml+xml")
    final_url = str(response.url)
    if is_blocked_domain(final_url, blocked_domains):
        raise SourceError(
            f"A página redirecionou para um site que não permite acesso automatizado. {_PASTE_HINT}"
        )
    posting = parse_jobposting_html(response.text, url)
    if posting is None:
        raise SourceError(
            "Não encontrei dados estruturados de vaga (schema.org JobPosting) nesta página. "
            f"{_PASTE_HINT}"
        )
    return posting


# --------------------------------------------------------------------------- parsing


class _JsonLdExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.blocks: list[str] = []
        self._buffer: list[str] | None = None

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        if tag == "script":
            kind = (dict(attrs).get("type") or "").split(";")[0].strip().lower()
            if kind == "application/ld+json":
                self._buffer = []

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag == "script" and self._buffer is not None:
            self.blocks.append("".join(self._buffer))
            self._buffer = None

    def handle_data(self, data):  # noqa: ANN001
        if self._buffer is not None:
            self._buffer.append(data)


def _load_json(raw: str) -> Any:
    raw = raw.strip()
    raw = re.sub(r"^\s*(<!--|<!\[CDATA\[)|(-->|\]\]>)\s*$", "", raw).strip()
    try:
        return json.loads(raw, strict=False)
    except ValueError:
        return None


def _is_jobposting(node: dict) -> bool:
    return any(
        isinstance(t, str) and t.rsplit("/", 1)[-1].rsplit(":", 1)[-1] == "JobPosting"
        for t in as_list(node.get("@type"))
    )


def _iter_nodes(obj: Any, depth: int = 0) -> Iterator[dict]:
    if depth > 6:
        return
    if isinstance(obj, list):
        for item in obj:
            yield from _iter_nodes(item, depth + 1)
    elif isinstance(obj, dict):
        yield obj
        for key in ("@graph", "mainEntity", "mainEntityOfPage", "itemListElement", "item"):
            if key in obj:
                yield from _iter_nodes(obj[key], depth + 1)


def find_jobpostings(html_text: str) -> list[dict]:
    """Every schema.org JobPosting node found in the page's JSON-LD blocks."""
    extractor = _JsonLdExtractor()
    extractor.feed(html_text or "")
    extractor.close()
    found: list[dict] = []
    for block in extractor.blocks:
        for node in _iter_nodes(_load_json(block)):
            if _is_jobposting(node) and node not in found:
                found.append(node)
    return found


def parse_jobposting_html(html_text: str, url: str) -> JobPosting | None:
    for node in find_jobpostings(html_text):
        posting = jobposting_from_node(node, url)
        if posting is not None:
            return posting
    return None


def _text_value(value: Any) -> str | None:
    if isinstance(value, dict):
        return clean_str(value.get("name")) or clean_str(value.get("value"))
    return clean_str(value)


def _locations(job_location: Any) -> tuple[str | None, list[str]]:
    labels: list[str] = []
    countries: list[str] = []
    for place in as_list(job_location):
        place = as_dict(place)
        address = place.get("address")
        if isinstance(address, str):
            labels.append(address.strip())
            countries += [c for c in country_codes(address) if c not in countries]
            continue
        address = as_dict(address)
        country = _text_value(address.get("addressCountry"))
        parts = [
            _text_value(address.get("addressLocality")),
            _text_value(address.get("addressRegion")),
            country,
        ]
        label = ", ".join(dict.fromkeys(p for p in parts if p)) or _text_value(place.get("name"))
        if label:
            labels.append(label)
        countries += [c for c in country_codes(country) if c not in countries]
    labels = list(dict.fromkeys(labels))
    return ("; ".join(labels) or None), countries


def _employment(value: Any) -> str | None:
    values = [v for v in as_list(value) if isinstance(v, str)]
    for v in values:
        mapped = _SCHEMA_EMPLOYMENT.get(re.sub(r"[\s-]+", "_", v.strip()).upper())
        if mapped:
            return mapped
    return employment_type(*values)


def _salary(base_salary: Any) -> dict:
    for amount in as_list(base_salary):
        if isinstance(amount, int | float | str):
            amount = {"value": amount}
        amount = as_dict(amount)
        value = amount.get("value")
        quantitative = as_dict(value) if isinstance(value, dict) else {"value": value}
        low = to_float(quantitative.get("minValue"))
        high = to_float(quantitative.get("maxValue"))
        single = to_float(quantitative.get("value"))
        if low is None and high is None and single is not None:
            low = high = single
        if low is None and high is None:
            continue
        unit = clean_str(quantitative.get("unitText")) or clean_str(amount.get("unitText"))
        currency = clean_str(amount.get("currency")) or clean_str(quantitative.get("currency"))
        return {
            "salary_min": low,
            "salary_max": high,
            "salary_currency": currency,
            # DAY / WEEK (or unknown units) are not representable: period stays None.
            "salary_period": _SCHEMA_PERIOD.get((unit or "").upper()) or salary_period(unit),
        }
    return {}


def jobposting_from_node(node: dict, url: str) -> JobPosting | None:
    location, countries = _locations(node.get("jobLocation"))
    countries += [
        c for c in country_codes(node.get("applicantLocationRequirements")) if c not in countries
    ]
    location_types = {str(t).strip().upper() for t in as_list(node.get("jobLocationType"))}
    mode = "remote" if "TELECOMMUTE" in location_types else None
    if location is None and mode == "remote":
        required = [_text_value(r) for r in as_list(node.get("applicantLocationRequirements"))]
        location = ", ".join(r for r in required if r) or None

    identifier = (as_list(node.get("identifier")) or [None])[0]
    if isinstance(identifier, dict):
        ident = clean_str(identifier.get("value"))
    else:
        ident = clean_str(identifier)
    hiring = node.get("hiringOrganization")
    company = _text_value(as_list(hiring)[0]) if as_list(hiring) else None
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    salary = _salary(node.get("baseSalary"))

    return build_posting(
        source="jsonld",
        external_id=ident or sha256(canonical_url(url)),
        url=url,
        apply_url=url if node.get("directApply") is True else None,
        title=html_to_text(clean_str(node.get("title")) or clean_str(node.get("name"))),
        company=company or host,
        description_text=html_to_text(clean_str(node.get("description"))),
        location=location,
        countries=countries,
        work_mode=mode,
        employment_type=_employment(node.get("employmentType")),
        posted_at=iso_date(node.get("datePosted")),
        valid_through=iso_date(node.get("validThrough")),
        **salary,
    )
