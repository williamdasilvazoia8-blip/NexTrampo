from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest

from nextrampo_local.sources import REGISTRY, PoliteClient, SourceError, get_connector
from nextrampo_local.sources._normalize import employment_type, iso_date, map_items
from nextrampo_local.sources.adzuna import AdzunaConnector
from nextrampo_local.sources.ashby import AshbyConnector
from nextrampo_local.sources.greenhouse import GreenhouseConnector
from nextrampo_local.sources.jsonld import (
    fetch_jobposting_url,
    is_blocked_domain,
    parse_jobposting_html,
)
from nextrampo_local.sources.lever import LeverConnector
from nextrampo_local.sources.manual import manual_posting
from nextrampo_local.sources.remotive import RemotiveConnector

FIXTURES = Path(__file__).parent / "fixtures" / "sources"
SECRET_KEY = "s3cr3t-adzuna-key-987"
SECRET_ID = "my-app-id-123"


def load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Recorder:
    """MockTransport handler: routes by host+path, records every request."""

    def __init__(self, routes: dict[str, object]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = f"{request.url.host}{request.url.path}"
        route = self.routes.get(key)
        if route is None:
            return httpx.Response(404, text="not found")
        if callable(route):
            return route(request)
        if isinstance(route, httpx.Response):
            return route
        if isinstance(route, str):
            return httpx.Response(200, text=route, headers={"content-type": "text/html"})
        return httpx.Response(200, json=route)


def make_client(handler, sleeps: list[float] | None = None, **kwargs) -> PoliteClient:
    sleeps = sleeps if sleeps is not None else []
    kwargs.setdefault("min_interval_seconds", 0)
    return PoliteClient(transport=httpx.MockTransport(handler), sleep=sleeps.append, **kwargs)


# --------------------------------------------------------------------------- registry


def test_registry_and_get_connector():
    assert set(REGISTRY) == {"greenhouse", "lever", "ashby", "adzuna", "remotive"}
    assert get_connector(" Lever ").kind == "lever"
    with pytest.raises(ValueError, match="desconhecido"):
        get_connector("linkedin")
    full = {k: c.full_list for k, c in REGISTRY.items()}
    assert full == {
        "greenhouse": True,
        "lever": True,
        "ashby": True,
        "adzuna": False,
        "remotive": False,
    }
    assert REGISTRY["remotive"].default_min_interval_hours == 6
    assert REGISTRY["adzuna"].attribution == "Jobs by Adzuna"


# --------------------------------------------------------------------------- greenhouse


def test_greenhouse_maps_fields():
    rec = Recorder(
        {"boards-api.greenhouse.io/v1/boards/cafeconfeito/jobs": load("greenhouse.json")}
    )
    with make_client(rec) as http:
        jobs = GreenhouseConnector().fetch({"board_token": "cafeconfeito"}, http)
    assert rec.requests[0].url.params["content"] == "true"
    assert len(jobs) == 2  # the item without absolute_url is skipped
    first = jobs[0]
    assert first.source == "greenhouse"
    assert first.external_id == "4012345"
    assert first.title == "Engenheira de Dados Sênior"
    assert first.company == "Café com Feito Tecnologia"
    assert first.url == "https://boards.greenhouse.io/cafeconfeito/jobs/4012345"
    assert first.location == "São Paulo, Brasil (Híbrido)"
    assert first.countries == ["BR"]
    assert first.work_mode == "hybrid"
    assert first.seniority == "senior"
    assert first.posted_at == "2026-11-02"
    assert "Sobre a vaga" in first.description_text
    assert "- Experiência com Airflow" in first.description_text
    assert '"dados em escala"' in first.description_text
    assert "&lt;" not in first.description_text and "<p>" not in first.description_text
    assert first.language == "pt"
    second = jobs[1]
    assert second.company == "cafeconfeito"  # no company_name -> board token
    assert second.work_mode == "remote"
    assert second.language == "en"


def test_greenhouse_company_override():
    rec = Recorder(
        {"boards-api.greenhouse.io/v1/boards/cafeconfeito/jobs": load("greenhouse.json")}
    )
    with make_client(rec) as http:
        jobs = GreenhouseConnector().fetch(
            {"board_token": "https://boards.greenhouse.io/cafeconfeito", "company": "Café S.A."},
            http,
        )
    assert {j.company for j in jobs} == {"Café S.A."}


# --------------------------------------------------------------------------- lever


def test_lever_maps_fields_and_skips_malformed():
    rec = Recorder({"api.lever.co/v0/postings/paodequeijolabs": load("lever.json")})
    with make_client(rec) as http:
        jobs = LeverConnector().fetch(
            {"site": "paodequeijolabs", "company": "Pão de Queijo Labs"}, http
        )
    assert rec.requests[0].url.params["mode"] == "json"
    assert len(jobs) == 2  # malformed third item skipped
    job = jobs[0]
    assert job.title == "Desenvolvedor Frontend Pleno"
    assert job.company == "Pão de Queijo Labs"
    assert job.external_id == "7f1c9a2e-0b5d-4c3e-9a77-1d2e3f4a5b6c"
    assert job.apply_url.endswith("/apply")
    assert job.work_mode == "hybrid"
    assert job.countries == ["BR"]
    assert job.employment_type == "employee"
    assert job.seniority == "mid"
    assert (job.salary_min, job.salary_max) == (9000.0, 12500.0)
    assert job.salary_currency == "BRL"
    assert job.salary_period == "month"
    assert job.posted_at == "2025-11-06"
    assert "Requisitos\n- Experiência com React" in job.description_text
    assert "Benefícios" in job.description_text
    assert job.description_text.endswith("candidaturas de todas as pessoas.")
    contract = jobs[1]
    assert contract.employment_type == "contractor"
    assert contract.countries == ["PT"]
    assert contract.work_mode == "remote"  # detected from text ("unspecified" structured)
    assert contract.salary_min is None and contract.salary_currency is None


def test_lever_eu_region():
    rec = Recorder({"api.eu.lever.co/v0/postings/paodequeijolabs": load("lever.json")})
    with make_client(rec) as http:
        jobs = LeverConnector().fetch({"site": "paodequeijolabs", "region": "eu"}, http)
    assert jobs and jobs[0].company == "paodequeijolabs"


# --------------------------------------------------------------------------- ashby


def test_ashby_maps_fields():
    rec = Recorder({"api.ashbyhq.com/posting-api/job-board/acai-analytics": load("ashby.json")})
    with make_client(rec) as http:
        jobs = AshbyConnector().fetch({"board": "acai-analytics"}, http)
    assert rec.requests[0].url.params["includeCompensation"] == "true"
    assert len(jobs) == 2  # unlisted and malformed-title items skipped
    ml = jobs[0]
    assert ml.external_id == "3b5c7d9e-aaaa-4bbb-8ccc-0123456789ab"
    assert ml.company == "acai-analytics"
    assert ml.work_mode == "remote"
    assert ml.countries == ["BR"]
    assert ml.employment_type == "employee"
    assert ml.seniority == "senior"
    assert (ml.salary_min, ml.salary_max, ml.salary_currency, ml.salary_period) == (
        90000.0,
        120000.0,
        "USD",
        "year",
    )
    assert ml.location == "Remote - Brazil; Florianópolis"
    assert ml.posted_at == "2026-11-10"
    ops = jobs[1]
    assert ops.external_id == "https://jobs.ashbyhq.com/acai-analytics/ops-intern"  # jobUrl
    assert ops.work_mode == "onsite"
    assert ops.employment_type == "internship"
    assert ops.countries == ["BR"]
    assert ops.salary_min is None


# --------------------------------------------------------------------------- adzuna


@pytest.fixture
def adzuna_env(monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", SECRET_ID)
    monkeypatch.setenv("ADZUNA_APP_KEY", SECRET_KEY)


def test_adzuna_maps_fields_and_ignores_predicted_salary(adzuna_env):
    rec = Recorder({"api.adzuna.com/v1/api/jobs/br/search/1": load("adzuna_page1.json")})
    with make_client(rec) as http:
        jobs = AdzunaConnector().fetch({"country": "BR", "what": "python", "max_days_old": 7}, http)
    assert len(rec.requests) == 1  # fewer than 50 results -> no second page
    params = rec.requests[0].url.params
    assert params["app_id"] == SECRET_ID and params["app_key"] == SECRET_KEY
    assert params["what"] == "python"
    assert params["results_per_page"] == "50"
    assert params["max_days_old"] == "7"
    assert params["content-type"] == "application/json"
    assert "where" not in params
    first, second = jobs
    assert first.title == "Desenvolvedor Python Júnior"
    assert first.company == "Tapioca Sistemas Ltda."
    assert first.location == "Campinas, São Paulo"
    assert first.countries == ["BR"]
    assert first.work_mode == "hybrid"
    assert first.employment_type == "employee"
    assert first.seniority == "junior"
    assert (first.salary_min, first.salary_max, first.salary_currency) == (4500.0, 6000.0, "BRL")
    assert first.salary_period is None  # period not documented by Adzuna
    assert first.posted_at == "2026-11-25"
    assert first.attribution == "Jobs by Adzuna"
    assert first.url.startswith("https://www.adzuna.com.br/land/ad/4932010001")
    # predicted salary must be ignored
    assert second.salary_min is None and second.salary_max is None
    assert second.salary_currency is None
    assert second.work_mode == "remote"


def test_adzuna_requires_env_credentials(monkeypatch):
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    monkeypatch.delenv("ADZUNA_APP_KEY", raising=False)
    rec = Recorder({})
    with make_client(rec) as http, pytest.raises(SourceError, match="ADZUNA_APP_KEY"):
        AdzunaConnector().fetch({"country": "br", "what": "python"}, http)
    assert rec.requests == []


def test_adzuna_final_failure_does_not_leak_secrets(adzuna_env, caplog):
    caplog.set_level(logging.DEBUG)
    sleeps: list[float] = []
    rec = Recorder({"api.adzuna.com/v1/api/jobs/br/search/1": httpx.Response(503)})
    with make_client(rec, sleeps, max_retries=2) as http:
        with pytest.raises(SourceError) as info:
            AdzunaConnector().fetch({"country": "br", "what": "python"}, http)
    message = str(info.value)
    assert "503" in message
    assert SECRET_KEY not in message and SECRET_ID not in message
    assert info.value.__cause__ is None and info.value.__context__ is None
    assert len(rec.requests) == 3
    assert sleeps == [1.0, 2.0]  # exponential backoff
    assert SECRET_KEY not in caplog.text
    assert "HTTP Request" in caplog.text  # httpx logged, but redacted


def test_adzuna_connection_error_does_not_leak_secrets(adzuna_env):
    def boom(request):
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    with make_client(boom, max_retries=1) as http:
        with pytest.raises(SourceError) as info:
            AdzunaConnector().fetch({"country": "br", "what": "python"}, http)
    assert "conexão" in str(info.value)
    assert SECRET_KEY not in str(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__


# --------------------------------------------------------------------------- remotive


def test_remotive_maps_fields():
    rec = Recorder({"remotive.com/api/remote-jobs": load("remotive.json")})
    with make_client(rec) as http:
        jobs = RemotiveConnector().fetch({"search": "node", "limit": 10}, http)
    params = rec.requests[0].url.params
    assert params["search"] == "node" and params["limit"] == "10" and "category" not in params
    assert len(jobs) == 1  # non-object entry skipped
    job = jobs[0]
    assert job.external_id == "1987654"
    assert job.company == "Guaraná Cloud"
    assert job.work_mode == "remote"
    assert job.countries == ["BR", "PT"]
    assert job.employment_type == "employee"
    assert job.salary_min is None and job.salary_max is None
    assert "Salário informado: R$ 15.000 - R$ 20.000 / mês" in job.description_text
    assert job.posted_at == "2026-11-23"
    assert job.attribution == "Remotive"
    assert job.language == "pt"


# --------------------------------------------------------------------------- http client


def test_retry_on_429_honors_retry_after():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(200, json={"ok": True})

    sleeps: list[float] = []
    with make_client(handler, sleeps) as http:
        assert http.get_json("https://api.example.com/x") == {"ok": True}
    assert calls["n"] == 2
    assert sleeps == [7.0]


def test_retry_after_is_capped():
    responses = iter(
        [httpx.Response(503, headers={"Retry-After": "3600"}), httpx.Response(200, text="ok")]
    )
    sleeps: list[float] = []
    with make_client(lambda r: next(responses), sleeps) as http:
        assert http.get_text("https://api.example.com/x") == "ok"
    assert sleeps == [60.0]


def test_client_error_is_not_retried():
    rec = Recorder({})
    with make_client(rec) as http, pytest.raises(SourceError, match="HTTP 404"):
        http.get_json("https://api.example.com/missing?app_key=abc")
    assert len(rec.requests) == 1


def test_per_host_min_interval():
    sleeps: list[float] = []
    rec = Recorder({"a.example.com/1": {}, "b.example.com/1": {}})
    with make_client(rec, sleeps, min_interval_seconds=1.0) as http:
        http.get_json("https://a.example.com/1")
        http.get_json("https://b.example.com/1")  # other host: no wait
        assert sleeps == []
        http.get_json("https://a.example.com/1")
    assert len(sleeps) == 1 and 0 < sleeps[0] <= 1.0


def test_user_agent_header():
    rec = Recorder({"api.example.com/x": {}})
    with make_client(rec) as http:
        http.get_json("https://api.example.com/x")
    assert rec.requests[0].headers["user-agent"] == "NexTrampoLocal/0.1 (personal use)"


def test_robots_rules_and_cache():
    rec = Recorder(
        {
            "site.example/robots.txt": httpx.Response(
                200, text="User-agent: *\nDisallow: /private/\n"
            ),
        }
    )
    with make_client(rec) as http:
        assert http.allowed_by_robots("https://site.example/jobs/1")
        assert not http.allowed_by_robots("https://site.example/private/1")
    assert len(rec.requests) == 1  # cached per host


def test_robots_missing_allows_and_network_error_blocks():
    def handler(request):
        if request.url.host == "down.example":
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(404)

    with make_client(handler, max_retries=0) as http:
        assert http.allowed_by_robots("https://norobots.example/vaga")
        assert not http.allowed_by_robots("https://down.example/vaga")


# --------------------------------------------------------------------------- json-ld


def test_jsonld_graph_page():
    html = (FIXTURES / "jobposting_graph.html").read_text(encoding="utf-8")
    url = "https://carreiras.mandacaru.example/vagas/42?utm_source=x"
    rec = Recorder({"carreiras.mandacaru.example/vagas/42": html})
    with make_client(rec) as http:
        job = fetch_jobposting_url(url, http)
    assert [r.url.path for r in rec.requests] == ["/robots.txt", "/vagas/42"]
    assert job.source == "jsonld"
    assert job.external_id == "MS-2026-042"
    assert job.title == "Analista de Suporte Pleno"
    assert job.company == "Mandacaru Software"
    assert job.work_mode == "remote"
    assert job.countries == ["BR"]
    assert job.employment_type == "employee"
    assert job.seniority == "mid"
    assert (job.salary_min, job.salary_max, job.salary_currency, job.salary_period) == (
        5000.0,
        7000.0,
        "BRL",
        "month",
    )
    assert job.posted_at == "2026-11-18"
    assert job.valid_through == "2026-12-31"
    assert job.apply_url == url
    assert job.description_text.startswith("Você vai atender clientes")
    assert job.language == "pt"


def test_jsonld_list_form_and_fallback_id():
    data = [
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": []},
        {
            "@context": "https://schema.org",
            "@type": "JobPosting",
            "title": "Estagiário de Marketing",
            "description": "<p>Estágio em marketing digital.</p>",
            "hiringOrganization": {"name": "Buriti Comunicação"},
            "jobLocation": {
                "@type": "Place",
                "address": {
                    "@type": "PostalAddress",
                    "addressLocality": "Recife",
                    "addressRegion": "PE",
                    "addressCountry": "BR",
                },
            },
            "employmentType": "INTERN",
            "baseSalary": {
                "@type": "MonetaryAmount",
                "currency": "BRL",
                "value": {"@type": "QuantitativeValue", "value": 300, "unitText": "WEEK"},
            },
            "datePosted": "2026-11-01T10:00:00-03:00",
        },
    ]
    html = f'<html><head><script type="application/ld+json">{json.dumps(data)}</script>'
    url = "https://buriti.example/vagas/estagio/"
    job = parse_jobposting_html(html, url)
    assert job is not None
    from nextrampo_local.text import canonical_url, sha256

    assert job.external_id == sha256(canonical_url(url))
    assert job.company == "Buriti Comunicação"
    assert job.location == "Recife, PE, BR"
    assert job.countries == ["BR"]
    assert job.employment_type == "internship"
    assert job.salary_min == 300.0 and job.salary_period is None  # WEEK is not kept
    assert job.apply_url is None
    assert job.posted_at == "2026-11-01"


def test_jsonld_robots_disallow_blocks():
    rec = Recorder(
        {
            "vagas.example/robots.txt": httpx.Response(200, text="User-agent: *\nDisallow: /\n"),
            "vagas.example/vaga/1": "<html></html>",
        }
    )
    with (
        make_client(rec) as http,
        pytest.raises(SourceError, match="robots.txt.*importador manual"),
    ):
        fetch_jobposting_url("https://vagas.example/vaga/1", http)
    assert [r.url.path for r in rec.requests] == ["/robots.txt"]


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/jobs/view/123",
        "https://br.linkedin.com/jobs/view/123",
        "https://empresa.gupy.io/jobs/999",
        "https://br.indeed.com/viewjob?jk=abc",
        "https://LINKEDIN.COM./jobs",
    ],
)
def test_jsonld_blocked_domains(url):
    rec = Recorder({})
    with make_client(rec) as http, pytest.raises(SourceError, match="importador manual"):
        fetch_jobposting_url(url, http)
    assert rec.requests == []  # never touched the network


def test_blocked_domain_matching_is_exact():
    assert not is_blocked_domain("https://notlinkedin.com/x")
    assert not is_blocked_domain("https://gupy.io.example.com/x")
    assert is_blocked_domain("https://gupy.io/x")


def test_jsonld_missing_raises():
    rec = Recorder({"semdados.example/vaga": "<html><body>Vaga sem JSON-LD</body></html>"})
    with make_client(rec) as http, pytest.raises(SourceError, match="JobPosting"):
        fetch_jobposting_url("https://semdados.example/vaga", http)


# --------------------------------------------------------------------------- manual


def test_manual_posting_is_deterministic():
    text = "Vaga remota para pessoa desenvolvedora sênior com experiência em Python e equipe ágil."
    a = manual_posting("Dev Python Sênior", "Ipê Tech", text, location="Brasil")
    b = manual_posting(" Dev Python Sênior ", "Ipê Tech", text + "  ", location="Brasil")
    assert a == b
    assert a.source == "manual"
    assert len(a.external_id) == 16
    assert a.url == f"manual:{a.external_id}"
    assert a.work_mode == "remote"
    assert a.countries == ["BR"]
    assert a.seniority == "senior"
    assert a.language == "pt"
    c = manual_posting("Dev Python Sênior", "Ipê Tech", text, url="https://ipe.example/v/1")
    assert c.url == "https://ipe.example/v/1" and c.external_id == a.external_id
    with pytest.raises(ValueError):
        manual_posting("", "Ipê Tech", text)


# --------------------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "kind, config",
    [
        ("adzuna", {"country": "xx", "what": "python"}),
        ("adzuna", {"country": "br", "what": "python", "max_pages": 9}),
        ("adzuna", {"country": "br", "what": "python", "max_pages": True}),
        ("adzuna", {"country": "br", "what": ""}),
        ("adzuna", {"country": "br", "what": "python", "max_days_old": 0}),
        ("greenhouse", {}),
        ("greenhouse", {"board_token": "../../etc"}),
        ("greenhouse", {"board_token": "acme", "extra": 1}),
        ("lever", {"site": "acme", "region": "asia"}),
        ("ashby", {"board": 123}),
        ("remotive", {"limit": -1}),
        ("remotive", "not-a-dict"),
    ],
)
def test_validate_config_rejects_bad_input(kind, config):
    with pytest.raises(ValueError):
        get_connector(kind).validate_config(config)


def test_validate_config_normalizes():
    assert AdzunaConnector().validate_config({"country": "BR", "what": " python "}) == {
        "country": "br",
        "what": "python",
        "where": None,
        "max_pages": 2,
        "max_days_old": None,
    }
    assert LeverConnector().validate_config({"site": "https://jobs.eu.lever.co/acme"}) == {
        "site": "acme",
        "company": None,
        "region": "eu",
    }
    assert RemotiveConnector().validate_config({}) == {
        "search": None,
        "category": None,
        "limit": None,
    }


# --------------------------------------------------------------------------- helpers


def test_map_items_skips_item_that_raises():
    def mapper(item):
        if item.get("bad"):
            raise KeyError("boom")
        return manual_posting(item["title"], "Empresa", "texto")

    out = map_items([{"title": "A"}, {"bad": True}, {"title": "B"}], mapper)
    assert [p.title for p in out] == ["A", "B"]


@pytest.mark.parametrize(
    "value, expected",
    [
        ("Full-time", "employee"),
        ("Permanent", "employee"),
        ("CLT", "employee"),
        ("Efetivo", "employee"),
        ("PJ", "contractor"),
        ("Freelance", "contractor"),
        ("Contract", "contractor"),
        ("Estágio", "internship"),
        ("Internship", "internship"),
        ("Temporary", "temporary"),
        ("temp", "temporary"),
        ("Volunteer", None),
        (None, None),
    ],
)
def test_employment_type_mapping(value, expected):
    assert employment_type(value) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        ("2026-11-02T09:00:00-03:00", "2026-11-02"),
        ("2026-11-02", "2026-11-02"),
        (1762430400000, "2025-11-06"),
        ("1762430400000", "2025-11-06"),
        ("garbage", None),
        (None, None),
        (True, None),
    ],
)
def test_iso_date(value, expected):
    assert iso_date(value) == expected
