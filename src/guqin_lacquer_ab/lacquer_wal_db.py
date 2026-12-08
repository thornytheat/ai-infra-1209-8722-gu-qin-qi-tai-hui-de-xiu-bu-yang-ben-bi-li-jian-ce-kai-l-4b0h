from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class OptimisticLockConflictError(RuntimeError):
    """Raised when a BEGIN IMMEDIATE write observes a stale suite version."""

    def __init__(self, suite_id: str, expected_version: int, actual_version: int) -> None:
        self.suite_id = suite_id
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Optimistic lock conflict for suite '{suite_id}': expected v{expected_version}, actual v{actual_version}"
        )


class ReadOnlyStorageError(RuntimeError):
    """Raised when mutating operations are attempted while in readonly_fallback mode."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


@dataclass(frozen=True)
class SuiteSnapshotRecord:
    suite_id: str
    version: int
    config_hash: str
    status: str
    breaker_tripped: bool
    breaker_reason: str
    snapshot: dict[str, Any]
    created_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "suite_id": self.suite_id,
            "version": self.version,
            "config_hash": self.config_hash,
            "status": self.status,
            "breaker_tripped": self.breaker_tripped,
            "breaker_reason": self.breaker_reason,
            "snapshot": self.snapshot,
            "created_at_utc": self.created_at_utc,
        }


def canonical_config_hash(snapshot: dict[str, Any]) -> str:
    payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class LacquerWalStore:
    """SQLite WAL persistence store with BEGIN IMMEDIATE CAS and readonly fallback."""

    def __init__(self, db_path: str | Path, seed_snapshot: dict[str, Any]) -> None:
        self.db_path = Path(db_path)
        self._readonly_fallback = False
        self._fallback_reason = ""
        self._memory_records: dict[tuple[str, int], SuiteSnapshotRecord] = {}
        self._memory_heads: dict[str, int] = {}
        self._conn: sqlite3.Connection | None = None
        self._init_store(seed_snapshot)

    @property
    def storage_mode(self) -> str:
        return "readonly_fallback" if self._readonly_fallback else "sqlite_wal"

    @property
    def is_readonly(self) -> bool:
        return self._readonly_fallback

    @property
    def fallback_reason(self) -> str:
        return self._fallback_reason

    def _init_store(self, seed_snapshot: dict[str, Any]) -> None:
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=5.0,
                isolation_level=None,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS urushi_suite_versions (
                    suite_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    breaker_tripped INTEGER NOT NULL DEFAULT 0,
                    breaker_reason TEXT NOT NULL DEFAULT '',
                    snapshot_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    PRIMARY KEY (suite_id, version)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS urushi_suite_head (
                    suite_id TEXT PRIMARY KEY,
                    active_version INTEGER NOT NULL,
                    active_config_hash TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );
                """
            )
            self._conn = conn
            self._seed_if_empty(seed_snapshot)
        except (OSError, sqlite3.Error) as exc:
            self._readonly_fallback = True
            self._fallback_reason = f"{type(exc).__name__}: {exc}"
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None
            self._seed_memory_only(seed_snapshot)

    def _seed_memory_only(self, seed_snapshot: dict[str, Any]) -> None:
        suite_id = str(seed_snapshot.get("suite_id", "guqin_urushi_ortho_v1"))
        version = int(seed_snapshot.get("version", 1))
        snapshot_copy = json.loads(json.dumps(seed_snapshot))
        snapshot_copy["version"] = version
        cfg_hash = canonical_config_hash(snapshot_copy)
        rec = SuiteSnapshotRecord(
            suite_id=suite_id,
            version=version,
            config_hash=cfg_hash,
            status="ACTIVE",
            breaker_tripped=bool(snapshot_copy.get("breaker_tripped", False)),
            breaker_reason=str(snapshot_copy.get("breaker_reason", "")),
            snapshot=snapshot_copy,
            created_at_utc=_utc_now_iso(),
        )
        self._memory_records[(suite_id, version)] = rec
        self._memory_heads[suite_id] = version

    def _seed_if_empty(self, seed_snapshot: dict[str, Any]) -> None:
        assert self._conn is not None
        suite_id = str(seed_snapshot.get("suite_id", "guqin_urushi_ortho_v1"))
        row = self._conn.execute(
            "SELECT active_version FROM urushi_suite_head WHERE suite_id = ?",
            (suite_id,),
        ).fetchone()
        if row is not None:
            return
        version = int(seed_snapshot.get("version", 1))
        snapshot_copy = json.loads(json.dumps(seed_snapshot))
        snapshot_copy["version"] = version
        cfg_hash = canonical_config_hash(snapshot_copy)
        now_utc = _utc_now_iso()
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            again = self._conn.execute(
                "SELECT active_version FROM urushi_suite_head WHERE suite_id = ?",
                (suite_id,),
            ).fetchone()
            if again is None:
                self._conn.execute(
                    """
                    INSERT INTO urushi_suite_versions
                    (suite_id, version, config_hash, status, breaker_tripped, breaker_reason, snapshot_json, created_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        suite_id,
                        version,
                        cfg_hash,
                        "ACTIVE",
                        1 if snapshot_copy.get("breaker_tripped") else 0,
                        str(snapshot_copy.get("breaker_reason", "")),
                        json.dumps(snapshot_copy, sort_keys=True, ensure_ascii=False),
                        now_utc,
                    ),
                )
                self._conn.execute(
                    """
                    INSERT INTO urushi_suite_head (suite_id, active_version, active_config_hash, updated_at_utc)
                    VALUES (?, ?, ?, ?)
                    """,
                    (suite_id, version, cfg_hash, now_utc),
                )
            self._conn.execute("COMMIT;")
        except Exception:
            self._conn.execute("ROLLBACK;")
            raise

    def get_active(self, suite_id: str) -> SuiteSnapshotRecord:
        if self._readonly_fallback or self._conn is None:
            ver = self._memory_heads[suite_id]
            return self._memory_records[(suite_id, ver)]
        row = self._conn.execute(
            """
            SELECT v.*
            FROM urushi_suite_head h
            JOIN urushi_suite_versions v
              ON v.suite_id = h.suite_id AND v.version = h.active_version
            WHERE h.suite_id = ?
            """,
            (suite_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown suite_id '{suite_id}'")
        return self._row_to_record(row)

    def list_versions(self, suite_id: str) -> list[SuiteSnapshotRecord]:
        if self._readonly_fallback or self._conn is None:
            items = [
                rec for (sid, _), rec in self._memory_records.items() if sid == suite_id
            ]
            return sorted(items, key=lambda r: r.version, reverse=True)
        rows = self._conn.execute(
            "SELECT * FROM urushi_suite_versions WHERE suite_id = ? ORDER BY version DESC",
            (suite_id,),
        ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def commit_new_version(
        self,
        suite_id: str,
        expected_version: int,
        new_snapshot: dict[str, Any],
        status: str = "ACTIVE",
        breaker_tripped: bool = False,
        breaker_reason: str = "",
    ) -> SuiteSnapshotRecord:
        if self._readonly_fallback or self._conn is None:
            raise ReadOnlyStorageError(
                f"Cannot write suite '{suite_id}' in readonly_fallback mode: {self._fallback_reason}"
            )
        now_utc = _utc_now_iso()
        self._conn.execute("BEGIN IMMEDIATE;")
        try:
            head_row = self._conn.execute(
                "SELECT active_version FROM urushi_suite_head WHERE suite_id = ?",
                (suite_id,),
            ).fetchone()
            if head_row is None:
                raise KeyError(f"Suite '{suite_id}' does not exist")
            current_ver = int(head_row["active_version"])
            if current_ver != expected_version:
                raise OptimisticLockConflictError(suite_id, expected_version, current_ver)

            max_row = self._conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS max_ver FROM urushi_suite_versions WHERE suite_id = ?",
                (suite_id,),
            ).fetchone()
            next_version = int(max_row["max_ver"]) + 1
            snapshot_copy = json.loads(json.dumps(new_snapshot))
            snapshot_copy["suite_id"] = suite_id
            snapshot_copy["version"] = next_version
            snapshot_copy["breaker_tripped"] = breaker_tripped
            snapshot_copy["breaker_reason"] = breaker_reason
            cfg_hash = canonical_config_hash(snapshot_copy)

            self._conn.execute(
                "UPDATE urushi_suite_versions SET status = 'SUPERSEDED' WHERE suite_id = ? AND status = 'ACTIVE'",
                (suite_id,),
            )
            self._conn.execute(
                """
                INSERT INTO urushi_suite_versions
                (suite_id, version, config_hash, status, breaker_tripped, breaker_reason, snapshot_json, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    suite_id,
                    next_version,
                    cfg_hash,
                    status,
                    1 if breaker_tripped else 0,
                    breaker_reason,
                    json.dumps(snapshot_copy, sort_keys=True, ensure_ascii=False),
                    now_utc,
                ),
            )
            self._conn.execute(
                """
                UPDATE urushi_suite_head
                SET active_version = ?, active_config_hash = ?, updated_at_utc = ?
                WHERE suite_id = ?
                """,
                (next_version, cfg_hash, now_utc, suite_id),
            )
            self._conn.execute("COMMIT;")
            return SuiteSnapshotRecord(
                suite_id=suite_id,
                version=next_version,
                config_hash=cfg_hash,
                status=status,
                breaker_tripped=breaker_tripped,
                breaker_reason=breaker_reason,
                snapshot=snapshot_copy,
                created_at_utc=now_utc,
            )
        except Exception:
            self._conn.execute("ROLLBACK;")
            raise

    def get_version(self, suite_id: str, version: int) -> SuiteSnapshotRecord:
        if self._readonly_fallback or self._conn is None:
            return self._memory_records[(suite_id, version)]
        row = self._conn.execute(
            "SELECT * FROM urushi_suite_versions WHERE suite_id = ? AND version = ?",
            (suite_id, version),
        ).fetchone()
        if row is None:
            raise KeyError(f"Version v{version} not found for suite '{suite_id}'")
        return self._row_to_record(row)

    def _row_to_record(self, row: sqlite3.Row) -> SuiteSnapshotRecord:
        return SuiteSnapshotRecord(
            suite_id=str(row["suite_id"]),
            version=int(row["version"]),
            config_hash=str(row["config_hash"]),
            status=str(row["status"]),
            breaker_tripped=bool(row["breaker_tripped"]),
            breaker_reason=str(row["breaker_reason"]),
            snapshot=json.loads(str(row["snapshot_json"])),
            created_at_utc=str(row["created_at_utc"]),
        )

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
