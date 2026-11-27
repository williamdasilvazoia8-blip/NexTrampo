"""Tailored resume and cover letter that never invent facts.

The LLM only returns a *plan* (selection, order, rephrasing) where every item cites
profile fact ids. A deterministic validator rejects ids that do not exist, items
without a cited fact, numbers absent from the cited facts and skills the profile
does not have. Company, title and dates always come straight from the profile.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import db
from .jobs import get_job, row_to_posting
from .llm import LLMError, LLMGateway
from .llm.prompts import COVER_LETTER, LANG_NAMES, TAILOR_RESUME, VERSIONS, facts_block, job_block
from .models import (
    Contact,
    CoverLetterPlan,
    JobPosting,
    JobRequirements,
    LetterDocument,
    PlanExperience,
    PlanItem,
    Profile,
    ResumeDocument,
    ResumeEntry,
    ResumePlan,
)
from .profile import contact_terms, load_contact, require_profile
from .text import detect_language, find_skills, norm

NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
MAX_BULLETS = 5
MAX_LETTER_WORDS = 350
CLICHES = [
    "sou apaixonad",
    "paixão por",
    "fit perfeito",
    "fit cultural perfeito",
    "proativ",
    "team player",
    "go-getter",
    "think outside the box",
    "pensar fora da caixa",
    "sinergia",
    "synergy",
    "perfeccionista",
    "perfectionist",
    "rockstar",
    "ninja",
    "dream job",
    "emprego dos sonhos",
]
LEVEL_NAMES = {
    "pt": {
        "basic": "básico",
        "intermediate": "intermediário",
        "advanced": "avançado",
        "fluent": "fluente",
        "native": "nativo",
    },
    "en": {
        "basic": "basic",
        "intermediate": "intermediate",
        "advanced": "advanced",
        "fluent": "fluent",
        "native": "native",
    },
    "es": {
        "basic": "básico",
        "intermediate": "intermedio",
        "advanced": "avanzado",
        "fluent": "fluido",
        "native": "nativo",
    },
}
PRESENT = {"pt": "atual", "en": "present", "es": "actual"}


@dataclass
class Validation:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict:
        return {"errors": self.errors, "warnings": self.warnings}


# --------------------------------------------------------------------------- grounding


def check_item(
    text: str, fact_ids: list[str], facts: dict[str, str], skill_names: set[str], where: str
) -> Validation:
    v = Validation()
    if not fact_ids:
        v.errors.append(f"{where}: nenhum fato citado.")
        return v
    unknown = [f for f in fact_ids if f not in facts]
    if unknown:
        v.errors.append(f"{where}: ids inexistentes {unknown}.")
    cited = " ".join(facts[f] for f in fact_ids if f in facts)
    cited_numbers = {n.replace(",", ".") for n in NUMBER.findall(cited)}
    for number in NUMBER.findall(text):
        if number.replace(",", ".") not in cited_numbers:
            v.errors.append(f"{where}: número sem lastro nos fatos citados: {number}.")
    cited_skills = {s.lower() for s in find_skills(cited, list(skill_names))}
    for skill in find_skills(text, list(skill_names)):
        if skill.lower() not in skill_names and skill.lower() not in cited_skills:
            v.errors.append(f"{where}: competência sem lastro: {skill}.")
    cited_norm = norm(cited)
    for word in re.findall(r"(?<![.!?]\s)(?<!^)\b[A-ZÁÉÍÓÚÂÊÔÃÕÇ][\wÀ-ÿ]{2,}", text):
        if norm(word) not in cited_norm and word.lower() not in skill_names:
            v.warnings.append(f"{where}: nome próprio não encontrado nos fatos citados: {word}.")
    return v


def _merge(target: Validation, other: Validation) -> None:
    target.errors.extend(other.errors)
    target.warnings.extend(other.warnings)


def validate_resume_plan(plan: ResumePlan, profile: Profile) -> Validation:
    facts = profile.facts()
    skill_ids = {s.id for s in profile.skills}
    skill_names = {s.name.lower() for s in profile.skills}
    v = Validation()
    for sid in plan.skills_order:
        if sid not in skill_ids:
            v.errors.append(f"Competência inexistente no perfil: {sid}.")
    for pid in plan.project_ids:
        if pid not in {p.id for p in profile.projects}:
            v.errors.append(f"Projeto inexistente no perfil: {pid}.")
    experiences = {e.id: e for e in profile.experiences}
    for i, item in enumerate(plan.summary, start=1):
        _merge(v, check_item(item.text, item.source_fact_ids, facts, skill_names, f"resumo {i}"))
    for pexp in plan.experiences:
        exp = experiences.get(pexp.experience_id)
        if exp is None:
            v.errors.append(f"Experiência inexistente: {pexp.experience_id}.")
            continue
        own = {exp.id} | {b.id for b in exp.bullets}
        if len(pexp.bullets) > MAX_BULLETS:
            v.warnings.append(f"{exp.id}: mais de {MAX_BULLETS} bullets.")
        for j, bullet in enumerate(pexp.bullets, start=1):
            where = f"{exp.id} bullet {j}"
            _merge(v, check_item(bullet.text, bullet.source_fact_ids, facts, skill_names, where))
            foreign = [f for f in bullet.source_fact_ids if f in facts and f not in own]
            if foreign:
                v.errors.append(f"{where}: cita fatos de outra experiência {foreign}.")
    missing = set(experiences) - {p.experience_id for p in plan.experiences}
    if missing:
        v.warnings.append(f"Experiências omitidas no plano: {sorted(missing)}.")
    return v


# --------------------------------------------------------------------------- plans


def _relevance(skills: list[str], must: set[str], nice: set[str]) -> int:
    return sum(2 if s.lower() in must else 1 if s.lower() in nice else 0 for s in skills)


def deterministic_plan(
    profile: Profile, req: JobRequirements | None, tailor: bool = True
) -> ResumePlan:
    """Selection and ordering only; texts are copied verbatim from the profile."""
    must = {r.name.lower() for r in req.must_have} if (req and tailor) else set()
    nice = {r.name.lower() for r in req.nice_to_have} if (req and tailor) else set()
    skills = list(enumerate(profile.skills))
    if tailor:
        skills.sort(key=lambda p: (-_relevance([p[1].name], must, nice), -(p[1].years or 0), p[0]))
    experiences = []
    for exp in profile.experiences:
        bullets = list(enumerate(exp.bullets))
        if tailor:
            bullets.sort(key=lambda p: (-_relevance(p[1].skills, must, nice), p[0]))
            bullets = bullets[:MAX_BULLETS]
        experiences.append(
            PlanExperience(
                experience_id=exp.id,
                bullets=[PlanItem(text=b.text, source_fact_ids=[b.id]) for _, b in bullets],
            )
        )
    projects = [p.id for p in profile.projects]
    if tailor:
        ranked = sorted(profile.projects, key=lambda p: -_relevance(p.skills, must, nice))
        projects = [p.id for p in ranked if _relevance(p.skills, must, nice) > 0][:3]
    summary = (
        [PlanItem(text=profile.summary, source_fact_ids=["summary"])] if profile.summary else []
    )
    return ResumePlan(
        summary=summary,
        skills_order=[s.id for _, s in skills],
        experiences=experiences,
        project_ids=projects,
    )


def llm_plan(
    gateway: LLMGateway, profile: Profile, job: JobPosting, req: JobRequirements, language: str
) -> tuple[ResumePlan, Validation]:
    base_user = (
        f"Target language: {LANG_NAMES.get(language, 'English')}\n\n"
        f"Candidate facts (id: text):\n{facts_block(profile.facts())}\n\n"
        f"Skill ids: {facts_block({s.id: s.name for s in profile.skills})}\n"
        f"Experience ids in order: {[e.id for e in profile.experiences]}\n"
        f"Project ids: {[p.id for p in profile.projects]}\n\n"
        f"Job requirements (extracted): {req.model_dump_json()}\n\n"
        f"{job_block(job.title, job.company, job.location, job.description_text[:12000])}"
    )
    plan = gateway.generate(
        "tailor_resume", ResumePlan, TAILOR_RESUME, base_user, VERSIONS["tailor_resume"]
    )
    validation = validate_resume_plan(plan, profile)
    if validation.ok:
        return plan, validation
    repair = (
        base_user
        + "\n\nYour previous plan was rejected by the fact checker. Fix every error below and "
        "return a corrected plan:\n- " + "\n- ".join(validation.errors)
    )
    plan = gateway.generate(
        "tailor_resume", ResumePlan, TAILOR_RESUME, repair, VERSIONS["tailor_resume"]
    )
    return plan, validate_resume_plan(plan, profile)


# --------------------------------------------------------------------------- assembly


def _period(start: str | None, end: str | None, language: str) -> str:
    if not start and not end:
        return ""
    return f"{start or '?'} – {end or PRESENT.get(language, 'present')}"


def contact_line(contact: Contact) -> list[str]:
    return [v for v in (contact.email, contact.phone, contact.location, *contact.links) if v]


def build_resume(
    plan: ResumePlan, profile: Profile, contact: Contact, language: str
) -> ResumeDocument:
    skills_by_id = {s.id: s for s in profile.skills}
    ordered = [skills_by_id[i].name for i in plan.skills_order if i in skills_by_id]
    ordered += [s.name for s in profile.skills if s.name not in ordered]
    planned = {p.experience_id: p for p in plan.experiences}
    experiences = []
    for exp in profile.experiences:
        bullets = (
            [b.text for b in planned[exp.id].bullets]
            if exp.id in planned
            else [b.text for b in exp.bullets]
        )
        experiences.append(
            ResumeEntry(
                title=exp.title,
                organization=exp.company,
                location=exp.location or "",
                period=_period(exp.start, exp.end, language),
                bullets=bullets,
            )
        )
    projects_by_id = {p.id: p for p in profile.projects}
    projects = [
        ResumeEntry(
            title=projects_by_id[i].name,
            bullets=[projects_by_id[i].description],
            location=projects_by_id[i].url or "",
        )
        for i in plan.project_ids
        if i in projects_by_id
    ]
    education = [
        ResumeEntry(
            title=e.degree + (f" — {e.field}" if e.field else ""),
            organization=e.institution,
            period=_period(e.start, e.end, language) if e.start else (e.end or ""),
        )
        for e in profile.education
    ]
    levels = LEVEL_NAMES.get(language, LEVEL_NAMES["en"])
    return ResumeDocument(
        language=language,
        name=contact.name,
        headline=profile.headline,
        contact_line=contact_line(contact),
        summary=" ".join(item.text for item in plan.summary),
        skills=ordered,
        experiences=experiences,
        projects=projects,
        education=education,
        certifications=[
            c.name + (f" — {c.issuer}" if c.issuer else "") + (f" ({c.year})" if c.year else "")
            for c in profile.certifications
        ],
        languages=[
            f"{lang.name} ({levels.get(lang.level, lang.level)})" for lang in profile.languages
        ],
    )


def document_language(job: JobPosting, profile: Profile) -> str:
    if job.language in {"pt", "en", "es"}:
        return job.language
    for market in profile.preferences.markets:
        if set(job.countries) & set(market.countries):
            return market.document_language
    return "pt"


def profile_language(profile: Profile) -> str | None:
    texts = [profile.summary, *(b.text for e in profile.experiences for b in e.bullets)]
    return detect_language(" ".join(t for t in texts if t))


def deterministic_language(language: str, profile: Profile, validation: Validation) -> str:
    """Without an LLM nothing is translated, so documents follow the profile's language."""
    own = profile_language(profile)
    if own and own != language:
        validation.warnings.append(
            f"A vaga está em '{language}', mas sem IA nada é traduzido: o documento saiu no "
            f"idioma do seu perfil ('{own}'). Use a IA ou um perfil nesse idioma."
        )
        return own
    return language


def _out_dir(base: Path, job_id: int, company: str) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", norm(company)).strip("-")[:40] or "vaga"
    path = base / f"{job_id}-{slug}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _requirements_for(conn: sqlite3.Connection, job_id: int) -> JobRequirements | None:
    row = conn.execute(
        "SELECT r.data FROM job_requirements r JOIN jobs j ON j.content_hash = r.content_hash "
        "WHERE j.id = ? ORDER BY CASE WHEN r.extractor LIKE 'llm:%' THEN 0 ELSE 1 END LIMIT 1",
        (job_id,),
    ).fetchone()
    return JobRequirements.model_validate_json(row["data"]) if row else None


def _job_requirements(conn: sqlite3.Connection, job: JobPosting, job_id: int, profile: Profile):  # noqa: ANN202
    from .extract import heuristic_requirements

    return _requirements_for(conn, job_id) or heuristic_requirements(
        job, [s.name for s in profile.skills]
    )


@dataclass
class GeneratedDocument:
    doc_id: int
    paths: dict[str, str]
    generator: str
    validation: Validation
    diff: str = ""


def generate_resume(
    conn: sqlite3.Connection, gateway: LLMGateway, job_id: int, out_base: Path, use_llm: bool = True
) -> GeneratedDocument:
    from .render import render_resume_docx, render_resume_markdown, render_resume_pdf

    version, profile = require_profile(conn)
    contact = load_contact(conn)
    gateway.forbidden = contact_terms(contact)
    row = get_job(conn, job_id)
    job = row_to_posting(row)
    req = _job_requirements(conn, job, job_id, profile)
    language = document_language(job, profile)

    plan, generator = deterministic_plan(profile, req), "deterministic"
    validation = validate_resume_plan(plan, profile)
    if use_llm and gateway.available:
        try:
            candidate, candidate_validation = llm_plan(gateway, profile, job, req, language)
            if candidate_validation.ok:
                plan, validation = candidate, candidate_validation
                generator = f"llm:{gateway.settings.model_for('tailor_resume')}"
            else:
                validation.warnings.append(
                    "Plano da IA rejeitado pelo validador; usado o plano determinístico. "
                    "Erros: " + " | ".join(candidate_validation.errors[:5])
                )
        except LLMError as exc:
            validation.warnings.append(f"IA indisponível ({exc}); usado o plano determinístico.")
    if generator == "deterministic":
        language = deterministic_language(language, profile, validation)

    document = build_resume(plan, profile, contact, language)
    original = build_resume(
        deterministic_plan(profile, None, tailor=False), profile, contact, language
    )
    out = _out_dir(out_base, job_id, job.company)
    tailored_md = render_resume_markdown(document)
    diff = "".join(
        difflib.unified_diff(
            render_resume_markdown(original).splitlines(keepends=True),
            tailored_md.splitlines(keepends=True),
            fromfile="curriculo-original.md",
            tofile="curriculo-personalizado.md",
        )
    )
    paths = {
        "md": str(out / "curriculo.md"),
        "pdf": str(out / "curriculo.pdf"),
        "docx": str(out / "curriculo.docx"),
        "diff": str(out / "curriculo.diff"),
    }
    Path(paths["md"]).write_text(tailored_md, encoding="utf-8")
    Path(paths["diff"]).write_text(diff, encoding="utf-8")
    render_resume_pdf(document, Path(paths["pdf"]))
    render_resume_docx(document, Path(paths["docx"]))
    doc_id = _store_document(conn, job_id, "resume", version, plan, validation, paths, generator)
    return GeneratedDocument(doc_id, paths, generator, validation, diff)


# --------------------------------------------------------------------------- cover letter

LETTER_TEXT = {
    "pt": {
        "greeting": "Prezada equipe de recrutamento da {company},",
        "intro": "Escrevo para me candidatar à vaga de {title} na {company}.",
        "experience": "Entre as experiências mais ligadas à vaga, destaco:",
        "skills": "Entre os requisitos da vaga, tenho experiência com: {skills}.",
        "closing": "Fico à disposição para conversar sobre como posso contribuir. Atenciosamente,",
    },
    "en": {
        "greeting": "Dear {company} hiring team,",
        "intro": "I am applying for the {title} position at {company}.",
        "experience": "The experience most related to this role includes:",
        "skills": "Among the role's requirements, I have experience with: {skills}.",
        "closing": "I would welcome the chance to discuss how I can contribute. Best regards,",
    },
    "es": {
        "greeting": "Estimado equipo de selección de {company}:",
        "intro": "Me postulo a la vacante de {title} en {company}.",
        "experience": "Entre las experiencias más relacionadas con la vacante, destaco:",
        "skills": "Entre los requisitos de la vacante, tengo experiencia con: {skills}.",
        "closing": "Quedo a disposición para conversar sobre cómo puedo contribuir. Saludos cordiales,",
    },
}


def deterministic_letter(
    profile: Profile, job: JobPosting, req: JobRequirements, language: str
) -> CoverLetterPlan:
    t = LETTER_TEXT.get(language, LETTER_TEXT["en"])
    must = {r.name.lower() for r in req.must_have}
    nice = {r.name.lower() for r in req.nice_to_have}
    paragraphs = []
    intro = t["intro"].format(title=job.title, company=job.company)
    if profile.summary:
        paragraphs.append(PlanItem(text=f"{intro} {profile.summary}", source_fact_ids=["summary"]))
    else:
        paragraphs.append(
            PlanItem(text=intro, source_fact_ids=[e.id for e in profile.experiences[:1]])
        )
    bullets = sorted(
        (b for e in profile.experiences for b in e.bullets),
        key=lambda b: -_relevance(b.skills, must, nice),
    )[:2]
    if bullets:
        text = t["experience"] + " " + " ".join(b.text.rstrip(".") + "." for b in bullets)
        paragraphs.append(PlanItem(text=text, source_fact_ids=[b.id for b in bullets]))
    matched = [s for s in profile.skills if s.name.lower() in must | nice][:5]
    if matched:
        paragraphs.append(
            PlanItem(
                text=t["skills"].format(skills=", ".join(s.name for s in matched)),
                source_fact_ids=[s.id for s in matched],
            )
        )
    return CoverLetterPlan(
        greeting=t["greeting"].format(company=job.company),
        paragraphs=paragraphs,
        closing=t["closing"],
    )


def validate_letter(plan: CoverLetterPlan, profile: Profile, job: JobPosting) -> Validation:
    facts = profile.facts()
    skill_names = {s.name.lower() for s in profile.skills}
    v = Validation()
    # The job title and company may be quoted in the letter; they are not candidate claims.
    allowed = f"{job.title} {job.company}"
    for i, p in enumerate(plan.paragraphs, start=1):
        text = p.text
        for token in (job.title, job.company):
            text = text.replace(token, "")
        _merge(v, check_item(text, p.source_fact_ids, facts, skill_names, f"parágrafo {i}"))
    full = " ".join([plan.greeting, *(p.text for p in plan.paragraphs), plan.closing]).lower()
    for cliche in CLICHES:
        if cliche in full:
            v.errors.append(f'Clichê proibido: "{cliche}".')
    words = len(full.split())
    if words > MAX_LETTER_WORDS:
        v.errors.append(f"Carta longa demais: {words} palavras (máximo {MAX_LETTER_WORDS}).")
    for label, text in (("saudação", plan.greeting), ("fecho", plan.closing)):
        stripped = text
        for token in allowed.split():
            stripped = stripped.replace(token, "")
        if NUMBER.search(stripped):
            v.errors.append(f"{label} não deve conter números.")
    if not 1 <= len(plan.paragraphs) <= 5:
        v.errors.append("A carta deve ter de 1 a 5 parágrafos.")
    return v


def generate_letter(
    conn: sqlite3.Connection, gateway: LLMGateway, job_id: int, out_base: Path, use_llm: bool = True
) -> GeneratedDocument:
    from .render import render_letter_docx, render_letter_markdown, render_letter_pdf

    version, profile = require_profile(conn)
    contact = load_contact(conn)
    gateway.forbidden = contact_terms(contact)
    row = get_job(conn, job_id)
    job = row_to_posting(row)
    req = _job_requirements(conn, job, job_id, profile)
    language = document_language(job, profile)

    plan, generator = deterministic_letter(profile, job, req, language), "deterministic"
    validation = validate_letter(plan, profile, job)
    if use_llm and gateway.available:
        user = (
            f"Target language: {LANG_NAMES.get(language, 'English')}\n\n"
            f"Candidate facts (id: text):\n{facts_block(profile.facts())}\n\n"
            f"Job requirements (extracted): {req.model_dump_json()}\n\n"
            f"{job_block(job.title, job.company, job.location, job.description_text[:12000])}"
        )
        try:
            candidate = gateway.generate(
                "cover_letter", CoverLetterPlan, COVER_LETTER, user, VERSIONS["cover_letter"]
            )
            check = validate_letter(candidate, profile, job)
            if not check.ok:
                candidate = gateway.generate(
                    "cover_letter",
                    CoverLetterPlan,
                    COVER_LETTER,
                    user
                    + "\n\nYour previous letter was rejected by the fact checker. Fix:\n- "
                    + "\n- ".join(check.errors),
                    VERSIONS["cover_letter"],
                )
                check = validate_letter(candidate, profile, job)
            if check.ok:
                plan, validation = candidate, check
                generator = f"llm:{gateway.settings.model_for('cover_letter')}"
            else:
                validation.warnings.append(
                    "Carta da IA rejeitada pelo validador; usada a versão determinística. "
                    "Erros: " + " | ".join(check.errors[:5])
                )
        except LLMError as exc:
            validation.warnings.append(f"IA indisponível ({exc}); usada a versão determinística.")
    if generator == "deterministic":
        own = deterministic_language(language, profile, validation)
        if own != language:
            language = own
            plan = deterministic_letter(profile, job, req, language)

    document = LetterDocument(
        language=language,
        name=contact.name,
        contact_line=contact_line(contact),
        date=datetime.now(UTC).date().isoformat(),
        recipient=job.company,
        greeting=plan.greeting,
        paragraphs=[p.text for p in plan.paragraphs],
        closing=plan.closing,
    )
    out = _out_dir(out_base, job_id, job.company)
    paths = {
        "md": str(out / "carta.md"),
        "pdf": str(out / "carta.pdf"),
        "docx": str(out / "carta.docx"),
    }
    Path(paths["md"]).write_text(render_letter_markdown(document), encoding="utf-8")
    render_letter_pdf(document, Path(paths["pdf"]))
    render_letter_docx(document, Path(paths["docx"]))
    doc_id = _store_document(
        conn, job_id, "cover_letter", version, plan, validation, paths, generator
    )
    return GeneratedDocument(doc_id, paths, generator, validation)


def _store_document(conn, job_id, kind, version, plan, validation, paths, generator) -> int:  # noqa: ANN001
    cur = conn.execute(
        "INSERT INTO documents (job_id, kind, profile_version, plan, validation, paths, status,"
        " generator, created_at) VALUES (?,?,?,?,?,?, 'draft', ?, ?)",
        (
            job_id,
            kind,
            version,
            db.dumps(plan),
            db.dumps(validation.as_dict()),
            db.dumps(paths),
            generator,
            db.now(),
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def latest_document(conn: sqlite3.Connection, job_id: int, kind: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM documents WHERE job_id = ? AND kind = ? ORDER BY id DESC LIMIT 1",
        (job_id, kind),
    ).fetchone()
