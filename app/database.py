from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from app.models import (
    CandidateProfile,
    ChatMessage,
    JobApplicationRecord,
    JobStatus,
    SearchConfig,
)


class Database:
    """SQLite persistence for profile, search configuration, jobs, and chat logs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings_kv (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS job_applications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    linkedin_job_id TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    company TEXT NOT NULL,
                    location TEXT DEFAULT '',
                    job_url TEXT DEFAULT '',
                    match_score INTEGER DEFAULT 0,
                    match_reason TEXT DEFAULT '',
                    status TEXT NOT NULL,
                    answers_json TEXT DEFAULT '[]',
                    error_message TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tool_events_json TEXT DEFAULT '[]',
                    created_at TEXT NOT NULL
                );
                """
            )

    def get_profile(self) -> CandidateProfile:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM settings_kv WHERE key = 'candidate_profile'"
            ).fetchone()
        if not row:
            return CandidateProfile()
        return CandidateProfile.model_validate_json(row["value_json"])

    def save_profile(self, profile: CandidateProfile) -> CandidateProfile:
        payload = profile.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings_kv (key, value_json, updated_at)
                VALUES ('candidate_profile', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (payload,),
            )
        return profile

    def get_search_config(self) -> SearchConfig:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM settings_kv WHERE key = 'search_config'"
            ).fetchone()
        if not row:
            return SearchConfig()
        return SearchConfig.model_validate_json(row["value_json"])

    def save_search_config(self, config: SearchConfig) -> SearchConfig:
        payload = config.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings_kv (key, value_json, updated_at)
                VALUES ('search_config', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (payload,),
            )
        return config

    def get_meta(self, key: str, default: Any = "") -> Any:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM settings_kv WHERE key = ?",
                (f"meta:{key}",),
            ).fetchone()
        if not row:
            return default
        return json.loads(row["value_json"])

    def set_meta(self, key: str, value: Any) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings_kv (key, value_json, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (f"meta:{key}", json.dumps(value)),
            )

    def has_processed_job(self, linkedin_job_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT status FROM job_applications WHERE linkedin_job_id = ?",
                (linkedin_job_id,),
            ).fetchone()
        return row is not None and row["status"] in {
            JobStatus.APPLIED.value,
            JobStatus.SKIPPED.value,
        }

    def record_job(self, record: JobApplicationRecord) -> JobApplicationRecord:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO job_applications (
                    linkedin_job_id, title, company, location, job_url,
                    match_score, match_reason, status, answers_json,
                    error_message, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(linkedin_job_id) DO UPDATE SET
                    title = excluded.title,
                    company = excluded.company,
                    location = excluded.location,
                    job_url = excluded.job_url,
                    match_score = excluded.match_score,
                    match_reason = excluded.match_reason,
                    status = excluded.status,
                    answers_json = excluded.answers_json,
                    error_message = excluded.error_message,
                    created_at = excluded.created_at
                """,
                (
                    record.linkedin_job_id,
                    record.title,
                    record.company,
                    record.location,
                    record.job_url,
                    record.match_score,
                    record.match_reason,
                    record.status.value,
                    json.dumps(record.answers_json),
                    record.error_message,
                    record.created_at,
                ),
            )
            row = conn.execute(
                "SELECT * FROM job_applications WHERE linkedin_job_id = ?",
                (record.linkedin_job_id,),
            ).fetchone()
        return self._row_to_job(row)

    def list_jobs(self, limit: int = 100) -> list[JobApplicationRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM job_applications ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_job_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM job_applications GROUP BY status"
            ).fetchall()
        stats = {s.value: 0 for s in JobStatus}
        for row in rows:
            stats[row["status"]] = row["cnt"]
        stats["total"] = sum(stats.values())
        return stats

    def count_applications_today(self, dry_run: bool = False) -> int:
        target_status = JobStatus.DRY_RUN.value if dry_run else JobStatus.APPLIED.value
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM job_applications
                WHERE status = ? AND date(created_at) = date('now')
                """,
                (target_status,),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def clear_dry_run_jobs(self) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM job_applications WHERE status = ?",
                (JobStatus.DRY_RUN.value,),
            )
            return cur.rowcount

    def add_chat_message(self, msg: ChatMessage) -> ChatMessage:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO chat_messages (role, content, tool_events_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (msg.role, msg.content, json.dumps(msg.tool_events), msg.created_at),
            )
            msg_id = cur.lastrowid
        msg.id = msg_id
        return msg

    def list_chat_messages(self, limit: int = 100) -> list[ChatMessage]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM chat_messages ORDER BY id ASC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            ChatMessage(
                id=r["id"],
                role=r["role"],
                content=r["content"],
                tool_events=json.loads(r["tool_events_json"] or "[]"),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def clear_chat_messages(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM chat_messages")

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> JobApplicationRecord:
        return JobApplicationRecord(
            id=row["id"],
            linkedin_job_id=row["linkedin_job_id"],
            title=row["title"],
            company=row["company"],
            location=row["location"],
            job_url=row["job_url"],
            match_score=row["match_score"],
            match_reason=row["match_reason"],
            status=JobStatus(row["status"]),
            answers_json=json.loads(row["answers_json"] or "[]"),
            error_message=row["error_message"] or "",
            created_at=row["created_at"],
        )
