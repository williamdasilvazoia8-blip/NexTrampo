from __future__ import annotations

import pytest

from nextrampo_local.llm import BudgetExceeded, LLMError, LLMGateway, LLMUnavailable
from nextrampo_local.models import Profile, TransferableAnalysis
from nextrampo_local.profile import (
    current_profile,
    import_resume,
    load_contact,
    normalize_profile,
    split_contact,
)

RESUME = """Maria Souza
maria.souza@example.com | +55 (11) 91234-5678 | linkedin.com/in/mariasouza
Desenvolvedora backend com 6 anos de experiência em Python.
Experiência: Fintech Aurora — Desenvolvedora Backend (2021–atual)
- Reduzi o tempo de resposta da API em 40% usando Python e PostgreSQL.
"""


def test_split_contact_removes_personal_data():
    contact, redacted = split_contact(RESUME)
    assert contact.name == "Maria Souza"
    assert contact.email == "maria.souza@example.com"
    assert "91234" in contact.phone
    assert any("linkedin.com/in/mariasouza" in link for link in contact.links)
    for secret in ("Maria Souza", "maria.souza@example.com", "91234-5678", "linkedin.com"):
        assert secret not in redacted
    assert "[EMAIL]" in redacted and "[TELEFONE]" in redacted and "[NOME]" in redacted


def test_normalize_profile_ids_and_skills(profile_obj):
    assert [e.id for e in profile_obj.experiences] == ["exp-1", "exp-2"]
    assert profile_obj.experiences[0].bullets[1].id == "exp-1-b2"
    names = [s.name for s in profile_obj.skills]
    assert names == ["Python", "Django", "PostgreSQL", "Pandas", "AWS"]
    assert [s.id for s in profile_obj.skills] == [f"skill-{i}" for i in range(1, 6)]
    assert "PostgreSQL" in profile_obj.experiences[0].bullets[1].skills


def test_import_resume_never_sends_contact_to_llm(tmp_path, conn, gateway, fake):
    path = tmp_path / "cv.txt"
    path.write_text(RESUME, encoding="utf-8")
    fake.push(Profile, {"summary": "Backend com Python.", "skills": [{"id": "s", "name": "python"}]})
    version, profile, method = import_resume(conn, gateway, path)
    assert method == "llm" and version == 1
    sent = fake.calls[0]["user"]
    assert "maria.souza@example.com" not in sent and "91234-5678" not in sent
    assert "Maria Souza" not in sent
    assert load_contact(conn).email == "maria.souza@example.com"
    assert current_profile(conn)[1].skills[0].name == "Python"


def test_import_resume_without_llm_uses_heuristics(tmp_path, conn, no_llm):
    path = tmp_path / "cv.md"
    path.write_text(RESUME, encoding="utf-8")
    _, profile, method = import_resume(conn, no_llm, path)
    assert method == "heuristic"
    assert {"Python", "PostgreSQL"} <= {s.name for s in profile.skills}


def test_gateway_cache_and_usage(conn, gateway, fake):
    fake.push(TransferableAnalysis, {"items": []})
    first = gateway.generate("transferable_skills", TransferableAnalysis, "sys", "user", "v1")
    second = gateway.generate("transferable_skills", TransferableAnalysis, "sys", "user", "v1")
    assert first == second and len(fake.calls) == 1
    rows = conn.execute("SELECT cached, cost_usd FROM llm_calls ORDER BY id").fetchall()
    assert [r["cached"] for r in rows] == [0, 1]
    assert rows[0]["cost_usd"] == pytest.approx((1000 * 4 + 200 * 20) / 1_000_000)


def test_gateway_budget_and_guard(conn, settings, fake):
    gateway = LLMGateway(conn, settings, fake, forbidden=["maria.souza@example.com", "+55 11 91234-5678"])
    with pytest.raises(LLMError, match="contato"):
        gateway.generate("t", TransferableAnalysis, "sys", "fale com maria.souza@example.com", "v1")
    with pytest.raises(LLMError, match="contato"):
        gateway.generate("t", TransferableAnalysis, "sys", "tel (11) 91234-5678", "v1")
    conn.execute(
        "INSERT INTO llm_calls (task, provider, model, cost_usd, status, created_at) "
        "VALUES ('t', 'fake', 'm', 10, 'ok', datetime('now'))"
    )
    with pytest.raises(BudgetExceeded):
        gateway.generate("t", TransferableAnalysis, "sys", "outro texto", "v1")
    with pytest.raises(LLMUnavailable):
        LLMGateway(conn, settings, None).generate("t", TransferableAnalysis, "s", "u", "v1")


def test_profile_rejects_unknown_fields():
    with pytest.raises(ValueError):
        Profile.model_validate({"unknown": 1})
    assert normalize_profile(Profile()).skills == []
