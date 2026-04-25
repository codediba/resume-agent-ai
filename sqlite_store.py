from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path) -> None:
    with _connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS application_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL,
                company_name TEXT,
                job_title TEXT,
                candidate_name TEXT,
                input_json TEXT NOT NULL,
                resume_text TEXT,
                cover_letter_text TEXT,
                recruiter_email_text TEXT,
                claim_check_json TEXT,
                ats_report_text TEXT,
                application_docx_path TEXT,
                resume_docx_path TEXT,
                error_message TEXT
            )
            """
        )


def save_run(
    *,
    db_path: Path,
    run_id: str,
    status: str,
    inputs: dict[str, Any],
    resume_text: str = "",
    cover_letter_text: str = "",
    recruiter_email_text: str = "",
    claim_check_json: str = "",
    ats_report_text: str = "",
    application_docx_path: str = "",
    resume_docx_path: str = "",
    error_message: str = "",
) -> None:
    payload = json.dumps(inputs, ensure_ascii=True)
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO application_runs (
                run_id, created_at, status, company_name, job_title, candidate_name,
                input_json, resume_text, cover_letter_text, recruiter_email_text,
                claim_check_json, ats_report_text, application_docx_path, resume_docx_path,
                error_message
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                _utc_now_iso(),
                status,
                str(inputs.get("company_name", "")),
                str(inputs.get("job_title", "")),
                str(inputs.get("candidate_name", "")),
                payload,
                resume_text,
                cover_letter_text,
                recruiter_email_text,
                claim_check_json,
                ats_report_text,
                application_docx_path,
                resume_docx_path,
                error_message,
            ),
        )
