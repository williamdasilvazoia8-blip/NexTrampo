"""Domain schemas shared by every module (Pydantic v2).

The candidate profile is the single source of truth: every fact has a stable id
that generated documents must cite. Contact data lives in `Contact`, stored apart
from the profile, and is never sent to an LLM.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- profile


class Bullet(Strict):
    id: str
    text: str
    skills: list[str] = Field(default_factory=list)


class Experience(Strict):
    id: str
    company: str
    title: str
    start: str | None = Field(default=None, description="YYYY-MM")
    end: str | None = Field(default=None, description="YYYY-MM; null = current job")
    location: str | None = None
    bullets: list[Bullet] = Field(default_factory=list)


class Education(Strict):
    id: str
    institution: str
    degree: str
    field: str | None = None
    start: str | None = None
    end: str | None = None


class Skill(Strict):
    id: str
    name: str
    years: float | None = None
    level: str | None = Field(default=None, description="basic | intermediate | advanced")


class Project(Strict):
    id: str
    name: str
    description: str
    skills: list[str] = Field(default_factory=list)
    url: str | None = None


class Certification(Strict):
    id: str
    name: str
    issuer: str | None = None
    year: int | None = None


class Language(Strict):
    id: str
    name: str
    code: str = Field(description="ISO 639-1, e.g. pt, en, es")
    level: str = Field(description="basic | intermediate | advanced | fluent | native")


class MarketPreference(Strict):
    code: str = Field(description="BR, REMOTE_GLOBAL, US, PT ...")
    countries: list[str] = Field(default_factory=list, description="ISO-3166 alpha-2")
    cities: list[str] = Field(default_factory=list)
    work_modes: list[str] = Field(default_factory=lambda: ["remote", "hybrid", "onsite"])
    salary_min: float | None = None
    currency: str | None = None
    salary_period: str = "month"
    contract_types: list[str] = Field(
        default_factory=list, description="employee | contractor | internship | temporary"
    )
    document_language: str = "pt"


class Preferences(Strict):
    target_titles: list[str] = Field(default_factory=list)
    seniority: list[str] = Field(
        default_factory=list, description="intern | junior | mid | senior | lead"
    )
    markets: list[MarketPreference] = Field(default_factory=list)
    excluded_companies: list[str] = Field(default_factory=list)
    excluded_keywords: list[str] = Field(default_factory=list)
    willing_to_relocate: bool = False


class Eligibility(Strict):
    work_authorizations: list[str] = Field(
        default_factory=list, description="Countries (alpha-2) where the candidate may work"
    )
    needs_visa_sponsorship: bool = False
    professional_registrations: list[str] = Field(default_factory=list)


class Contact(Strict):
    name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    links: list[str] = Field(default_factory=list)


class Profile(Strict):
    headline: str = ""
    summary: str = ""
    experiences: list[Experience] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    skills: list[Skill] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    certifications: list[Certification] = Field(default_factory=list)
    languages: list[Language] = Field(default_factory=list)
    preferences: Preferences = Field(default_factory=Preferences)
    eligibility: Eligibility = Field(default_factory=Eligibility)

    def facts(self) -> dict[str, str]:
        """Every citable fact: id -> text. The summary is fact `summary`."""
        out: dict[str, str] = {}
        if self.summary:
            out["summary"] = self.summary
        if self.headline:
            out["headline"] = self.headline
        for exp in self.experiences:
            out[exp.id] = f"{exp.title} — {exp.company}"
            for b in exp.bullets:
                out[b.id] = b.text
        for s in self.skills:
            out[s.id] = s.name
        for p in self.projects:
            out[p.id] = f"{p.name}: {p.description}"
        for c in self.certifications:
            out[c.id] = c.name + (f" ({c.issuer})" if c.issuer else "")
        for e in self.education:
            out[e.id] = f"{e.degree} — {e.institution}"
        for lang in self.languages:
            out[lang.id] = f"{lang.name} ({lang.level})"
        return out


# --------------------------------------------------------------------------- jobs


class JobPosting(BaseModel):
    """Normalized posting produced by every source connector."""

    source: str
    external_id: str
    url: str
    apply_url: str | None = None
    company: str
    title: str
    description_text: str = ""
    location: str | None = None
    countries: list[str] = Field(default_factory=list)
    work_mode: str | None = None  # remote | hybrid | onsite
    employment_type: str | None = None  # employee | contractor | internship | temporary
    seniority: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None  # hour | month | year
    posted_at: str | None = None  # ISO date
    valid_through: str | None = None  # ISO date
    language: str | None = None
    attribution: str | None = None


class Requirement(Strict):
    name: str
    evidence: str = Field(description="Literal quote copied from the posting")


class LanguageRequirement(Strict):
    code: str = Field(description="ISO 639-1")
    level: str | None = None
    required: bool = True
    evidence: str


class JobRequirements(Strict):
    must_have: list[Requirement] = Field(default_factory=list)
    nice_to_have: list[Requirement] = Field(default_factory=list)
    min_years_experience: float | None = None
    years_evidence: str | None = None
    seniority: str | None = None
    languages: list[LanguageRequirement] = Field(default_factory=list)
    work_mode: str | None = None
    requires_work_authorization_in: list[str] = Field(default_factory=list)
    visa_sponsorship: bool | None = None
    required_registrations: list[str] = Field(default_factory=list)
    suspicious_instructions: bool = False


class TransferableItem(Strict):
    gap: str
    supporting_fact_ids: list[str]
    rationale: str
    strength: str = Field(description="weak | moderate | strong")


class TransferableAnalysis(Strict):
    items: list[TransferableItem] = Field(default_factory=list)


class ScoreComponent(BaseModel):
    key: str
    label: str
    weight: float
    value: float | None  # 0..1, None = unknown
    detail: str


class Gap(BaseModel):
    name: str
    kind: str  # compensable | missing
    note: str = ""


class MatchResult(BaseModel):
    score: int
    confidence: float
    label: str
    components: list[ScoreComponent]
    relevance: float | None = None
    blockers: list[str]
    gaps: list[Gap]
    extractor: str


# --------------------------------------------------------------------------- documents


class PlanItem(Strict):
    text: str
    source_fact_ids: list[str]


class PlanExperience(Strict):
    experience_id: str
    bullets: list[PlanItem]


class ResumePlan(Strict):
    summary: list[PlanItem] = Field(default_factory=list)
    skills_order: list[str] = Field(default_factory=list, description="Skill ids")
    experiences: list[PlanExperience] = Field(default_factory=list)
    project_ids: list[str] = Field(default_factory=list)


class CoverLetterPlan(Strict):
    greeting: str
    paragraphs: list[PlanItem]
    closing: str


class ResumeEntry(BaseModel):
    title: str
    organization: str = ""
    location: str = ""
    period: str = ""
    bullets: list[str] = Field(default_factory=list)


class ResumeDocument(BaseModel):
    language: str = "pt"
    name: str = ""
    headline: str = ""
    contact_line: list[str] = Field(default_factory=list)
    summary: str = ""
    skills: list[str] = Field(default_factory=list)
    experiences: list[ResumeEntry] = Field(default_factory=list)
    projects: list[ResumeEntry] = Field(default_factory=list)
    education: list[ResumeEntry] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)


class LetterDocument(BaseModel):
    language: str = "pt"
    name: str = ""
    contact_line: list[str] = Field(default_factory=list)
    date: str = ""
    recipient: str = ""
    greeting: str = ""
    paragraphs: list[str] = Field(default_factory=list)
    closing: str = ""
