from __future__ import annotations

from pathlib import Path

import pytest

from nextrampo_local import analytics, applications, jobs
from nextrampo_local.documents import (
    deterministic_letter,
    deterministic_plan,
    generate_letter,
    generate_resume,
    validate_letter,
    validate_resume_plan,
)
from nextrampo_local.extract import heuristic_requirements
from nextrampo_local.models import (
    CoverLetterPlan,
    JobPosting,
    PlanExperience,
    PlanItem,
    ResumePlan,
)
from nextrampo_local.ranking import rank_jobs


def test_deterministic_plan_is_valid_and_verbatim(profile_obj, job):
    plan = deterministic_plan(profile_obj, heuristic_requirements(job))
    assert validate_resume_plan(plan, profile_obj).ok
    first = plan.experiences[0].bullets[0]
    assert first.text in {b.text for b in profile_obj.experiences[0].bullets}
    # Django/PostgreSQL bullet ranks above the on-call bullet for this job
    assert "Django" in first.text
    order = [next(s.name for s in profile_obj.skills if s.id == i) for i in plan.skills_order]
    assert order[:3] == ["Python", "Django", "PostgreSQL"]


@pytest.mark.parametrize(
    ("text", "facts", "error"),
    [
        ("Reduzi o tempo de resposta em 75%.", ["exp-1-b1"], "número sem lastro"),
        ("Criei clusters Kubernetes para pagamentos.", ["exp-1-b1"], "competência sem lastro"),
        ("Reduzi o tempo de resposta em 40%.", ["exp-9-b9"], "ids inexistentes"),
        ("Reduzi o tempo de resposta em 40%.", [], "nenhum fato citado"),
        ("Criei integrações REST.", ["exp-2-b1"], "outra experiência"),
    ],
)
def test_validator_rejects_invented_content(profile_obj, text, facts, error):
    plan = ResumePlan(experiences=[
        PlanExperience(experience_id="exp-1", bullets=[PlanItem(text=text, source_fact_ids=facts)])
    ])
    validation = validate_resume_plan(plan, profile_obj)
    assert any(error in e for e in validation.errors), validation.errors


def test_validator_accepts_grounded_rephrasing(profile_obj):
    plan = ResumePlan(
        summary=[PlanItem(text="Backend com 6 anos de experiência em Python.",
                          source_fact_ids=["summary"])],
        skills_order=["skill-1", "skill-3"],
        experiences=[PlanExperience(experience_id="exp-1", bullets=[
            PlanItem(text="API de pagamentos 40% mais rápida.", source_fact_ids=["exp-1-b1"]),
        ])],
    )
    assert validate_resume_plan(plan, profile_obj).ok


def test_generate_resume_falls_back_when_llm_invents(tmp_path, conn, gateway, fake, stored):
    bad = ResumePlan(experiences=[PlanExperience(experience_id="exp-1", bullets=[
        PlanItem(text="Liderei 50 engenheiros em Kubernetes.", source_fact_ids=["exp-1-b1"])])])
    fake.push(ResumePlan, bad)
    fake.push(ResumePlan, bad)  # the repair attempt also invents
    result = generate_resume(conn, gateway, stored, tmp_path / "out")
    assert result.generator == "deterministic"
    assert any("rejeitado" in w for w in result.validation.warnings)
    for key in ("pdf", "docx", "md", "diff"):
        assert Path(result.paths[key]).exists()
    assert "Liderei" not in Path(result.paths["md"]).read_text(encoding="utf-8")
    sent = fake.calls[0]["user"]
    assert "maria.souza@example.com" not in sent and "Maria Souza" not in sent


def test_generate_resume_uses_valid_llm_plan(tmp_path, conn, gateway, fake, stored):
    plan = ResumePlan(
        summary=[PlanItem(text="Backend com 6 anos de experiência em Python.",
                          source_fact_ids=["summary"])],
        skills_order=["skill-2", "skill-1"],
        experiences=[
            PlanExperience(experience_id="exp-1", bullets=[
                PlanItem(text="Migração de serviços Django para PostgreSQL 15 sem downtime.",
                         source_fact_ids=["exp-1-b2"])]),
            PlanExperience(experience_id="exp-2", bullets=[
                PlanItem(text="Integrações REST com transportadoras em Python.",
                         source_fact_ids=["exp-2-b1"])]),
        ],
    )
    fake.push(ResumePlan, plan)
    result = generate_resume(conn, gateway, stored, tmp_path / "out")
    assert result.generator.startswith("llm:")
    md = Path(result.paths["md"]).read_text(encoding="utf-8")
    assert "Fintech Aurora" in md and "Migração de serviços Django" in md
    assert "Maria Souza" in md  # contact is added locally, after the LLM step
    assert "+- Migração de serviços Django" in result.diff


def test_letter_validation_and_generation(tmp_path, conn, no_llm, profile_obj, job, stored):
    plan = deterministic_letter(profile_obj, job, heuristic_requirements(job), "pt")
    assert validate_letter(plan, profile_obj, job).ok
    cliche = CoverLetterPlan(greeting="Olá,", paragraphs=[
        PlanItem(text="Sou apaixonada por Python.", source_fact_ids=["skill-1"])], closing="Abraços")
    assert any("Clichê" in e for e in validate_letter(cliche, profile_obj, job).errors)
    result = generate_letter(conn, no_llm, stored, tmp_path / "out")
    assert Path(result.paths["pdf"]).exists()
    assert "Acme Pagamentos" in Path(result.paths["md"]).read_text(encoding="utf-8")


def test_state_machine_rules():
    assert applications.can_transition("interested", "preparing")
    assert not applications.can_transition("interested", "ready")
    assert not applications.can_transition("ready", "applied")  # only submit()
    assert applications.can_transition("applied", "technical")
    assert applications.can_transition("offer", "declined")
    assert not applications.can_transition("rejected", "offer")
    assert applications.can_transition("no_response", "recruiter_screen")


def test_assisted_workflow_requires_approval_and_confirmation(tmp_path, conn, no_llm, settings,
                                                               stored):
    with pytest.raises(applications.WorkflowError):
        applications.submit(conn, stored, confirmed=True, daily_limit=5)
    with pytest.raises(applications.WorkflowError):
        applications.approve(conn, stored)
    applications.prepare(conn, no_llm, stored, tmp_path / "out", use_llm=False)
    applications.approve(conn, stored)
    with pytest.raises(applications.WorkflowError, match="não confirmado"):
        applications.submit(conn, stored, confirmed=False, daily_limit=5)
    with pytest.raises(applications.WorkflowError):
        applications.set_status(conn, stored, "applied")
    url = applications.submit(conn, stored, confirmed=True, daily_limit=5)
    assert url.startswith("https://boards.greenhouse.io")
    applications.set_status(conn, stored, "recruiter_screen", "ligação marcada")
    statuses = [r["to_status"] for r in conn.execute(
        "SELECT to_status FROM application_events ORDER BY id")]
    assert statuses == ["interested", "preparing", "ready", "applied", "recruiter_screen"]
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'application.submit'"
                        ).fetchone()[0] == 1


def test_daily_limit(tmp_path, conn, no_llm, stored, job):
    other = job.model_copy(update={"external_id": "102", "title": "Engenheira de Dados"})
    other_id, _ = jobs.upsert_posting(conn, other, "acme")
    for job_id in (stored, other_id):
        applications.prepare(conn, no_llm, job_id, tmp_path / "out", use_llm=False)
        applications.approve(conn, job_id)
    applications.submit(conn, stored, confirmed=True, daily_limit=1)
    with pytest.raises(applications.WorkflowError, match="Limite diário"):
        applications.submit(conn, other_id, confirmed=True, daily_limit=1)


def test_ranking_and_report(tmp_path, conn, no_llm, stored):
    report = rank_jobs(conn, no_llm, use_llm=False)
    assert report.scored == 1 and report.llm_analyzed == 0
    applications.prepare(conn, no_llm, stored, tmp_path / "out", use_llm=False)
    applications.approve(conn, stored)
    applications.submit(conn, stored, confirmed=True, daily_limit=5)
    applications.set_status(conn, stored, "rejected")
    result = analytics.build_report(conn)
    assert result.counts["candidaturas enviadas"] == 1
    assert result.counts["respostas recebidas"] == 1
    assert result.counts["rejeições"] == 1
    assert any("Sem conclusões" in i for i in result.insights)  # below minimum sample
    assert "IC 95%" in analytics.format_report(result)


def test_ranking_uses_llm_only_within_daily_limit(conn, gateway, fake, settings, stored, job):
    from nextrampo_local.models import JobRequirements

    other = job.model_copy(update={"external_id": "103", "description_text": job.description_text + " Kafka"})
    jobs.upsert_posting(conn, other, "acme")
    settings.llm_daily_limit = 1
    fake.push(JobRequirements, {"must_have": [{"name": "Python", "evidence": "Python e Django"}]})
    report = rank_jobs(conn, gateway)
    assert report.scored == 2 and report.llm_analyzed == 1 and len(fake.calls) == 1


def test_wilson_interval():
    low, high = analytics.wilson(0, 10)
    assert low == 0.0 and 0.27 < high < 0.29
    assert analytics.wilson(0, 0) == (0.0, 0.0)


def test_sync_closes_missing_jobs_and_dedupes(conn, monkeypatch, job):
    batches = [
        [job, job.model_copy(update={"external_id": "200", "title": "QA"})],
        [job],
        [job],
    ]

    class FakeConnector:
        kind = "greenhouse"
        full_list = True
        default_min_interval_hours = 0
        attribution = None

        def validate_config(self, config):
            return config

        def fetch(self, config, http):
            return batches.pop(0)

    monkeypatch.setattr(jobs, "get_connector", lambda kind: FakeConnector())
    jobs.add_source(conn, "greenhouse", "acme", {"board_token": "acme"})
    for _ in range(3):
        reports = jobs.sync_sources(conn, http=None, force=True)
    assert reports[0].fetched == 1
    statuses = dict(conn.execute("SELECT external_id, status FROM jobs").fetchall())
    assert statuses == {"101": "open", "200": "closed"}
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2

    aggregator = JobPosting(**{**job.model_dump(), "source": "adzuna", "external_id": "az-1",
                               "url": "https://www.adzuna.com.br/details/1"})
    agg_id, _ = jobs.upsert_posting(conn, aggregator, "adzuna-br")
    jobs.dedupe(conn)
    canonical = conn.execute("SELECT duplicate_of FROM jobs WHERE id = ?", (agg_id,)).fetchone()[0]
    original = conn.execute("SELECT id FROM jobs WHERE external_id = '101'").fetchone()[0]
    assert canonical == original


def test_without_llm_documents_follow_profile_language(tmp_path, conn, no_llm, stored):
    conn.execute("UPDATE jobs SET language = 'en' WHERE id = ?", (stored,))
    result = generate_letter(conn, no_llm, stored, tmp_path / "out")
    text = Path(result.paths["md"]).read_text(encoding="utf-8")
    assert "Prezada equipe" in text and "Dear" not in text
    assert any("nada é traduzido" in w for w in result.validation.warnings)
