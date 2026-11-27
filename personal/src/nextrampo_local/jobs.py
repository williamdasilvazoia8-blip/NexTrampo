"""Job catalog: sources, incremental sync, deduplication and expiration."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from . import db
from .models import JobPosting
from .sources import PoliteClient, SourceError, get_connector
from .text import canonical_url, norm, sha256

# Sources that read an employer's own board are preferred over aggregators when deduplicating.
PREFERRED_SOURCES = ("greenhouse", "lever", "ashby", "jsonld")
STALE_AFTER_DAYS = 30
MISSED_SYNCS_TO_CLOSE = 2


# --------------------------------------------------------------------------- sources


def add_source(conn: sqlite3.Connection, kind: str, name: str, config: dict) -> int:
    connector = get_connector(kind)
    clean = connector.validate_config(config)
    cur = conn.execute(
        "INSERT INTO sources (kind, name, config, enabled, min_interval_hours) VALUES (?,?,?,1,?)",
        (kind, name, db.dumps(clean), connector.default_min_interval_hours),
    )
    db.audit(conn, "source.add", name, {"kind": kind})
    conn.commit()
    return int(cur.lastrowid)


def list_sources(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM sources ORDER BY name").fetchall()


def remove_source(conn: sqlite3.Connection, name: str) -> bool:
    cur = conn.execute("DELETE FROM sources WHERE name = ?", (name,))
    db.audit(conn, "source.remove", name)
    conn.commit()
    return cur.rowcount > 0


def set_source_enabled(conn: sqlite3.Connection, name: str, enabled: bool) -> bool:
    cur = conn.execute("UPDATE sources SET enabled = ? WHERE name = ?", (int(enabled), name))
    conn.commit()
    return cur.rowcount > 0


# --------------------------------------------------------------------------- upsert


def fingerprint(posting: JobPosting) -> str:
    place = norm(posting.location) or (posting.work_mode or "")
    return sha256(norm(posting.company), norm(posting.title), place)[:16]


def content_hash(posting: JobPosting) -> str:
    return sha256(posting.title, posting.description_text)[:16]


def upsert_posting(
    conn: sqlite3.Connection, posting: JobPosting, source_name: str
) -> tuple[int, bool]:
    """Insert or refresh a posting. Returns (job_id, created)."""
    now = db.now()
    values = {
        "source": posting.source,
        "source_name": source_name,
        "external_id": posting.external_id,
        "url": posting.url,
        "canonical_url": canonical_url(posting.url),
        "apply_url": posting.apply_url,
        "company": posting.company,
        "company_norm": norm(posting.company),
        "title": posting.title,
        "title_norm": norm(posting.title),
        "description_text": posting.description_text,
        "location": posting.location,
        "countries": db.dumps(posting.countries),
        "work_mode": posting.work_mode,
        "employment_type": posting.employment_type,
        "seniority": posting.seniority,
        "salary_min": posting.salary_min,
        "salary_max": posting.salary_max,
        "salary_currency": posting.salary_currency,
        "salary_period": posting.salary_period,
        "posted_at": posting.posted_at,
        "valid_through": posting.valid_through,
        "language": posting.language,
        "attribution": posting.attribution,
        "content_hash": content_hash(posting),
        "fingerprint": fingerprint(posting),
    }
    row = conn.execute(
        "SELECT id FROM jobs WHERE source = ? AND external_id = ?",
        (posting.source, posting.external_id),
    ).fetchone()
    if row:
        sets = ", ".join(f"{k} = :{k}" for k in values)
        conn.execute(
            f"UPDATE jobs SET {sets}, last_seen_at = :now, missed_syncs = 0, "  # noqa: S608
            "status = CASE WHEN status IN ('closed', 'stale') THEN 'open' ELSE status END "
            "WHERE id = :id",
            {**values, "now": now, "id": row["id"]},
        )
        return int(row["id"]), False
    cols = ", ".join([*values, "first_seen_at", "last_seen_at"])
    params = ", ".join(f":{k}" for k in [*values, "first_seen_at", "last_seen_at"])
    cur = conn.execute(
        f"INSERT INTO jobs ({cols}) VALUES ({params})",  # noqa: S608
        {**values, "first_seen_at": now, "last_seen_at": now},
    )
    return int(cur.lastrowid), True


# --------------------------------------------------------------------------- sync


@dataclass
class SyncReport:
    name: str
    fetched: int = 0
    created: int = 0
    updated: int = 0
    closed: int = 0
    skipped: str | None = None
    error: str | None = None
    attribution: str | None = None
    new_ids: list[int] = field(default_factory=list)


def _due(row: sqlite3.Row, force: bool) -> bool:
    if force or not row["last_sync_at"]:
        return True
    last = datetime.fromisoformat(row["last_sync_at"])
    return datetime.now(UTC) - last >= timedelta(hours=float(row["min_interval_hours"]))


def sync_sources(
    conn: sqlite3.Connection,
    http: PoliteClient,
    names: list[str] | None = None,
    force: bool = False,
) -> list[SyncReport]:
    reports: list[SyncReport] = []
    rows = conn.execute("SELECT * FROM sources WHERE enabled = 1 ORDER BY name").fetchall()
    for row in rows:
        if names and row["name"] not in names:
            continue
        report = SyncReport(name=row["name"])
        reports.append(report)
        if not _due(row, force):
            report.skipped = "intervalo mínimo da fonte ainda não passou"
            continue
        connector = get_connector(row["kind"])
        report.attribution = connector.attribution
        try:
            postings = connector.fetch(db.loads(row["config"]), http)
        except SourceError as exc:
            report.error = str(exc)
            conn.execute(
                "UPDATE sources SET last_status = ? WHERE id = ?", (f"erro: {exc}", row["id"])
            )
            conn.commit()
            continue
        seen: list[int] = []
        for posting in postings:
            job_id, created = upsert_posting(conn, posting, row["name"])
            seen.append(job_id)
            report.fetched += 1
            if created:
                report.created += 1
                report.new_ids.append(job_id)
            else:
                report.updated += 1
        if connector.full_list:
            report.closed = _mark_missing(conn, row["name"], seen)
        conn.execute(
            "UPDATE sources SET last_sync_at = ?, last_status = ? WHERE id = ?",
            (db.now(), f"ok: {report.fetched} vagas", row["id"]),
        )
        conn.commit()
    expire_jobs(conn)
    dedupe(conn)
    conn.commit()
    return reports


def _mark_missing(conn: sqlite3.Connection, source_name: str, seen: list[int]) -> int:
    """A job absent from a complete board listing is closed after N consecutive syncs."""
    marks = ",".join("?" * len(seen)) or "NULL"
    conn.execute(
        f"UPDATE jobs SET missed_syncs = missed_syncs + 1 WHERE source_name = ? "  # noqa: S608
        f"AND status = 'open' AND id NOT IN ({marks})",
        (source_name, *seen),
    )
    cur = conn.execute(
        "UPDATE jobs SET status = 'closed' WHERE source_name = ? AND status = 'open' "
        "AND missed_syncs >= ?",
        (source_name, MISSED_SYNCS_TO_CLOSE),
    )
    return cur.rowcount


def expire_jobs(conn: sqlite3.Connection) -> None:
    conn.execute(
        "UPDATE jobs SET status = 'expired' WHERE status = 'open' AND valid_through IS NOT NULL "
        "AND valid_through < ?",
        (db.today(),),
    )
    cutoff = (datetime.now(UTC) - timedelta(days=STALE_AFTER_DAYS)).isoformat()
    conn.execute(
        "UPDATE jobs SET status = 'stale' WHERE status = 'open' AND source IN "
        "('adzuna', 'remotive') AND last_seen_at < ?",
        (cutoff,),
    )


def _rank(source: str) -> int:
    return PREFERRED_SOURCES.index(source) if source in PREFERRED_SOURCES else 99


def dedupe(conn: sqlite3.Connection) -> int:
    """Link duplicates across sources by fingerprint or canonical URL. Returns links made."""
    rows = conn.execute(
        "SELECT id, source, fingerprint, canonical_url FROM jobs ORDER BY id"
    ).fetchall()
    groups: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        for key in (f"fp:{row['fingerprint']}", f"url:{row['canonical_url']}"):
            if key.endswith(":") or key.endswith(":None"):
                continue
            groups.setdefault(key, []).append(row)
    canonical: dict[int, int] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        best = min(members, key=lambda r: (_rank(r["source"]), r["id"]))
        for member in members:
            if member["id"] != best["id"]:
                canonical[member["id"]] = canonical.get(best["id"], best["id"])
    for job_id, target in canonical.items():
        conn.execute("UPDATE jobs SET duplicate_of = ? WHERE id = ?", (target, job_id))
    return len(canonical)


# --------------------------------------------------------------------------- queries


def add_manual(conn: sqlite3.Connection, posting: JobPosting) -> tuple[int, bool]:
    job_id, created = upsert_posting(conn, posting, posting.source)
    dedupe(conn)
    db.audit(conn, "job.add_manual", str(job_id), {"source": posting.source})
    conn.commit()
    return job_id, created


def get_job(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        raise ValueError(f"Vaga {job_id} não encontrada.")
    return row


def row_to_posting(row: sqlite3.Row) -> JobPosting:
    return JobPosting(
        source=row["source"],
        external_id=row["external_id"],
        url=row["url"],
        apply_url=row["apply_url"],
        company=row["company"],
        title=row["title"],
        description_text=row["description_text"] or "",
        location=row["location"],
        countries=db.loads(row["countries"]) or [],
        work_mode=row["work_mode"],
        employment_type=row["employment_type"],
        seniority=row["seniority"],
        salary_min=row["salary_min"],
        salary_max=row["salary_max"],
        salary_currency=row["salary_currency"],
        salary_period=row["salary_period"],
        posted_at=row["posted_at"],
        valid_through=row["valid_through"],
        language=row["language"],
        attribution=row["attribution"],
    )


def open_jobs(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM jobs WHERE status = 'open' AND duplicate_of IS NULL ORDER BY id"
    ).fetchall()
