from __future__ import annotations

import pytest

from nextrampo_local import db
from nextrampo_local.config import DEFAULT_WEIGHTS, Settings
from nextrampo_local.llm import LLMGateway
from nextrampo_local.llm.fake import FakeProvider
from nextrampo_local.models import Contact, JobPosting, Profile

PROFILE = {
    "headline": "Desenvolvedora Backend Python",
    "summary": "Desenvolvedora backend com 6 anos de experiência em Python e APIs.",
    "experiences": [
        {
            "id": "x",
            "company": "Fintech Aurora",
            "title": "Desenvolvedora Backend Sênior",
            "start": "2021-01",
            "end": None,
            "location": "São Paulo, Brasil",
            "bullets": [
                {"id": "x", "text": "Reduzi o tempo de resposta da API de pagamentos em 40%."},
                {"id": "x", "text": "Migrei serviços Django para PostgreSQL 15 com zero downtime."},
                {"id": "x", "text": "Organizei o rodízio de plantão do time."},
            ],
        },
        {
            "id": "x",
            "company": "Loja Boreal",
            "title": "Desenvolvedora Python",
            "start": "2018-06",
            "end": "2020-12",
            "bullets": [
                {"id": "x", "text": "Criei integrações REST com transportadoras usando Python."},
                {"id": "x", "text": "Automatizei relatórios de estoque com Pandas."},
            ],
        },
    ],
    "education": [
        {"id": "x", "institution": "USP", "degree": "Bacharelado", "field": "Computação",
         "end": "2018"}
    ],
    "skills": [
        {"id": "x", "name": "Python", "years": 6},
        {"id": "x", "name": "django", "years": 4},
        {"id": "x", "name": "Postgres", "years": 4},
        {"id": "x", "name": "Pandas"},
        {"id": "x", "name": "AWS", "years": 2},
    ],
    "projects": [
        {"id": "x", "name": "Fila de tarefas", "description": "Biblioteca open-source em Python e Redis."}
    ],
    "languages": [
        {"id": "x", "name": "Português", "code": "pt", "level": "native"},
        {"id": "x", "name": "Inglês", "code": "en", "level": "advanced"},
    ],
    "preferences": {
        "target_titles": ["Desenvolvedora Backend", "Backend Engineer"],
        "seniority": ["senior"],
        "markets": [
            {"code": "BR", "countries": ["BR"], "cities": ["São Paulo"],
             "work_modes": ["remote", "hybrid"], "salary_min": 12000, "currency": "BRL",
             "salary_period": "month", "contract_types": ["employee", "contractor"]},
            {"code": "REMOTE_GLOBAL", "work_modes": ["remote"], "salary_min": 70000,
             "currency": "USD", "salary_period": "year", "document_language": "en"},
        ],
    },
    "eligibility": {"work_authorizations": ["BR"], "needs_visa_sponsorship": True},
}

JOB_TEXT = """Sobre a vaga
Buscamos pessoa desenvolvedora backend para o time de pagamentos.

Requisitos:
- Experiência sólida com Python e Django
- Banco de dados PostgreSQL
- 5+ anos de experiência com desenvolvimento backend
- Inglês avançado

Diferenciais:
- Kubernetes
- AWS

Trabalho 100% remoto.
"""


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / "test.db")
    yield connection
    connection.close()


@pytest.fixture
def settings(tmp_path):
    return Settings(
        home=tmp_path,
        provider="fake",
        model="claude-opus-5-5",
        monthly_budget_usd=5.0,
        prices={"claude-opus-5-5": (4.0, 20.0)},
        weights=dict(DEFAULT_WEIGHTS),
        llm_daily_limit=20,
        llm_min_prescore=0,
        applications_daily_limit=2,
    )


@pytest.fixture
def fake():
    return FakeProvider()


@pytest.fixture
def gateway(conn, settings, fake):
    return LLMGateway(conn, settings, fake)


@pytest.fixture
def no_llm(conn, settings):
    return LLMGateway(conn, settings, None)


@pytest.fixture
def profile_obj():
    from nextrampo_local.profile import normalize_profile

    return normalize_profile(Profile.model_validate(PROFILE))


@pytest.fixture
def contact():
    return Contact(name="Maria Souza", email="maria.souza@example.com", phone="+55 11 91234-5678",
                   location="São Paulo", links=["https://github.com/mariasouza"])


@pytest.fixture
def job():
    return JobPosting(
        source="greenhouse", external_id="101", url="https://boards.greenhouse.io/acme/jobs/101",
        company="Acme Pagamentos", title="Desenvolvedora Backend Python Sênior",
        description_text=JOB_TEXT, location="São Paulo, Brasil", countries=["BR"],
        work_mode="remote", employment_type="employee", seniority="senior",
        salary_min=13000, salary_max=16000, salary_currency="BRL", salary_period="month",
        language="pt",
    )


@pytest.fixture
def stored(conn, profile_obj, contact, job):
    """Profile + contact + one job saved in the database. Returns the job id."""
    from nextrampo_local import jobs
    from nextrampo_local.profile import save_contact, save_profile

    save_profile(conn, profile_obj, "test")
    save_contact(conn, contact)
    job_id, _ = jobs.upsert_posting(conn, job, "acme")
    conn.commit()
    return job_id
