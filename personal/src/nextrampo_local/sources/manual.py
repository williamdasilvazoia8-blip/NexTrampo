"""Manual importer: the user pastes a posting's text (the fallback for any site that
does not allow automated access)."""

from __future__ import annotations

from nextrampo_local.models import JobPosting
from nextrampo_local.text import (
    detect_countries,
    detect_language,
    detect_seniority,
    detect_work_mode,
    sha256,
)


def manual_posting(
    title: str,
    company: str,
    text: str,
    url: str | None = None,
    location: str | None = None,
) -> JobPosting:
    title = (title or "").strip()
    company = (company or "").strip()
    text = (text or "").strip()
    location = (location or "").strip() or None
    if not title:
        raise ValueError("Informe o título da vaga.")
    if not company:
        raise ValueError("Informe o nome da empresa.")
    external_id = sha256(title, company, text[:500])[:16]
    return JobPosting(
        source="manual",
        external_id=external_id,
        url=(url or "").strip() or f"manual:{external_id}",
        company=company,
        title=title,
        description_text=text,
        location=location,
        countries=detect_countries(location) or detect_countries(title),
        work_mode=detect_work_mode(title, location) or detect_work_mode(text),
        seniority=detect_seniority(title),
        language=detect_language(text),
    )
