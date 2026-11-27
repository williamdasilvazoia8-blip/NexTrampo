"""Ranking pipeline: cheap heuristic pre-score for every open job, LLM only on the top."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import db
from .extract import HEURISTIC, best_requirements, heuristic_requirements
from .jobs import get_job, open_jobs, row_to_posting
from .llm import LLMError, LLMGateway
from .llm.prompts import TRANSFERABLE, VERSIONS, facts_block, job_block
from .matching import score_job
from .models import MatchResult, Profile, TransferableAnalysis
from .profile import require_profile


@dataclass
class RankingReport:
    scored: int = 0
    llm_analyzed: int = 0
    llm_skipped_reason: str | None = None


def llm_extractions_today(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM llm_calls WHERE task = 'extract_requirements' AND cached = 0 "
        "AND status = 'ok' AND created_at >= ?",
        (db.today(),),
    ).fetchone()
    return int(row[0])


def load_transferable(
    conn: sqlite3.Connection, job_id: int, version: int
) -> TransferableAnalysis | None:
    row = conn.execute(
        "SELECT data FROM transferable WHERE job_id = ? AND profile_version = ?", (job_id, version)
    ).fetchone()
    return TransferableAnalysis.model_validate_json(row["data"]) if row else None


def store_match(conn: sqlite3.Connection, job_id: int, version: int, result: MatchResult) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO matches (job_id, profile_version, score, label, data, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (job_id, version, result.score, result.label, db.dumps(result), db.now()),
    )


def rank_jobs(
    conn: sqlite3.Connection,
    gateway: LLMGateway,
    use_llm: bool = True,
    job_ids: list[int] | None = None,
) -> RankingReport:
    version, profile = require_profile(conn)
    weights = gateway.settings.weights
    extra = [s.name for s in profile.skills]
    rows = [get_job(conn, i) for i in job_ids] if job_ids else open_jobs(conn)
    report = RankingReport()

    prescored = []
    for row in rows:
        job = row_to_posting(row)
        heuristic = heuristic_requirements(job, extra)
        pre = score_job(profile, job, heuristic, weights, HEURISTIC)
        prescored.append((pre, row, job))

    budget = max(0, gateway.settings.llm_daily_limit - llm_extractions_today(conn))
    selected: set[int] = set()
    if not use_llm:
        report.llm_skipped_reason = "IA desativada nesta execução (--no-llm)."
    elif not gateway.available:
        report.llm_skipped_reason = "Nenhum provedor de IA configurado."
    else:
        eligible = [
            (pre, row)
            for pre, row, _ in prescored
            if not pre.blockers and pre.score >= gateway.settings.llm_min_prescore
        ]
        eligible.sort(key=lambda item: item[0].score, reverse=True)
        selected = {row["id"] for _, row in eligible[:budget]}
        if not budget:
            report.llm_skipped_reason = "Limite diário de análises por IA atingido."

    for _pre, row, job in prescored:
        req, extractor = best_requirements(
            conn, gateway, job, row["content_hash"], extra, allow_llm=row["id"] in selected
        )
        if extractor != HEURISTIC and row["id"] in selected:
            report.llm_analyzed += 1
        transferable = load_transferable(conn, row["id"], version)
        result = score_job(profile, job, req, weights, extractor, transferable)
        store_match(conn, row["id"], version, result)
        report.scored += 1
    conn.commit()
    return report


def current_match(conn: sqlite3.Connection, job_id: int) -> MatchResult | None:
    found = conn.execute(
        "SELECT m.data FROM matches m JOIN profile_versions p ON p.id = m.profile_version "
        "WHERE m.job_id = ? AND p.is_current = 1",
        (job_id,),
    ).fetchone()
    return MatchResult.model_validate_json(found["data"]) if found else None


def analyze_transferable(
    conn: sqlite3.Connection, gateway: LLMGateway, job_id: int
) -> TransferableAnalysis:
    """LLM proposes transferable experience for missing must-haves; ids are verified."""
    version, profile = require_profile(conn)
    match = current_match(conn, job_id)
    if match is None:
        raise ValueError("Calcule a nota primeiro: nextrampo match")
    missing = [g.name for g in match.gaps if g.kind == "missing" and g.name != "conteúdo suspeito"]
    if not missing:
        return TransferableAnalysis()
    row = get_job(conn, job_id)
    job = row_to_posting(row)
    user = (
        f"Missing requirements: {', '.join(missing)}\n\nCandidate facts (id: text):\n"
        f"{facts_block(_facts_for_llm(profile))}\n\n"
        f"{job_block(job.title, job.company, job.location, job.description_text[:12000])}"
    )
    analysis = gateway.generate(
        "transferable_skills",
        TransferableAnalysis,
        TRANSFERABLE,
        user,
        VERSIONS["transferable_skills"],
    )
    facts = profile.facts()
    analysis.items = [
        item
        for item in analysis.items
        if item.supporting_fact_ids and all(f in facts for f in item.supporting_fact_ids)
    ]
    conn.execute(
        "INSERT OR REPLACE INTO transferable (job_id, profile_version, data, created_at) "
        "VALUES (?,?,?,?)",
        (job_id, version, db.dumps(analysis), db.now()),
    )
    conn.commit()
    try:
        rank_jobs(conn, gateway, use_llm=False, job_ids=[job_id])
    except LLMError:
        pass
    return analysis


def _facts_for_llm(profile: Profile) -> dict[str, str]:
    return profile.facts()
