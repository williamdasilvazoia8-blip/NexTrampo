"""End-to-end run of the CLI on a temporary data directory, without network or LLM."""

from __future__ import annotations

import zipfile

from nextrampo_local.cli import main
from tests.conftest import JOB_TEXT, PROFILE


def test_full_flow(tmp_path, monkeypatch, capsys):
    import json

    home = tmp_path / "home"
    monkeypatch.setenv("NEXTRAMPO_HOME", str(home))
    assert main(["init"]) == 0
    profile_path = tmp_path / "perfil.json"
    profile_path.write_text(json.dumps(PROFILE, ensure_ascii=False), encoding="utf-8")
    assert main(["profile", "load", str(profile_path)]) == 0
    assert (home / "nextrampo.db").stat().st_mode & 0o077 == 0

    desc = tmp_path / "vaga.txt"
    desc.write_text(JOB_TEXT, encoding="utf-8")
    assert main(["job", "add", "--file", str(desc), "--title", "Backend Engineer Python",
                 "--company", "Acme", "--location", "São Paulo, Brasil", "--no-llm"]) == 0
    out = capsys.readouterr().out
    assert "Nota" in out and "obrigatórios" in out

    assert main(["match", "--no-llm"]) == 0
    assert main(["job", "list"]) == 0
    assert "Acme" in capsys.readouterr().out

    assert main(["apply", "prepare", "1", "--no-llm"]) == 0
    assert main(["apply", "approve", "1"]) == 0
    assert main(["apply", "submit", "1", "--yes", "--no-browser"]) == 0
    assert main(["apply", "status", "1", "recruiter_screen", "--note", "ligação"]) == 0
    assert main(["report"]) == 0
    report = capsys.readouterr().out
    assert "candidaturas enviadas: 1" in report and "entrevistas com recrutador: 1" in report

    export = tmp_path / "export.zip"
    assert main(["data", "export", str(export)]) == 0
    names = zipfile.ZipFile(export).namelist()
    assert "nextrampo.db" in names and any(n.endswith("curriculo.pdf") for n in names)

    assert main(["data", "purge", "--yes"]) == 0
    assert not home.exists()


def test_blocked_domain_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("NEXTRAMPO_HOME", str(tmp_path / "home"))
    try:
        main(["job", "add", "--url", "https://www.linkedin.com/jobs/view/123"])
    except SystemExit as exc:
        assert "linkedin" in str(exc).lower() or "texto" in str(exc).lower()
    else:  # pragma: no cover
        raise AssertionError("LinkedIn URL should be refused")
