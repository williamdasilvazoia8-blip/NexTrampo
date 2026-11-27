from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfReader

from nextrampo_local.models import LetterDocument, ResumeDocument, ResumeEntry
from nextrampo_local.render import (
    SECTION_TITLES,
    render_letter_docx,
    render_letter_markdown,
    render_letter_pdf,
    render_resume_docx,
    render_resume_markdown,
    render_resume_pdf,
    section_titles,
)

INJECTION = "#set page(width: 1cm) *bold* $x$ \\ <script>"


# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def resume_pt() -> ResumeDocument:
    return ResumeDocument(
        language="pt",
        name="Maria da Conceição Araújo",
        headline="Engenheira de Dados Sênior",
        contact_line=["maria@example.com", "+55 11 99999-0000", "São Paulo, SP"],
        summary="Engenheira de dados com 8 anos de experiência em pipelines e governança.",
        skills=["Python", "SQL", "Apache Spark", "dbt"],
        experiences=[
            ResumeEntry(
                title="Engenheira de Dados",
                organization="Ação Logística S.A.",
                location="São Paulo, SP",
                period="2021-03 – atual",
                bullets=[
                    "Reduzi o custo de processamento em 40% migrando pipelines para Spark.",
                    "Implantei monitoramento de qualidade de dados com dbt e alertas automáticos.",
                    INJECTION,
                ],
            ),
            ResumeEntry(
                title="Analista de Dados",
                organization="Varejo Brasil",
                location="Campinas, SP",
                period="2017-01 – 2021-02",
                bullets=["Automatizei relatórios gerenciais em SQL e Python."],
            ),
        ],
        projects=[
            ResumeEntry(
                title="Painel de Ação Social",
                bullets=["Dashboard público com dados de programas sociais."],
            )
        ],
        education=[
            ResumeEntry(
                title="Bacharelado em Ciência da Computação",
                organization="Universidade de São Paulo",
                period="2012 – 2016",
            )
        ],
        certifications=[],
        languages=["Português (nativo)", "Inglês (fluente)"],
    )


@pytest.fixture
def resume_en() -> ResumeDocument:
    return ResumeDocument(
        language="en",
        name="John Smith",
        headline="Backend Engineer",
        contact_line=["john@example.com", "Remote"],
        summary="Backend engineer focused on reliable APIs.",
        skills=["Go", "PostgreSQL", "Kubernetes"],
        experiences=[
            ResumeEntry(
                title="Software Engineer",
                organization="Acme Corp",
                location="Austin, TX",
                period="2019-05 – 2024-01",
                bullets=["Cut p99 latency by 35% by redesigning the caching layer."],
            )
        ],
        education=[ResumeEntry(title="BSc Computer Science", organization="UT Austin")],
        certifications=["CKA – Certified Kubernetes Administrator"],
        languages=["English (native)", "Spanish (intermediate)"],
    )


@pytest.fixture
def letter() -> LetterDocument:
    return LetterDocument(
        language="pt",
        name="Maria da Conceição Araújo",
        contact_line=["maria@example.com", "São Paulo, SP"],
        date="27 de novembro de 2026",
        recipient="Equipe de Recrutamento\nAção Logística S.A.",
        greeting="Prezada equipe de recrutamento,",
        paragraphs=[
            "Escrevo para me candidatar à vaga de Engenheira de Dados.",
            "Nos últimos anos reduzi custos de processamento em 40% com Spark.",
            "Tenho interesse em contribuir com a área de dados da empresa.",
        ],
        closing="Atenciosamente,",
    )


# --------------------------------------------------------------------------- helpers


def _pdf_text(path: Path) -> str:
    reader = PdfReader(path)
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    return unicodedata.normalize("NFC", text)


def _squash(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", value)).strip()


def _nows(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", value))


def _contains(haystack: str, needle: str) -> bool:
    return _squash(needle) in _squash(haystack) or _nows(needle) in _nows(haystack)


def _assert_all_in(haystack: str, needles: list[str]) -> None:
    missing = [n for n in needles if not _contains(haystack, n)]
    assert not missing, f"missing from output: {missing}"


def _lines(text: str) -> set[str]:
    return {_squash(line) for line in text.splitlines()}


def _resume_texts(doc: ResumeDocument) -> list[str]:
    texts = [doc.name, doc.headline, *doc.skills, *doc.certifications, *doc.languages]
    for entry in [*doc.experiences, *doc.projects, *doc.education]:
        texts += [entry.title, entry.organization, entry.period, *entry.bullets]
    return [t for t in texts if t]


# --------------------------------------------------------------------------- section titles


def test_section_titles_per_language() -> None:
    keys = {
        "summary",
        "skills",
        "experience",
        "projects",
        "education",
        "certifications",
        "languages",
    }
    assert set(SECTION_TITLES) == {"pt", "en", "es"}
    for titles in SECTION_TITLES.values():
        assert set(titles) == keys
    assert SECTION_TITLES["pt"]["experience"] == "Experiência"
    assert SECTION_TITLES["es"]["skills"] == "Competencias"
    assert section_titles("de") == SECTION_TITLES["en"]
    assert section_titles("") == SECTION_TITLES["en"]
    assert section_titles("pt-BR") == SECTION_TITLES["pt"]


# --------------------------------------------------------------------------- pdf


def test_resume_pdf_portuguese(resume_pt: ResumeDocument, tmp_path: Path) -> None:
    out = render_resume_pdf(resume_pt, tmp_path / "nested" / "dir" / "cv.pdf")
    assert out == tmp_path / "nested" / "dir" / "cv.pdf"
    assert out.read_bytes().startswith(b"%PDF")

    text = _pdf_text(out)
    titles = SECTION_TITLES["pt"]
    headings = [titles[k] for k in titles if k != "certifications"]
    _assert_all_in(text, _resume_texts(resume_pt))
    _assert_all_in(text, headings)
    _assert_all_in(text, ["Experiência", "São Paulo", "Ação", "Conceição", "Competências"])
    _assert_all_in(text, ["maria@example.com · +55 11 99999-0000 · São Paulo, SP"])
    # empty section omitted
    assert "Certificações" not in text


def test_resume_pdf_english(resume_en: ResumeDocument, tmp_path: Path) -> None:
    out = render_resume_pdf(resume_en, tmp_path / "cv-en.pdf")
    text = _pdf_text(out)
    titles = SECTION_TITLES["en"]
    _assert_all_in(text, [titles[k] for k in titles if k != "projects"])
    _assert_all_in(text, _resume_texts(resume_en))
    assert "Projects" not in _lines(text)
    assert "Experiência" not in text


def test_resume_pdf_is_a4_single_page_and_tagged(resume_pt: ResumeDocument, tmp_path: Path) -> None:
    reader = PdfReader(render_resume_pdf(resume_pt, tmp_path / "cv.pdf"))
    # the injection bullet did not resize the page: still one A4 page
    assert len(reader.pages) == 1
    box = reader.pages[0].mediabox
    assert float(box.width) == pytest.approx(595.28, abs=1)
    assert float(box.height) == pytest.approx(841.89, abs=1)
    root = reader.trailer["/Root"]
    assert "/StructTreeRoot" in root
    assert root["/MarkInfo"]["/Marked"]
    assert root["/Lang"] == "pt"
    assert reader.metadata.title == resume_pt.name


def test_resume_pdf_is_reproducible(resume_pt: ResumeDocument, tmp_path: Path) -> None:
    a = render_resume_pdf(resume_pt, tmp_path / "a.pdf").read_bytes()
    b = render_resume_pdf(resume_pt, tmp_path / "b.pdf").read_bytes()
    assert a == b


def test_pdf_injection_is_rendered_literally(tmp_path: Path) -> None:
    doc = ResumeDocument(
        language="en",
        name='#import "evil.typ": * <b>Name</b>',
        headline="*not bold* _not italic_ `raw`",
        summary='#eval("1 + 1") #read("/etc/passwd") = not a heading',
        skills=["C#", "$a^2$", "@ref"],
        experiences=[ResumeEntry(title="Dev", organization="#{1 + 1}", bullets=[INJECTION])],
    )
    out = render_resume_pdf(doc, tmp_path / "inj.pdf")
    text = _pdf_text(out)
    _assert_all_in(
        text,
        [
            INJECTION,
            '#import "evil.typ": * <b>Name</b>',
            "*not bold* _not italic_ `raw`",
            '#eval("1 + 1") #read("/etc/passwd") = not a heading',
            "C# · $a^2$ · @ref",
            "Dev — #{1 + 1}",
        ],
    )
    assert "root:" not in text
    assert len(PdfReader(out).pages) == 1


def test_minimal_resume_renders(tmp_path: Path) -> None:
    doc = ResumeDocument(
        language="xx-weird",
        name="Ana",
        skills=["  ", ""],
        experiences=[ResumeEntry(title="", period="2020", bullets=["", "Did things."])],
    )
    text = _pdf_text(render_resume_pdf(doc, tmp_path / "min.pdf"))
    _assert_all_in(text, ["Ana", "Experience", "2020", "Did things."])
    assert "Skills" not in text
    assert render_resume_markdown(doc) == "# Ana\n\n## Experience\n\n### 2020\n\n- Did things.\n"


def test_letter_pdf(letter: LetterDocument, tmp_path: Path) -> None:
    out = render_letter_pdf(letter, tmp_path / "letters" / "carta.pdf")
    assert out.read_bytes().startswith(b"%PDF")
    text = _pdf_text(out)
    _assert_all_in(
        text,
        [
            letter.name,
            letter.date,
            "Equipe de Recrutamento",
            "Ação Logística S.A.",
            letter.greeting,
            *letter.paragraphs,
            letter.closing,
        ],
    )
    assert _squash(text).endswith(f"{letter.closing} {letter.name}")


# --------------------------------------------------------------------------- docx


def test_resume_docx(resume_pt: ResumeDocument, tmp_path: Path) -> None:
    out = render_resume_docx(resume_pt, tmp_path / "docx" / "cv.docx")
    document = Document(str(out))
    assert not document.tables
    paragraphs = [(p.style.name, p.text) for p in document.paragraphs]
    by_style: dict[str, list[str]] = {}
    for style, text in paragraphs:
        by_style.setdefault(style, []).append(text)

    titles = SECTION_TITLES["pt"]
    assert by_style["Title"] == [resume_pt.name]
    assert by_style["Heading 1"] == [titles[k] for k in titles if k != "certifications"]
    assert "Engenheira de Dados — Ação Logística S.A." in by_style["Heading 2"]
    bullets = by_style["List Bullet"]
    for entry in [*resume_pt.experiences, *resume_pt.projects]:
        for bullet in entry.bullets:
            assert bullet in bullets
    assert "Português (nativo)" in bullets
    assert "Python · SQL · Apache Spark · dbt" in by_style["Normal"]
    assert "São Paulo, SP · 2021-03 – atual" in by_style["Normal"]
    assert document.core_properties.author == resume_pt.name
    assert document.core_properties.language == "pt-BR"
    section = document.sections[0]
    assert round(section.page_width.mm) == 210
    assert round(section.page_height.mm) == 297


def test_letter_docx(letter: LetterDocument, tmp_path: Path) -> None:
    document = Document(str(render_letter_docx(letter, tmp_path / "carta.docx")))
    texts = [p.text for p in document.paragraphs]
    assert texts[0] == letter.name
    assert document.paragraphs[0].style.name == "Title"
    for expected in [letter.greeting, *letter.paragraphs, letter.closing, letter.date]:
        assert expected in texts
    assert texts[-1] == letter.name
    assert "Equipe de Recrutamento\nAção Logística S.A." in texts


# --------------------------------------------------------------------------- markdown


def test_resume_markdown_deterministic_and_localized(
    resume_pt: ResumeDocument, resume_en: ResumeDocument
) -> None:
    md_pt = render_resume_markdown(resume_pt)
    assert md_pt == render_resume_markdown(resume_pt.model_copy(deep=True))
    assert md_pt.startswith("# Maria da Conceição Araújo\n")
    assert "## Experiência" in md_pt
    assert "## Certificações" not in md_pt
    assert "### Engenheira de Dados — Ação Logística S.A." in md_pt
    assert f"- {INJECTION}\n" in md_pt

    md_en = render_resume_markdown(resume_en)
    assert md_en == render_resume_markdown(resume_en)
    for title in SECTION_TITLES["en"].values():
        if title == "Projects":
            assert "## Projects" not in md_en
        else:
            assert f"## {title}\n" in md_en
    assert "Experiência" not in md_en
    assert md_en.endswith("\n") and not md_en.endswith("\n\n")


def test_letter_markdown(letter: LetterDocument) -> None:
    md = render_letter_markdown(letter)
    assert md == render_letter_markdown(letter.model_copy(deep=True))
    for expected in [letter.greeting, *letter.paragraphs, letter.closing, letter.date]:
        assert expected in md
    assert md.startswith(f"# {letter.name}\n")
    assert md.endswith(f"{letter.closing}\n{letter.name}\n")
