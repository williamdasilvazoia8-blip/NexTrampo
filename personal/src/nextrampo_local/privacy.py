"""Data portability and deletion."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from . import db
from .config import Settings


def export_data(conn: sqlite3.Connection, settings: Settings, dest: Path) -> Path:
    """Zip with a consistent copy of the database, generated files and config (no secrets)."""
    dest = dest if dest.suffix == ".zip" else dest.with_suffix(".zip")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "nextrampo.db"
        target = sqlite3.connect(copy)
        conn.backup(target)
        target.close()
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(copy, "nextrampo.db")
            if settings.config_path.exists():
                archive.write(settings.config_path, "config.toml")
            for path in sorted(settings.out_dir.rglob("*")):
                if path.is_file():
                    archive.write(path, f"out/{path.relative_to(settings.out_dir)}")
    db.audit(conn, "data.export", str(dest))
    conn.commit()
    return dest


def purge_data(settings: Settings) -> None:
    """Delete the whole data directory (database, documents, config)."""
    if settings.home.exists():
        shutil.rmtree(settings.home)
