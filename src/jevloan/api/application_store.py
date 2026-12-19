"""Durable application intake and atomic appraisal claims in the workspace database."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from jevloan.audit.log import utc_now_iso
from jevloan.data.schema import LoanFile


class ApplicationConflict(ValueError):
    pass


class ApplicationStore:
    def __init__(self, path: Path):
        self.path = path
        with closing(self.connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS applications (
                file_id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL, request_hash TEXT NOT NULL,
                input_json TEXT NOT NULL, file_json TEXT NOT NULL, created_ts TEXT NOT NULL,
                score_status TEXT NOT NULL DEFAULT 'unscored', result_json TEXT
            )""")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    def create(self, file: LoanFile, key: str, request_hash: str, input_json: str) -> tuple[LoanFile, bool]:
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                previous = db.execute("SELECT * FROM applications WHERE request_key=?", (key,)).fetchone()
                if previous:
                    if previous["request_hash"] != request_hash:
                        raise ApplicationConflict("this submission key was already used for different loan details")
                    db.execute("COMMIT")
                    return LoanFile.model_validate_json(previous["file_json"]), False
                db.execute("INSERT INTO applications (file_id, request_key, request_hash, input_json, file_json, created_ts) VALUES (?, ?, ?, ?, ?, ?)",
                           (file.file_id, key, request_hash, input_json, file.model_dump_json(), utc_now_iso()))
                db.execute("COMMIT")
                return file, True
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def files(self) -> list[LoanFile]:
        with closing(self.connect()) as db:
            return [LoanFile.model_validate_json(row["file_json"]) for row in db.execute("SELECT file_json FROM applications ORDER BY created_ts DESC")]

    def get(self, file_id: str) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM applications WHERE file_id=?", (file_id,)).fetchone()
        if row is None:
            return None
        return {"status": row["score_status"], "inputs": json.loads(row["input_json"]),
                "result": json.loads(row["result_json"]) if row["result_json"] else None}

    def claim(self, file_id: str, *, retry: bool = False) -> bool:
        allowed = ("unscored", "error") if retry else ("unscored",)
        with closing(self.connect()) as db:
            return db.execute(f"UPDATE applications SET score_status='scoring' WHERE file_id=? AND score_status IN ({','.join('?' for _ in allowed)})",
                              (file_id, *allowed)).rowcount == 1

    def finish(self, file_id: str, result: dict):
        with closing(self.connect()) as db:
            status = "error" if result["model"]["failure"] else "scored"
            db.execute("UPDATE applications SET score_status=?, result_json=? WHERE file_id=?",
                       (status, json.dumps(result, allow_nan=False), file_id))

    def failed(self, file_id: str):
        with closing(self.connect()) as db:
            db.execute("UPDATE applications SET score_status='error' WHERE file_id=?", (file_id,))
