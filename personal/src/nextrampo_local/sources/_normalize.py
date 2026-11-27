"""Normalization helpers shared by the source connectors."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import quote, urlsplit

from nextrampo_local.models import JobPosting
from nextrampo_local.text import (
    detect_countries,
    detect_language,
    detect_seniority,
    detect_work_mode,
    norm,
)

log = logging.getLogger(__name__)

WORK_MODES = {"remote", "hybrid", "onsite"}

# --------------------------------------------------------------------------- primitives


def as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def clean_str(value: Any) -> str | None:
    """Stripped string, or None for empty / non-string values (numbers become text)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        value = str(value)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def to_float(value: Any) -> float | None:
    """Positive number from int/float/numeric string, else None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", "")
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0:  # NaN or non-positive
        return None
    return number


def is_truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "sim"}
    return bool(value)


# --------------------------------------------------------------------------- dates

_ISO_DATE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})")


def iso_date(value: Any) -> str | None:
    """YYYY-MM-DD from an ISO string, a date/datetime, or an epoch (ms or s)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, int | float):
        seconds = value / 1000 if value > 1e11 else value
        try:
            return datetime.fromtimestamp(seconds, tz=UTC).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        match = _ISO_DATE.match(value)
        if match:
            try:
                return date.fromisoformat(match.group(1)).isoformat()
            except ValueError:
                return None
    return None


# --------------------------------------------------------------------------- enums

_EMPLOYMENT = [
    ("internship", r"\b(intern|internship|estagio|estagiari[oa]s?)\b"),
    ("temporary", r"\b(temporary|temp|temporari[oa])\b"),
    ("contractor", r"\b(contract|contractor|pj|freelance|freelancer)\b"),
    (
        "employee",
        r"\b(full ?time|fulltime|permanent|clt|efetiv[oa]|part ?time|parttime|employee)\b",
    ),
]


def employment_type(*values: Any) -> str | None:
    """Map free-form contract labels (first one that matches wins) onto
    employee | contractor | internship | temporary."""
    for value in values:
        text = norm(clean_str(value))
        if not text:
            continue
        for kind, pattern in _EMPLOYMENT:
            if re.search(pattern, text):
                return kind
    return None


def work_mode(value: Any) -> str | None:
    """Structured workplace values (onsite / OnSite / on-site / remote / hybrid)."""
    text = norm(clean_str(value)).replace(" ", "").replace("-", "")
    if text in {"onsite", "inoffice", "office", "presencial"}:
        return "onsite"
    if text in {"remote", "remoto", "telecommute"}:
        return "remote"
    if text in {"hybrid", "hibrido"}:
        return "hybrid"
    return None


def salary_period(value: Any) -> str | None:
    """hour | month | year from labels like '1 YEAR', 'per-year-salary', 'MONTH'."""
    text = norm(clean_str(value))
    if not text:
        return None
    if re.search(r"\b(year|yearly|annual|annually|annum|ano|anual)\b|per year", text):
        return "year"
    if re.search(r"\b(month|monthly|mes|mensal)\b", text):
        return "month"
    if re.search(r"\b(hour|hourly|hora)\b", text):
        return "hour"
    return None


def country_codes(*values: Any) -> list[str]:
    """ISO alpha-2 codes from structured values ('BR', 'Brazil', {'name': ...})."""
    found: list[str] = []
    for value in values:
        for item in as_list(value):
            text = clean_str(as_dict(item).get("name")) if isinstance(item, dict) else None
            text = text or clean_str(item)
            if not text:
                continue
            codes = [text.upper()] if re.fullmatch(r"[A-Za-z]{2}", text) else []
            codes = codes or detect_countries(text)
            for code in codes:
                code = "GB" if code == "UK" else code
                if code not in found:
                    found.append(code)
    return found


# --------------------------------------------------------------------------- config


_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,119}$")


def require_mapping(config: Any) -> dict:
    if not isinstance(config, dict):
        raise ValueError("A configuração da fonte deve ser um objeto (dicionário).")
    return config


def reject_unknown(config: dict, allowed: Iterable[str]) -> None:
    unknown = sorted(set(config) - set(allowed))
    if unknown:
        raise ValueError(
            f"Campo(s) desconhecido(s) na configuração: {', '.join(unknown)}. "
            f"Campos aceitos: {', '.join(sorted(allowed))}."
        )


def optional_text(config: dict, key: str) -> str | None:
    value = config.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"O campo '{key}' deve ser um texto.")
    return value.strip() or None


def required_slug(config: dict, key: str, url_hosts: tuple[str, ...] = ()) -> str:
    """Board/site identifier; also accepts the public board URL and extracts its slug."""
    value = optional_text(config, key)
    if not value:
        raise ValueError(f"O campo '{key}' é obrigatório.")
    if value.startswith(("http://", "https://")):
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        segments = [s for s in parts.path.split("/") if s]
        if url_hosts and host not in url_hosts:
            raise ValueError(f"URL não reconhecida para o campo '{key}': {host}.")
        if not segments:
            raise ValueError(f"Não encontrei o identificador do quadro na URL de '{key}'.")
        value = segments[0]
    if not _SLUG.match(value):
        raise ValueError(
            f"Valor inválido para '{key}': use apenas letras, números, '.', '_' ou '-'."
        )
    return value


def optional_int(
    config: dict, key: str, *, minimum: int, maximum: int | None = None, default: int | None = None
) -> int | None:
    value = config.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"O campo '{key}' deve ser um número inteiro.")
    if value < minimum or (maximum is not None and value > maximum):
        limit = f"entre {minimum} e {maximum}" if maximum is not None else f">= {minimum}"
        raise ValueError(f"O campo '{key}' deve estar {limit} (recebido: {value}).")
    return value


def path_segment(value: str) -> str:
    return quote(value, safe="")


# --------------------------------------------------------------------------- postings


def build_posting(
    *,
    source: str,
    external_id: Any,
    url: Any,
    title: Any,
    company: str | None,
    description_text: str = "",
    location: str | None = None,
    countries: list[str] | None = None,
    work_mode: str | None = None,
    employment_type: str | None = None,
    apply_url: Any = None,
    salary_min: float | None = None,
    salary_max: float | None = None,
    salary_currency: str | None = None,
    salary_period: str | None = None,
    posted_at: str | None = None,
    valid_through: str | None = None,
    attribution: str | None = None,
) -> JobPosting | None:
    """Fill detected fields and build a JobPosting; None when title or URL is missing."""
    title_s, url_s = clean_str(title), clean_str(url)
    if not title_s or not url_s:
        return None
    ext = clean_str(external_id) or url_s
    location = clean_str(location)
    description_text = (description_text or "").strip()
    if work_mode not in WORK_MODES:
        work_mode = detect_work_mode(title_s, location) or detect_work_mode(description_text)
    if not countries:
        countries = detect_countries(location)
    if salary_min is not None and salary_max is not None and salary_min > salary_max:
        salary_min, salary_max = salary_max, salary_min
    has_salary = salary_min is not None or salary_max is not None
    currency = clean_str(salary_currency) if has_salary else None
    currency = currency.upper() if currency else None
    return JobPosting(
        source=source,
        external_id=ext,
        url=url_s,
        apply_url=clean_str(apply_url),
        company=clean_str(company) or "Empresa não informada",
        title=title_s,
        description_text=description_text,
        location=location,
        countries=list(dict.fromkeys(countries)),
        work_mode=work_mode,
        employment_type=employment_type,
        seniority=detect_seniority(title_s),
        salary_min=salary_min,
        salary_max=salary_max,
        salary_currency=currency,
        salary_period=salary_period if has_salary else None,
        posted_at=posted_at,
        valid_through=valid_through,
        language=detect_language(description_text),
        attribution=attribution,
    )


def map_items(items: Any, mapper: Callable[[dict], JobPosting | None]) -> list[JobPosting]:
    """Map raw items, skipping (and logging) malformed ones instead of failing the fetch."""
    out: list[JobPosting] = []
    for index, item in enumerate(as_list(items)):
        if not isinstance(item, dict):
            log.warning("Item %d ignorado: formato inesperado (%s).", index, type(item).__name__)
            continue
        try:
            posting = mapper(item)
        except Exception as exc:  # one bad item must never break the whole fetch
            log.warning("Item %d ignorado: %s.", index, type(exc).__name__)
            continue
        if posting is None:
            log.info("Item %d ignorado: sem título ou URL.", index)
            continue
        out.append(posting)
    return out


def dedupe(postings: Iterable[JobPosting]) -> list[JobPosting]:
    seen: set[str] = set()
    out: list[JobPosting] = []
    for posting in postings:
        if posting.external_id in seen:
            continue
        seen.add(posting.external_id)
        out.append(posting)
    return out
