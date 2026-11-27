"""Requirement extraction: deterministic heuristics first, LLM when it adds value.

Every extracted item must carry a literal quote from the posting; items whose quote
cannot be found in the text are discarded. This blocks hallucinated requirements
and limits what injected instructions can do.
"""

from __future__ import annotations

import re
import sqlite3

from . import db
from .llm import LLMError, LLMGateway
from .llm.prompts import EXTRACT_REQUIREMENTS, VERSIONS, job_block
from .models import JobPosting, JobRequirements, LanguageRequirement, Requirement
from .text import canonical_skill, contains_quote, detect_seniority, detect_work_mode, find_skills

HEURISTIC = "heuristic-v1"

_NICE_HEAD = re.compile(
    r"diferenci|desej[aá]v|nice[- ]to[- ]have|\bbonus\b|\bplus\b|preferred|seria (legal|bom|um plus)"
    r"|it would be great|good to have|pluses",
    re.I,
)
_MUST_HEAD = re.compile(
    r"requisit|requirement|qualifica|must[- ]have|o que (voc[eê] precisa|esperamos|buscamos)"
    r"|what (you'?ll|you will) need|what we'?re looking for|you have|voc[eê] tem|obrigat[oó]ri"
    r"|what (you'?ll|you will) bring|you bring|who you are|about you|o que voc[eê] traz"
    r"|quem voc[eê] [eé]|perfil (desejado|procurado|que buscamos)|^skills|^compet[eê]ncias"
    r"|^experi[eê]ncia|^experience|^qualifications",
    re.I,
)
_OTHER_HEAD = re.compile(
    r"responsabilidade|atividades|o que voc[eê] (vai|ir[aá]) fazer|responsibilit|what you'?ll do"
    r"|what you will do|about (the|us)|sobre (a|o|n[oó]s)|benef[ií]cios|benefits|perks"
    r"|we offer|oferecemos|nossa cultura|our culture|how we work|como trabalhamos",
    re.I,
)
_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:anos|years|yrs|año)", re.I)
_LANG_PATTERNS = {
    "en": r"\bingl[eê]s\b|\benglish\b",
    "es": r"\bespanhol\b|\bspanish\b|\bespa[nñ]ol\b",
    "pt": r"\bportugu[eê]s\b|\bportuguese\b",
    "de": r"\balem[aã]o\b|\bgerman\b",
    "fr": r"\bfranc[eê]s\b|\bfrench\b",
}
_LEVELS = [
    ("native", r"nativ"),
    ("fluent", r"fluen|fluent"),
    ("advanced", r"avan[cç]ad|advanced|proficien"),
    ("intermediate", r"intermedi|conversa"),
    ("basic", r"b[aá]sic|basic"),
]
_AUTH = re.compile(
    r"(authori[sz]ed|eligible|legally able|right) to work in (the )?(us|u\.s\.|united states|uk|"
    r"united kingdom|canada|eu|european union|brazil|brasil)",
    re.I,
)
_AUTH_COUNTRY = {
    "us": "US",
    "u.s.": "US",
    "united states": "US",
    "uk": "GB",
    "united kingdom": "GB",
    "canada": "CA",
    "brazil": "BR",
    "brasil": "BR",
}
_NO_SPONSOR = re.compile(
    r"(no|not|unable to|cannot|can't|won't|will not)\s+(provide\s+|offer\s+)?(visa\s+)?sponsor",
    re.I,
)
_SPONSOR = re.compile(r"visa sponsorship (is )?(available|provided|offered)", re.I)
_REGISTRATIONS = re.compile(r"\b(CREA|CRM|OAB|CRC|COREN|CRP|CRF|CRO|CAU|CRN|CREF)\b")
_INJECTION = re.compile(
    r"ignore (all |the )?(previous|prior|above) instructions|disregard (the|all) (above|previous)"
    r"|ignore as instru[cç][oõ]es|system prompt|you are (an? )?(ai|language model|chatgpt|claude)"
    r"|voc[eê] [eé] um (modelo|assistente)|(rate|score) (this|the) candidate|nota (m[aá]xima|100)"
    r"|give (a |this )?(score|rating) of",
    re.I,
)


def _lines(text: str) -> list[str]:
    return [ln.strip(" -•*\t") for ln in text.splitlines() if ln.strip(" -•*\t")]


def heuristic_requirements(
    job: JobPosting, extra_skills: list[str] | None = None
) -> JobRequirements:
    """Deterministic, zero-cost extraction. Good enough for pre-ranking."""
    text = job.description_text or ""
    must: dict[str, Requirement] = {}
    nice: dict[str, Requirement] = {}
    other: dict[str, Requirement] = {}  # mentioned outside any requirements section
    section = "other"
    saw_must_heading = False
    for skill in find_skills(job.title, extra_skills):
        must[skill] = Requirement(name=skill, evidence=job.title)
    for line in _lines(text):
        skills = find_skills(line, extra_skills)
        words = len(line.split())
        is_heading = len(line) <= 80 and (line.endswith(":") or (words <= 5 and not skills))
        if is_heading and _NICE_HEAD.search(line):
            section = "nice"
            continue
        if is_heading and _MUST_HEAD.search(line):
            section, saw_must_heading = "must", True
            continue
        if is_heading and _OTHER_HEAD.search(line):
            section = "other"
            continue
        inline_nice = bool(_NICE_HEAD.search(line))
        for skill in skills:
            item = Requirement(name=skill, evidence=line[:200])
            if skill in must or skill in nice:
                continue
            if section == "must" and not inline_nice:
                other.pop(skill, None)  # promoted: also listed among the requirements
                must[skill] = item
            elif skill in other:
                continue
            elif section == "nice" or inline_nice:
                nice[skill] = item
            else:
                other[skill] = item
    # Without an explicit requirements section, every mentioned skill counts as required;
    # with one, skills mentioned elsewhere (about the team, responsibilities) are desirable.
    (nice if saw_must_heading else must).update(other)
    years = None
    years_evidence = None
    for match in _YEARS.finditer(text):
        value = int(match.group(1))
        if 1 <= value <= 20:
            start, end = max(0, match.start() - 60), min(len(text), match.end() + 40)
            years, years_evidence = float(value), text[start:end].strip()
            break
    languages: list[LanguageRequirement] = []
    for code, pattern in _LANG_PATTERNS.items():
        m = re.search(pattern, text, re.I)
        if not m:
            continue
        line = next((ln for ln in _lines(text) if re.search(pattern, ln, re.I)), m.group(0))
        level = next((lv for lv, p in _LEVELS if re.search(p, line, re.I)), None)
        required = not _NICE_HEAD.search(line)
        languages.append(
            LanguageRequirement(code=code, level=level, required=required, evidence=line[:200])
        )
    auth = []
    for m in _AUTH.finditer(text):
        country = _AUTH_COUNTRY.get(m.group(3).lower())
        if country and country not in auth:
            auth.append(country)
    sponsorship = None
    if _NO_SPONSOR.search(text):
        sponsorship = False
    elif _SPONSOR.search(text):
        sponsorship = True
    return JobRequirements(
        must_have=list(must.values()),
        nice_to_have=list(nice.values()),
        min_years_experience=years,
        years_evidence=years_evidence,
        seniority=job.seniority or detect_seniority(job.title),
        languages=languages,
        work_mode=job.work_mode or detect_work_mode(job.title, job.location, text[:2000]),
        requires_work_authorization_in=auth,
        visa_sponsorship=sponsorship,
        required_registrations=sorted(set(_REGISTRATIONS.findall(text))),
        suspicious_instructions=bool(_INJECTION.search(text)),
    )


def validate_requirements(req: JobRequirements, job: JobPosting) -> JobRequirements:
    """Drop items whose evidence is not a literal quote; canonicalize names."""
    haystack = f"{job.title}\n{job.description_text}"
    clean = req.model_copy(deep=True)

    def keep(items: list[Requirement]) -> list[Requirement]:
        out, seen = [], set()
        for item in items:
            if contains_quote(haystack, item.evidence):
                name = canonical_skill(item.name)
                if name.lower() not in seen:
                    seen.add(name.lower())
                    out.append(Requirement(name=name, evidence=item.evidence))
        return out

    clean.must_have = keep(req.must_have)
    must_names = {r.name.lower() for r in clean.must_have}
    clean.nice_to_have = [r for r in keep(req.nice_to_have) if r.name.lower() not in must_names]
    clean.languages = [lr for lr in req.languages if contains_quote(haystack, lr.evidence)]
    if req.years_evidence and not contains_quote(haystack, req.years_evidence):
        clean.min_years_experience, clean.years_evidence = None, None
    clean.suspicious_instructions = req.suspicious_instructions or bool(_INJECTION.search(haystack))
    return clean


def cached_requirements(conn: sqlite3.Connection, content_hash: str, extractor: str):  # noqa: ANN201
    row = conn.execute(
        "SELECT data FROM job_requirements WHERE content_hash = ? AND extractor = ?",
        (content_hash, extractor),
    ).fetchone()
    return JobRequirements.model_validate_json(row["data"]) if row else None


def store_requirements(
    conn: sqlite3.Connection, content_hash: str, extractor: str, req: JobRequirements
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO job_requirements (content_hash, extractor, data, created_at) "
        "VALUES (?,?,?,?)",
        (content_hash, extractor, db.dumps(req), db.now()),
    )


def llm_extractor_name(gateway: LLMGateway) -> str:
    model = gateway.settings.model_for("extract_requirements")
    provider = gateway.provider.name if gateway.provider else "none"
    return f"llm:{provider}:{model}:{VERSIONS['extract_requirements']}"


def llm_requirements(gateway: LLMGateway, job: JobPosting) -> JobRequirements:
    user = job_block(job.title, job.company, job.location, job.description_text[:20000])
    raw = gateway.generate(
        "extract_requirements",
        JobRequirements,
        EXTRACT_REQUIREMENTS,
        user,
        VERSIONS["extract_requirements"],
    )
    return validate_requirements(raw, job)


def best_requirements(
    conn: sqlite3.Connection,
    gateway: LLMGateway | None,
    job: JobPosting,
    content_hash: str,
    extra_skills: list[str] | None,
    allow_llm: bool,
) -> tuple[JobRequirements, str]:
    """Cached LLM extraction when available; otherwise the heuristic one."""
    if gateway is not None and gateway.available:
        name = llm_extractor_name(gateway)
        cached = cached_requirements(conn, content_hash, name)
        if cached:
            return cached, name
        if allow_llm:
            try:
                req = llm_requirements(gateway, job)
                store_requirements(conn, content_hash, name, req)
                return req, name
            except LLMError:
                pass
    return heuristic_requirements(job, extra_skills), HEURISTIC
