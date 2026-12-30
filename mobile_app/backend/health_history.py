"""Local-only SQLite history for explicitly confirmed demo sessions.

Raw recordings are deliberately never written to this database. A session is
stored only after the user confirms the transcript and submits an assessment.
"""
from datetime import datetime, timezone
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from mobile_app.backend.health_profile import HealthProfile


class HealthHistoryStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA secure_delete = ON")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS health_sessions (
                    session_id TEXT PRIMARY KEY,
                    transcription_request_id TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    stt_engine TEXT NOT NULL,
                    stt_text TEXT NOT NULL,
                    confirmed_text TEXT NOT NULL,
                    age_group TEXT,
                    activity_context TEXT,
                    measurements_json TEXT NOT NULL,
                    provenance_json TEXT NOT NULL,
                    model_input_json TEXT NOT NULL,
                    raw_model_output TEXT,
                    delivered_output_json TEXT NOT NULL,
                    controller_result_json TEXT NOT NULL,
                    inference_ms INTEGER,
                    audio_retained INTEGER NOT NULL DEFAULT 0 CHECK (audio_retained = 0)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_health_sessions_created_at
                ON health_sessions(created_at_utc)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS health_follow_ups (
                    session_id TEXT NOT NULL REFERENCES health_sessions(session_id),
                    turn INTEGER NOT NULL CHECK (turn BETWEEN 1 AND 2),
                    created_at_utc TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    controller_result_json TEXT NOT NULL,
                    inference_ms INTEGER NOT NULL,
                    PRIMARY KEY (session_id, turn)
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS personal_profile (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    profile_json TEXT NOT NULL
                )
            """)
            if not any(row["name"] == "profile_snapshot_json" for row in db.execute(
                "PRAGMA table_info(health_sessions)"
            )):
                db.execute("ALTER TABLE health_sessions ADD COLUMN profile_snapshot_json TEXT")

    def read_profile(self):
        with self._connect() as db:
            row = db.execute("SELECT profile_json FROM personal_profile WHERE id = 1").fetchone()
        return HealthProfile.model_validate_json(row["profile_json"]) if row else HealthProfile()

    def save_profile(self, profile):
        with self._connect() as db:
            db.execute("""
                INSERT INTO personal_profile(id, profile_json) VALUES (1, ?)
                ON CONFLICT(id) DO UPDATE SET profile_json = excluded.profile_json
            """, (profile.model_dump_json(),))

    def recent_sessions(self):
        with self._connect() as db:
            rows = db.execute("""
                SELECT session_id, created_at_utc, delivered_output_json, controller_result_json,
                       measurements_json, profile_snapshot_json
                FROM health_sessions ORDER BY created_at_utc DESC, rowid DESC LIMIT 20
            """).fetchall()
        items = []
        for row in rows:
            decision = json.loads(row["controller_result_json"])
            output = json.loads(row["delivered_output_json"])
            measurements = json.loads(row["measurements_json"])
            snapshot = row["profile_snapshot_json"]
            items.append(dict(
                session_id=row["session_id"], created_at=row["created_at_utc"],
                provider=decision.get("provider_requested"),
                response_source=decision.get("response_source"),
                bpm=measurements.get("bpm_used"), spo2=measurements.get("spo2_used"), simulated=any(
                    isinstance(v, dict) and v.get("source") == "simulated" for v in measurements.values()
                ), risk_level=output.get("risk_level"),
                summary=output.get("recommendation"), profile_used=json.loads(snapshot) if snapshot else {},
            ))
        return items

    def save_follow_up(self, *, session_id, turn, answer, decision, inference_ms):
        with self._connect() as db:
            db.execute("""
                INSERT INTO health_follow_ups
                    (session_id, turn, created_at_utc, answer, controller_result_json, inference_ms)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (session_id, turn, datetime.now(timezone.utc).isoformat(timespec="seconds"), answer,
                  json.dumps(decision, ensure_ascii=False), inference_ms))

    def save_session(self, *, session_id, request_id, engine, stt_text,
                     confirmed_text, model_input, provenance, measurements,
                     controller_result, inference_ms, profile_used=None):
        delivered = controller_result.get("delivered_output") or {}
        record = (
            session_id,
            request_id,
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            engine,
            stt_text,
            confirmed_text,
            model_input.get("age_group"),
            model_input.get("activity_context"),
            json.dumps(measurements, ensure_ascii=False, separators=(",", ":")),
            json.dumps(provenance, ensure_ascii=False, separators=(",", ":")),
            json.dumps(model_input, ensure_ascii=False, separators=(",", ":")),
            controller_result.get("raw_model_output"),
            json.dumps(delivered, ensure_ascii=False, separators=(",", ":")),
            json.dumps(controller_result, ensure_ascii=False, separators=(",", ":")),
            inference_ms,
            json.dumps(profile_used, ensure_ascii=False) if profile_used is not None else None,
        )
        with self._connect() as db:
            db.execute("""
                INSERT INTO health_sessions (
                    session_id, transcription_request_id, created_at_utc,
                    stt_engine, stt_text, confirmed_text, age_group,
                    activity_context, measurements_json, provenance_json,
                    model_input_json, raw_model_output, delivered_output_json,
                    controller_result_json, inference_ms, profile_snapshot_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, record)

