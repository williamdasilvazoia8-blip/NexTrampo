"""Candidate profile: import from a resume, contact separation, versioned storage."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from . import db
from .llm import LLMError, LLMGateway
from .llm.prompts import STRUCTURE_PROFILE, VERSIONS
from .models import Contact, Profile
from .text import canonical_skill, find_skills

# --------------------------------------------------------------------------- text extraction


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".txt", ".md"}:
        return path.read_text(encoding="utf-8")
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return "\n".join((page.extract_text() or "") for page in reader.pages).strip()
    if suffix == ".docx":
        from docx import Document

        document = Document(str(path))
        return "\n".join(p.text for p in document.paragraphs).strip()
    raise ValueError(f"Formato não suportado: {suffix}. Use PDF, DOCX, TXT ou MD.")


# --------------------------------------------------------------------------- contact

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{2,3}\)?[\s.-]?)?\d{4,5}[\s.-]?\d{4}")
URL = re.compile(r"(?:https?://|www\.)\S+|(?:linkedin\.com|github\.com|gitlab\.com)/\S+", re.I)


def split_contact(text: str) -> tuple[Contact, str]:
    """Pull contact data out of the resume text and replace it with placeholders."""
    emails = EMAIL.findall(text)
    redacted = EMAIL.sub("[EMAIL]", text)
    links = [u.rstrip(".,;)") for u in URL.findall(redacted)]
    redacted = URL.sub("[LINK]", redacted)
    phones = [p.strip() for p in PHONE.findall(redacted) if len(re.sub(r"\D", "", p)) >= 10]
    for phone in phones:
        redacted = redacted.replace(phone, "[TELEFONE]")
    name = ""
    for line in redacted.splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        words = candidate.split()
        if 2 <= len(words) <= 5 and not re.search(r"[\d@\[\]|:]", candidate):
            name = candidate
            redacted = redacted.replace(candidate, "[NOME]", 1)
        break
    contact = Contact(
        name=name,
        email=emails[0] if emails else "",
        phone=phones[0] if phones else "",
        links=list(dict.fromkeys(links)),
    )
    return contact, redacted


def contact_terms(contact: Contact) -> list[str]:
    """Values that must never reach an LLM."""
    return [t for t in (contact.email, contact.phone, contact.name) if t]


# --------------------------------------------------------------------------- normalization


def normalize_profile(profile: Profile) -> Profile:
    """Stable ids, canonical skill names, bullet skills recomputed deterministically."""
    data = profile.model_copy(deep=True)
    for i, exp in enumerate(data.experiences, start=1):
        exp.id = f"exp-{i}"
        for j, bullet in enumerate(exp.bullets, start=1):
            bullet.id = f"exp-{i}-b{j}"
            bullet.skills = find_skills(bullet.text, [s.name for s in data.skills])
    for prefix, items in (
        ("edu", data.education),
        ("skill", data.skills),
        ("proj", data.projects),
        ("cert", data.certifications),
        ("lang", data.languages),
    ):
        for i, item in enumerate(items, start=1):
            item.id = f"{prefix}-{i}"
    seen: set[str] = set()
    skills = []
    for skill in data.skills:
        skill.name = canonical_skill(skill.name)
        if skill.name.lower() not in seen:
            seen.add(skill.name.lower())
            skills.append(skill)
    data.skills = skills
    for i, skill in enumerate(data.skills, start=1):
        skill.id = f"skill-{i}"
    for project in data.projects:
        project.skills = find_skills(project.description, [s.name for s in data.skills])
    return data


def heuristic_profile(text: str) -> Profile:
    """No-LLM fallback: skills found in the text; the user completes the rest by editing."""
    skills = [{"id": f"skill-{i}", "name": s} for i, s in enumerate(find_skills(text), start=1)]
    return Profile.model_validate({"skills": skills})


def structure_profile(gateway: LLMGateway, redacted_text: str) -> Profile:
    user = f"<resume_text>\n{redacted_text}\n</resume_text>"
    profile = gateway.generate(
        "structure_profile", Profile, STRUCTURE_PROFILE, user, VERSIONS["structure_profile"]
    )
    return normalize_profile(profile)


def import_resume(
    conn: sqlite3.Connection, gateway: LLMGateway, path: Path, use_llm: bool = True
) -> tuple[int, Profile, str]:
    """Returns (version, profile, method). Contact is stored apart from the profile."""
    text = extract_text(path)
    if not text.strip():
        raise ValueError("Não foi possível extrair texto do arquivo (PDF escaneado?). Use .txt.")
    contact, redacted = split_contact(text)
    gateway.forbidden = contact_terms(contact)
    method = "heuristic"
    profile = heuristic_profile(redacted)
    if use_llm and gateway.available:
        try:
            profile = structure_profile(gateway, redacted)
            method = "llm"
        except LLMError as exc:
            method = f"heuristic ({exc})"
    save_contact(conn, contact)
    version = save_profile(conn, profile, source=f"import:{path.name}")
    return version, profile, method


# --------------------------------------------------------------------------- storage


def save_profile(conn: sqlite3.Connection, profile: Profile, source: str) -> int:
    profile = normalize_profile(profile)
    conn.execute("UPDATE profile_versions SET is_current = 0")
    cur = conn.execute(
        "INSERT INTO profile_versions (created_at, data, source, is_current) VALUES (?,?,?,1)",
        (db.now(), db.dumps(profile), source),
    )
    conn.commit()
    return int(cur.lastrowid)


def current_profile(conn: sqlite3.Connection) -> tuple[int, Profile] | None:
    row = conn.execute(
        "SELECT id, data FROM profile_versions WHERE is_current = 1 ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not row:
        return None
    return int(row["id"]), Profile.model_validate_json(row["data"])


def require_profile(conn: sqlite3.Connection) -> tuple[int, Profile]:
    found = current_profile(conn)
    if not found:
        raise ValueError("Nenhum perfil cadastrado. Rode: nextrampo profile import <cv>")
    return found


def save_contact(conn: sqlite3.Connection, contact: Contact) -> None:
    conn.execute("INSERT OR REPLACE INTO contact (id, data) VALUES (1, ?)", (db.dumps(contact),))
    conn.commit()


def load_contact(conn: sqlite3.Connection) -> Contact:
    row = conn.execute("SELECT data FROM contact WHERE id = 1").fetchone()
    return Contact.model_validate_json(row["data"]) if row else Contact()


TEMPLATE = Profile.model_validate(
    {
        "headline": "Desenvolvedora Backend Python",
        "summary": "Desenvolvedora backend com 5 anos de experiência em Python e APIs.",
        "experiences": [
            {
                "id": "exp-1",
                "company": "Empresa Exemplo",
                "title": "Desenvolvedora Backend",
                "start": "2021-03",
                "end": None,
                "location": "São Paulo, Brasil",
                "bullets": [
                    {"id": "exp-1-b1", "text": "Desenvolvi APIs REST em Python com Django."},
                ],
            }
        ],
        "education": [
            {
                "id": "edu-1",
                "institution": "Universidade Exemplo",
                "degree": "Bacharelado",
                "field": "Ciência da Computação",
                "end": "2019",
            }
        ],
        "skills": [{"id": "skill-1", "name": "Python", "years": 5, "level": "advanced"}],
        "languages": [
            {"id": "lang-1", "name": "Português", "code": "pt", "level": "native"},
            {"id": "lang-2", "name": "Inglês", "code": "en", "level": "advanced"},
        ],
        "preferences": {
            "target_titles": ["Desenvolvedora Backend", "Backend Engineer"],
            "seniority": ["mid", "senior"],
            "markets": [
                {
                    "code": "BR",
                    "countries": ["BR"],
                    "cities": ["São Paulo"],
                    "work_modes": ["remote", "hybrid"],
                    "salary_min": 9000,
                    "currency": "BRL",
                    "salary_period": "month",
                    "contract_types": ["employee", "contractor"],
                    "document_language": "pt",
                },
                {
                    "code": "REMOTE_GLOBAL",
                    "work_modes": ["remote"],
                    "salary_min": 60000,
                    "currency": "USD",
                    "salary_period": "year",
                    "document_language": "en",
                },
            ],
        },
        "eligibility": {"work_authorizations": ["BR"], "needs_visa_sponsorship": True},
    }
)
