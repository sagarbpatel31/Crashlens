"""Small SQLite store for immutable bundle hashes and investigation reports."""
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .provenance import bundle_sha256
from .schemas import IncidentBundle, Investigation, RunSummary, StoredRun, Verdict


class RunStore:
    def __init__(self, path=None):
        self.path = str(path or os.getenv("CRASHLENS_DB", "runs/crashlens.sqlite3"))
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS runs (
                    bundle_sha256 TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    container_id TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    bundle_json TEXT NOT NULL,
                    report_json TEXT NOT NULL
                )"""
            )

    def _connect(self):
        connection = sqlite3.connect(self.path, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        return connection

    def save(self, bundle: IncidentBundle, report: Investigation) -> StoredRun:
        digest = bundle_sha256(bundle)
        created = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """INSERT INTO runs
                   (bundle_sha256, run_id, container_id, verdict, created_at, bundle_json, report_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(bundle_sha256) DO UPDATE SET
                     run_id=excluded.run_id, container_id=excluded.container_id,
                     verdict=excluded.verdict, created_at=excluded.created_at,
                     bundle_json=excluded.bundle_json, report_json=excluded.report_json""",
                (digest, bundle.run_id, bundle.container_id, report.verdict.value, created,
                 bundle.model_dump_json(), report.model_dump_json()),
            )
        stored = self.get(digest)
        if stored is None:
            raise RuntimeError("stored run could not be reloaded")
        return stored

    def list(self) -> list[RunSummary]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT bundle_sha256, run_id, container_id, verdict, created_at
                   FROM runs ORDER BY created_at DESC, bundle_sha256"""
            ).fetchall()
        return [RunSummary.model_validate({**dict(row), "verdict": Verdict(row["verdict"])})
                for row in rows]

    def get(self, digest: str) -> StoredRun | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM runs WHERE bundle_sha256 = ?", (digest,)
            ).fetchone()
        if row is None:
            return None
        summary = RunSummary.model_validate({
            "bundle_sha256": row["bundle_sha256"], "run_id": row["run_id"],
            "container_id": row["container_id"], "verdict": Verdict(row["verdict"]),
            "created_at": row["created_at"],
        })
        return StoredRun(summary=summary,
                         bundle=IncidentBundle.model_validate_json(row["bundle_json"]),
                         report=Investigation.model_validate_json(row["report_json"]))
