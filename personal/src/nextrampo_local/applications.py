"""Triage, assisted application workflow and status tracking.

Nothing is ever sent automatically. `submit` only records that *you* applied, after
approved documents and an explicit confirmation, and opens the official page.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from . import db
from .documents import generate_letter, generate_resume, latest_document
from .jobs import get_job
from .llm import LLMGateway

MAIN = [
    "interested",
    "preparing",
    "ready",
    "applied",
    "recruiter_screen",
    "technical",
    "final",
    "offer",
    "accepted",
]
INTERVIEWS = ["recruiter_screen", "technical", "final", "offer"]
TERMINAL = {"accepted", "declined", "rejected", "withdrawn"}
STATES = [*MAIN, "declined", "rejected", "withdrawn", "no_response"]
STATUS_LABELS = {
    "interested": "interessado",
    "preparing": "preparando",
    "ready": "pronta para envio",
    "applied": "enviada",
    "recruiter_screen": "entrevista com recrutador",
    "technical": "entrevista técnica",
    "final": "entrevista final",
    "offer": "oferta",
    "accepted": "aceita",
    "declined": "recusada por você",
    "rejected": "rejeitada",
    "withdrawn": "desistência",
    "no_response": "sem resposta",
}
NO_RESPONSE_AFTER_DAYS = 21


class WorkflowError(ValueError):
    pass


def can_transition(current: str, target: str) -> bool:
    if current in TERMINAL or target not in STATES or target == current:
        return False
    if target == "applied":
        return False  # only submit() may record a submission
    if target in {"rejected", "withdrawn"}:
        return True
    if target == "declined":
        return current == "offer"
    if target == "no_response":
        return current == "applied"
    if current == "no_response":
        return target in INTERVIEWS
    if current in MAIN and target in MAIN:
        i, j = MAIN.index(current), MAIN.index(target)
        if target in INTERVIEWS or target == "accepted":
            return current in {"applied", *INTERVIEWS} and j > i
        return j == i + 1
    return False


def get_application(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM applications WHERE job_id = ?", (job_id,)).fetchone()


def ensure_application(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row:
    get_job(conn, job_id)
    row = get_application(conn, job_id)
    if row:
        return row
    cur = conn.execute(
        "INSERT INTO applications (job_id, status, updated_at) VALUES (?, 'interested', ?)",
        (job_id, db.now()),
    )
    _event(conn, int(cur.lastrowid), None, "interested", None)
    conn.commit()
    return get_application(conn, job_id)


def _event(conn, app_id: int, from_status: str | None, to_status: str, note: str | None) -> None:  # noqa: ANN001
    conn.execute(
        "INSERT INTO application_events (application_id, from_status, to_status, occurred_at, note)"
        " VALUES (?,?,?,?,?)",
        (app_id, from_status, to_status, db.now(), note),
    )


def _move(conn: sqlite3.Connection, row: sqlite3.Row, target: str, note: str | None) -> None:
    conn.execute(
        "UPDATE applications SET status = ?, updated_at = ? WHERE id = ?",
        (target, db.now(), row["id"]),
    )
    _event(conn, row["id"], row["status"], target, note)


def set_status(conn: sqlite3.Connection, job_id: int, target: str, note: str | None = None) -> None:
    row = ensure_application(conn, job_id)
    if target == "applied":
        raise WorkflowError("Use 'apply submit' para registrar o envio (exige aprovação).")
    if not can_transition(row["status"], target):
        raise WorkflowError(
            f"Transição inválida: {row['status']} → {target}. Estados: {', '.join(STATES)}."
        )
    _move(conn, row, target, note)
    conn.commit()


# --------------------------------------------------------------------------- triage


def mark_interested(conn: sqlite3.Connection, job_id: int) -> None:
    ensure_application(conn, job_id)
    conn.execute(
        "INSERT INTO feedback (job_id, decision, reason, created_at) VALUES (?, 'interested', NULL, ?)",
        (job_id, db.now()),
    )
    conn.commit()


def discard(conn: sqlite3.Connection, job_id: int, reason: str | None) -> None:
    get_job(conn, job_id)
    conn.execute(
        "INSERT INTO feedback (job_id, decision, reason, created_at) VALUES (?, 'discarded', ?, ?)",
        (job_id, reason, db.now()),
    )
    conn.commit()


def discarded_ids(conn: sqlite3.Connection) -> set[int]:
    rows = conn.execute("SELECT job_id, decision FROM feedback ORDER BY id").fetchall()
    latest: dict[int, str] = {}
    for row in rows:
        latest[row["job_id"]] = row["decision"]
    return {job_id for job_id, decision in latest.items() if decision == "discarded"}


# --------------------------------------------------------------------------- workflow


def prepare(conn, gateway: LLMGateway, job_id: int, out_base, use_llm: bool = True):  # noqa: ANN001, ANN201
    row = ensure_application(conn, job_id)
    if row["status"] not in {"interested", "preparing", "ready"}:
        raise WorkflowError(f"A candidatura já está em '{row['status']}'.")
    resume = generate_resume(conn, gateway, job_id, out_base, use_llm)
    letter = generate_letter(conn, gateway, job_id, out_base, use_llm)
    row = get_application(conn, job_id)
    if row["status"] == "interested":
        _move(conn, row, "preparing", "documentos gerados")
    elif row["status"] == "ready":
        _move(conn, row, "preparing", "documentos regerados; nova aprovação necessária")
    conn.execute(
        "UPDATE applications SET resume_doc = ?, letter_doc = ? WHERE job_id = ?",
        (resume.doc_id, letter.doc_id, job_id),
    )
    conn.commit()
    return resume, letter


def approve(conn: sqlite3.Connection, job_id: int) -> None:
    row = ensure_application(conn, job_id)
    if row["status"] != "preparing":
        raise WorkflowError("Gere os documentos antes de aprovar: nextrampo apply prepare <id>")
    for kind in ("resume", "cover_letter"):
        doc = latest_document(conn, job_id, kind)
        if doc is None:
            raise WorkflowError(f"Documento ausente: {kind}.")
        if db.loads(doc["validation"])["errors"]:
            raise WorkflowError(f"O documento {kind} tem erros de validação; regenere-o.")
        conn.execute("UPDATE documents SET status = 'approved' WHERE id = ?", (doc["id"],))
    _move(conn, row, "ready", "documentos aprovados pelo usuário")
    db.audit(conn, "application.approve", str(job_id))
    conn.commit()


def submitted_today(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM application_events WHERE to_status = 'applied' AND occurred_at >= ?",
        (db.today(),),
    ).fetchone()
    return int(row[0])


def submit(conn: sqlite3.Connection, job_id: int, confirmed: bool, daily_limit: int) -> str:
    """Record a submission the user makes on the official page. Returns the URL to open."""
    row = ensure_application(conn, job_id)
    if row["status"] != "ready":
        raise WorkflowError("A candidatura precisa estar aprovada: nextrampo apply approve <id>")
    if not confirmed:
        raise WorkflowError("Envio não confirmado; nada foi registrado.")
    if submitted_today(conn) >= daily_limit:
        raise WorkflowError(
            f"Limite diário de {daily_limit} candidaturas atingido (ajuste em config.toml)."
        )
    job = get_job(conn, job_id)
    conn.execute("UPDATE applications SET applied_at = ? WHERE id = ?", (db.now(), row["id"]))
    _move(conn, row, "applied", "enviada pelo usuário na página oficial")
    db.audit(conn, "application.submit", str(job_id), {"url": job["apply_url"] or job["url"]})
    conn.commit()
    return job["apply_url"] or job["url"]


def mark_stale_as_no_response(conn: sqlite3.Connection, days: int = NO_RESPONSE_AFTER_DAYS) -> int:
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    rows = conn.execute(
        "SELECT * FROM applications WHERE status = 'applied' AND applied_at < ?", (cutoff,)
    ).fetchall()
    for row in rows:
        _move(conn, row, "no_response", f"sem resposta após {days} dias")
    conn.commit()
    return len(rows)


def list_applications(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT a.*, j.title, j.company FROM applications a JOIN jobs j ON j.id = a.job_id "
        "ORDER BY a.updated_at DESC"
    ).fetchall()
