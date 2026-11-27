"""Render resumes and cover letters to Markdown, PDF (Typst) and DOCX.

ATS rules shared by every format: A4, single column, real selectable text, standard
section headings, no tables/columns/images/icons, simple bullets, name at the top,
contact line as plain text, empty sections omitted, dates exactly as given.

User text reaches Typst only as JSON data through `sys.inputs`; the templates read it
with `json(...)` and place the strings as text, so it is always displayed literally and
never evaluated as Typst markup or code.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import typst
from docx import Document
from docx.document import Document as DocxDocument
from docx.shared import Mm

from nextrampo_local.models import LetterDocument, ResumeDocument, ResumeEntry

TEMPLATES_DIR = Path(__file__).parent / "templates"
SEP = " · "
DASH = " — "

SECTION_TITLES: dict[str, dict[str, str]] = {
    "pt": {
        "summary": "Resumo",
        "skills": "Competências",
        "experience": "Experiência",
        "projects": "Projetos",
        "education": "Formação",
        "certifications": "Certificações",
        "languages": "Idiomas",
    },
    "en": {
        "summary": "Summary",
        "skills": "Skills",
        "experience": "Experience",
        "projects": "Projects",
        "education": "Education",
        "certifications": "Certifications",
        "languages": "Languages",
    },
    "es": {
        "summary": "Resumen",
        "skills": "Competencias",
        "experience": "Experiencia",
        "projects": "Proyectos",
        "education": "Formación",
        "certifications": "Certificaciones",
        "languages": "Idiomas",
    },
}

_DOCX_LANG = {"pt": "pt-BR", "en": "en-US", "es": "es-ES"}


# --------------------------------------------------------------------------- normalization


def _lang_key(language: str) -> str:
    """'pt-BR' -> 'pt'; lowercase primary subtag."""
    return re.split(r"[-_]", (language or "").strip().lower(), maxsplit=1)[0]


def section_titles(language: str) -> dict[str, str]:
    """Localized section headings; unknown languages fall back to English."""
    return SECTION_TITLES.get(_lang_key(language), SECTION_TITLES["en"])


def _text_lang(language: str) -> str:
    """A language code Typst accepts (ISO 639, 2-3 letters); anything else -> 'en'."""
    key = _lang_key(language)
    return key if re.fullmatch(r"[a-z]{2,3}", key) else "en"


def _line(value: str) -> str:
    """Single-line field: collapse every run of whitespace into one space."""
    return " ".join((value or "").split())


def _items(values: Iterable[str]) -> list[str]:
    return [v for v in (_line(x) for x in values) if v]


def _paragraphs(values: Iterable[str]) -> list[str]:
    """Split on blank lines; collapse whitespace inside each paragraph; drop empties."""
    out: list[str] = []
    for value in values:
        text = (value or "").replace("\r\n", "\n").replace("\r", "\n")
        out.extend(_items(re.split(r"\n\s*\n", text)))
    return out


def _lines(value: str) -> list[str]:
    """Keep line structure (e.g. a recipient block); collapse whitespace per line."""
    return _items((value or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"))


@dataclass(frozen=True)
class _Entry:
    heading: str
    meta: str
    bullets: list[str]


@dataclass(frozen=True)
class _Section:
    key: str
    title: str
    kind: str  # text | inline | list | entries
    items: list[Any] = field(default_factory=list)


def _entry(entry: ResumeEntry) -> _Entry | None:
    heading = DASH.join(_items([entry.title, entry.organization]))
    meta = SEP.join(_items([entry.location, entry.period]))
    if not heading:  # never emit an empty heading
        heading, meta = meta, ""
    bullets = _items(entry.bullets)
    if not heading and not bullets:
        return None
    return _Entry(heading, meta, bullets)


def _entries(entries: Iterable[ResumeEntry]) -> list[_Entry]:
    return [e for e in (_entry(x) for x in entries) if e is not None]


def _resume_sections(doc: ResumeDocument) -> list[_Section]:
    t = section_titles(doc.language)
    candidates = [
        _Section("summary", t["summary"], "text", _paragraphs([doc.summary])),
        _Section("skills", t["skills"], "inline", _items(doc.skills)),
        _Section("experience", t["experience"], "entries", _entries(doc.experiences)),
        _Section("projects", t["projects"], "entries", _entries(doc.projects)),
        _Section("education", t["education"], "entries", _entries(doc.education)),
        _Section("certifications", t["certifications"], "list", _items(doc.certifications)),
        _Section("languages", t["languages"], "list", _items(doc.languages)),
    ]
    return [s for s in candidates if s.items]


# --------------------------------------------------------------------------- markdown


def _md_entry(entry: _Entry) -> list[str]:
    blocks: list[str] = []
    if entry.heading:
        blocks.append(f"### {entry.heading}")
    if entry.meta:
        blocks.append(entry.meta)
    if entry.bullets:
        blocks.append("\n".join(f"- {b}" for b in entry.bullets))
    return blocks


def render_resume_markdown(doc: ResumeDocument) -> str:
    """Plain, deterministic Markdown (used for diffs); empty sections omitted."""
    blocks: list[str] = []
    if name := _line(doc.name):
        blocks.append(f"# {name}")
    if headline := _line(doc.headline):
        blocks.append(headline)
    if contact := SEP.join(_items(doc.contact_line)):
        blocks.append(contact)
    for section in _resume_sections(doc):
        blocks.append(f"## {section.title}")
        if section.kind == "text":
            blocks.extend(section.items)
        elif section.kind == "entries":
            for entry in section.items:
                blocks.extend(_md_entry(entry))
        else:  # inline and list: one item per line keeps diffs readable
            blocks.append("\n".join(f"- {item}" for item in section.items))
    return "\n\n".join(blocks) + "\n"


def render_letter_markdown(doc: LetterDocument) -> str:
    """Plain, deterministic Markdown for a cover letter; empty parts omitted."""
    blocks: list[str] = []
    name = _line(doc.name)
    if name:
        blocks.append(f"# {name}")
    if contact := SEP.join(_items(doc.contact_line)):
        blocks.append(contact)
    if date := _line(doc.date):
        blocks.append(date)
    if recipient := _lines(doc.recipient):
        blocks.append("\n".join(recipient))
    if greeting := _line(doc.greeting):
        blocks.append(greeting)
    blocks.extend(_paragraphs(doc.paragraphs))
    signature = _items([doc.closing, doc.name])
    if signature:
        blocks.append("\n".join(signature))
    return "\n\n".join(blocks) + "\n"


# --------------------------------------------------------------------------- pdf (typst)


def _compile_pdf(template: str, payload: dict[str, Any], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf = typst.compile(
        TEMPLATES_DIR / template,
        root=TEMPLATES_DIR,
        ignore_system_fonts=True,
        format="pdf",
        sys_inputs={"data": json.dumps(payload, ensure_ascii=False)},
        pdf_tags=True,
    )
    path.write_bytes(pdf)
    return path


def _section_payload(section: _Section) -> dict[str, Any]:
    items = section.items
    if section.kind == "entries":
        items = [{"heading": e.heading, "meta": e.meta, "bullets": e.bullets} for e in items]
    return {"title": section.title, "kind": section.kind, "items": items}


def render_resume_pdf(doc: ResumeDocument, path: Path) -> Path:
    """Compile the resume to an ATS-friendly, tagged A4 PDF at `path`."""
    name = _line(doc.name)
    payload = {
        "lang": _text_lang(doc.language),
        "name": name,
        "authors": [name] if name else [],
        "headline": _line(doc.headline),
        "contact": SEP.join(_items(doc.contact_line)),
        "separator": SEP,
        "sections": [_section_payload(s) for s in _resume_sections(doc)],
    }
    return _compile_pdf("resume.typ", payload, path)


def render_letter_pdf(doc: LetterDocument, path: Path) -> Path:
    """Compile the cover letter to a tagged A4 PDF at `path`."""
    name = _line(doc.name)
    payload = {
        "lang": _text_lang(doc.language),
        "name": name,
        "authors": [name] if name else [],
        "contact": SEP.join(_items(doc.contact_line)),
        "date": _line(doc.date),
        "recipient": _lines(doc.recipient),
        "greeting": _line(doc.greeting),
        "paragraphs": _paragraphs(doc.paragraphs),
        "closing": _line(doc.closing),
    }
    return _compile_pdf("letter.typ", payload, path)


# --------------------------------------------------------------------------- docx


def _new_docx(language: str, name: str) -> DocxDocument:
    document = Document()
    for section in document.sections:
        section.page_width, section.page_height = Mm(210), Mm(297)
        section.left_margin = section.right_margin = Mm(18)
        section.top_margin = section.bottom_margin = Mm(16)
    props = document.core_properties
    props.title = name
    props.author = name
    props.last_modified_by = name
    props.language = _DOCX_LANG.get(_lang_key(language), _text_lang(language))
    return document


def _save_docx(document: DocxDocument, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(path))
    return path


def render_resume_docx(doc: ResumeDocument, path: Path) -> Path:
    """Write the resume as a single-column DOCX using only built-in styles."""
    name = _line(doc.name)
    document = _new_docx(doc.language, name)
    if name:
        document.add_paragraph(name, style="Title")
    if headline := _line(doc.headline):
        document.add_paragraph(headline, style="Normal")
    if contact := SEP.join(_items(doc.contact_line)):
        document.add_paragraph(contact, style="Normal")
    for section in _resume_sections(doc):
        document.add_heading(section.title, level=1)
        if section.kind == "text":
            for paragraph in section.items:
                document.add_paragraph(paragraph, style="Normal")
        elif section.kind == "inline":
            document.add_paragraph(SEP.join(section.items), style="Normal")
        elif section.kind == "list":
            for item in section.items:
                document.add_paragraph(item, style="List Bullet")
        else:
            for entry in section.items:
                if entry.heading:
                    document.add_heading(entry.heading, level=2)
                if entry.meta:
                    document.add_paragraph(entry.meta, style="Normal")
                for bullet in entry.bullets:
                    document.add_paragraph(bullet, style="List Bullet")
    return _save_docx(document, path)


def render_letter_docx(doc: LetterDocument, path: Path) -> Path:
    """Write the cover letter as a single-column DOCX using only built-in styles."""
    name = _line(doc.name)
    document = _new_docx(doc.language, name)
    if name:
        document.add_paragraph(name, style="Title")
    if contact := SEP.join(_items(doc.contact_line)):
        document.add_paragraph(contact, style="Normal")
    if date := _line(doc.date):
        document.add_paragraph(date, style="Normal")
    if recipient := _lines(doc.recipient):
        run = document.add_paragraph(style="Normal").add_run(recipient[0])
        for line in recipient[1:]:
            run.add_break()
            run.add_text(line)
    if greeting := _line(doc.greeting):
        document.add_paragraph(greeting, style="Normal")
    for paragraph in _paragraphs(doc.paragraphs):
        document.add_paragraph(paragraph, style="Normal")
    if closing := _line(doc.closing):
        document.add_paragraph(closing, style="Normal")
    if name:
        document.add_paragraph(name, style="Normal")
    return _save_docx(document, path)
