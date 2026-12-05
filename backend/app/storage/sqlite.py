"""
SQLite-backed Storage Repository for Digital Twin of the Shoulder.

PERSISTENCE BEHAVIOR:
- Data persists across server restarts in a local SQLite file (default: data/shoulder_twin.db).
- User accounts, cryptographically hashed passwords with salt, active sessions, password reset tokens,
  single-use invitations, and comprehensive audit logs are maintained in relational SQLite tables.
- All ResearchCase fields (including nested demographics, imaging, segmentation,
  meshes, landmarks, measurements, implant plan, assigned doctors, and clinical reports) are fully serialized and retained.
- Uses parameterized SQL queries exclusively.
"""

from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import getpass
import json
import logging
import os
import secrets
import sqlite3
import stat
import subprocess
import threading
import uuid
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    import fcntl  # type: ignore
except ImportError:
    fcntl = None  # type: ignore

try:
    import msvcrt  # type: ignore
except ImportError:
    msvcrt = None  # type: ignore

from ..config import settings
from ..models.case import ResearchCase, CaseCreateRequest, CaseStatus, PatientDemographics, AnatomicalSide
from ..models.user import UserProfile, UserRole, AuditLogRecord, UserCreateRequest
from ..services.auth_service import hash_password, verify_password, generate_session_token, generate_reset_token, hash_token

logger = logging.getLogger(__name__)


LATEST_SQLITE_SCHEMA_VERSION = 6

_DB_LOCKS_GUARD = threading.Lock()
_DB_THREAD_LOCKS: Dict[str, threading.RLock] = {}


def _get_thread_lock(db_path: str) -> threading.RLock:
    key = ":memory:" if db_path == ":memory:" else os.path.abspath(db_path)
    with _DB_LOCKS_GUARD:
        lock = _DB_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _DB_THREAD_LOCKS[key] = lock
        return lock


def _dump_model(model: Any) -> Dict[str, Any]:
    """Resilient Pydantic v1 (.dict()) and v2 (.model_dump()) serializer."""
    if hasattr(model, "model_dump"):
        return model.model_dump()
    if hasattr(model, "dict"):
        return model.dict()
    if isinstance(model, dict):
        return model
    return dict(model)


def _dump_json_value(value: Any, default_json: Optional[str]) -> Optional[str]:
    if value is None:
        return default_json
    if isinstance(value, list):
        serialized = [_dump_model(item) if not isinstance(item, (dict, list, str, int, float, bool)) and item is not None else item for item in value]
        return json.dumps(serialized)
    if isinstance(value, dict):
        return json.dumps(value)
    return json.dumps(_dump_model(value))


def _parse_json_list(raw: Any) -> List[Any]:
    """Parse JSON list safely, converting NULL, empty strings, and literal JSON 'null' into []."""
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return raw
    parsed = json.loads(raw)
    if not isinstance(parsed, list):
        return []
    return parsed


def _parse_json_optional(raw: Any, default: Any = None) -> Any:
    """Parse nullable JSON payloads safely."""
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    parsed = json.loads(raw)
    if parsed is None:
        return default
    return parsed


def _row_val(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    return row[key] if key in row.keys() else default


def _restrict_backup_permissions(path: str) -> None:
    """Restrict backup file access to owner-only on POSIX, or narrow ACL on Windows where possible."""
    if os.name == "posix":
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        return
    if os.name == "nt":
        # Windows does not enforce POSIX 0o600 via os.chmod; apply a user-only DACL via icacls when available.
        try:
            username = (os.environ.get("USERNAME") or getpass.getuser()).strip()
            domain = os.environ.get("USERDOMAIN", "").strip()
            principal = f"{domain}\\{username}" if domain and "\\" not in username else username
            result = subprocess.run(
                ["icacls", path, "/inheritance:r", "/grant:r", f"{principal}:(R,W,D)"],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                logger.warning(
                    "Windows ACL restriction on backup '%s' exited with code %s.",
                    path,
                    result.returncode,
                )
        except OSError as exc:
            logger.warning("Could not restrict Windows ACL on backup '%s': %s", path, exc)


class SqliteCaseStore:
    def __init__(self, db_path: Optional[str] = None):
        """Construct the store configuration without touching disk, running migrations, or seeding users."""
        self.db_path = db_path or settings.DATABASE_PATH
        self.last_backup_path: Optional[str] = None
        self._initialized = False

    def close(self) -> None:
        """No-op connection close for interface parity with PostgresCaseStore."""
        pass

    @contextmanager
    def _get_connection(self):
        # Ensure parent directory exists
        if self.db_path != ":memory:":
            parent_dir = os.path.dirname(os.path.abspath(self.db_path))
            if parent_dir and not os.path.exists(parent_dir):
                os.makedirs(parent_dir, exist_ok=True)

        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 15000;")
            yield conn
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @contextmanager
    def _migration_lock(self):
        """Serialize initialization and migrations across threads and worker processes."""
        thread_lock = _get_thread_lock(self.db_path)
        with thread_lock:
            if self.db_path == ":memory:":
                yield
                return

            parent_dir = os.path.dirname(os.path.abspath(self.db_path))
            if parent_dir and not os.path.exists(parent_dir):
                os.makedirs(parent_dir, exist_ok=True)

            lock_path = f"{self.db_path}.migration.lock"
            flags = os.O_CREAT | os.O_RDWR
            if os.name == "posix":
                fd = os.open(lock_path, flags, 0o600)
                os.chmod(lock_path, 0o600)
            else:
                fd = os.open(lock_path, flags)

            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                elif msvcrt is not None:
                    try:
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                    except OSError:
                        pass
                yield
            finally:
                try:
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    elif msvcrt is not None:
                        try:
                            os.lseek(fd, 0, os.SEEK_SET)
                            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                        except OSError:
                            pass
                finally:
                    os.close(fd)

    def _create_pre_migration_backup(self) -> Optional[str]:
        """Create and integrity-verify an atomic SQLite online backup before mutating the source DB."""
        if self.db_path == ":memory:" or not os.path.isfile(self.db_path) or os.path.getsize(self.db_path) == 0:
            return None

        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        candidate = f"{self.db_path}.pre_migration_{timestamp}.bak"
        if os.path.exists(candidate):
            candidate = f"{self.db_path}.pre_migration_{timestamp}_{uuid.uuid4().hex[:6]}.bak"

        if os.name == "posix":
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            os.close(fd)

        src_conn = sqlite3.connect(self.db_path, timeout=30.0)
        dst_conn = sqlite3.connect(candidate, timeout=30.0)
        try:
            src_conn.backup(dst_conn)
            integrity_row = dst_conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity_row or integrity_row[0] != "ok":
                raise RuntimeError(
                    f"Pre-migration SQLite backup integrity check failed: {integrity_row[0] if integrity_row else 'empty'}"
                )
        except Exception:
            dst_conn.close()
            src_conn.close()
            if os.path.exists(candidate):
                try:
                    os.remove(candidate)
                except OSError:
                    pass
            raise
        finally:
            try:
                dst_conn.close()
            except sqlite3.Error:
                pass
            try:
                src_conn.close()
            except sqlite3.Error:
                pass

        _restrict_backup_permissions(candidate)
        self.last_backup_path = candidate
        logger.info("Created and verified pre-migration SQLite backup at '%s'", candidate)
        return candidate

    @staticmethod
    def _expected_schema_spec() -> Tuple[Set[str], List[Tuple[str, str]], List[Tuple[str, str]], List[Tuple[str, str]]]:
        expected_tables = {
            "schema_migrations",
            "cases",
            "users",
            "sessions",
            "password_resets",
            "invitations",
            "audit_logs",
            "digital_twin_versions",
            "evidence_audit_events",
        }
        expected_cases_columns: List[Tuple[str, str]] = [
            ("is_demo", "INTEGER NOT NULL DEFAULT 0"),
            ("status", "TEXT NOT NULL DEFAULT 'created'"),
            ("subject_id", "TEXT"),
            ("affected_side", "TEXT"),
            ("imaging_json", "TEXT"),
            ("segmentation_job_json", "TEXT"),
            ("meshes_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("landmarks_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("measurements_json", "TEXT"),
            ("planning_measurements_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("implant_plan_json", "TEXT"),
            ("planning_versions_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("implant_assets_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("implant_reference_points_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("registration_json", "TEXT"),
            ("bone_quality_metrics_json", "TEXT"),
            ("evidence_intelligence_json", "TEXT"),
            ("reports_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("viewer_preferences_json", "TEXT"),
            ("created_by_user_id", "TEXT"),
            ("assigned_doctor_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("is_archived", "INTEGER NOT NULL DEFAULT 0"),
        ]
        expected_user_columns: List[Tuple[str, str]] = [
            ("updated_at", "TEXT"),
            ("last_login_at", "TEXT"),
        ]
        expected_reset_columns: List[Tuple[str, str]] = [
            ("is_used", "INTEGER NOT NULL DEFAULT 0"),
        ]
        return expected_tables, expected_cases_columns, expected_user_columns, expected_reset_columns

    def _inspect_migration_need(self) -> Tuple[int, bool, bool]:
        """Inspect current schema version and missing tables/columns without mutating existing DB files."""
        if self.db_path == ":memory:" or not os.path.isfile(self.db_path) or os.path.getsize(self.db_path) == 0:
            return 0, True, False

        expected_tables, expected_cases_cols, expected_user_cols, expected_reset_cols = self._expected_schema_spec()
        abs_path = os.path.abspath(self.db_path)
        conn = sqlite3.connect(f"file:{abs_path}?mode=ro", uri=True, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.cursor()
            existing_tables = {
                row["name"]
                for row in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if not existing_tables:
                return 0, True, False

            current_version = 0
            if "schema_migrations" in existing_tables:
                version_row = cur.execute(
                    "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations"
                ).fetchone()
                current_version = int(version_row["v"])

            missing_schema = not expected_tables.issubset(existing_tables)
            if not missing_schema:
                cols = {row["name"] for row in cur.execute("PRAGMA table_info(cases)").fetchall()}
                if any(col_name not in cols for col_name, _ in expected_cases_cols):
                    missing_schema = True
            if not missing_schema:
                cols = {row["name"] for row in cur.execute("PRAGMA table_info(users)").fetchall()}
                if any(col_name not in cols for col_name, _ in expected_user_cols):
                    missing_schema = True
            if not missing_schema:
                cols = {row["name"] for row in cur.execute("PRAGMA table_info(password_resets)").fetchall()}
                if any(col_name not in cols for col_name, _ in expected_reset_cols):
                    missing_schema = True
            if not missing_schema:
                ev_cols = {row["name"] for row in cur.execute("PRAGMA table_info(evidence_audit_events)").fetchall()}
                ev_fks = cur.execute("PRAGMA foreign_key_list(evidence_audit_events)").fetchall()
                if "case_deleted" not in ev_cols or "retention_policy" not in ev_cols or len(ev_fks) > 0:
                    missing_schema = True

            needs_migration = (current_version < LATEST_SQLITE_SCHEMA_VERSION) or missing_schema
            needs_backup = needs_migration
            return current_version, needs_migration, needs_backup
        finally:
            conn.close()

    def _ensure_missing_columns(
        self,
        cursor: sqlite3.Cursor,
        table_name: str,
        columns: List[Tuple[str, str]],
    ) -> None:
        existing_columns = {row["name"] for row in cursor.execute(f"PRAGMA table_info({table_name})").fetchall()}
        for col_name, col_def in columns:
            if col_name not in existing_columns:
                cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")

    def _apply_migrations(self, conn: sqlite3.Connection, current_version: int) -> None:
        """Apply incremental, version-gated SQLite schema migrations inside an active BEGIN IMMEDIATE transaction."""
        cursor = conn.cursor()
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                description TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )
        ver_row = cursor.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations").fetchone()
        effective_version = max(current_version, int(ver_row["v"]))

        v1_cases_columns: List[Tuple[str, str]] = [
            ("is_demo", "INTEGER NOT NULL DEFAULT 0"),
            ("status", "TEXT NOT NULL DEFAULT 'created'"),
            ("subject_id", "TEXT"),
            ("affected_side", "TEXT"),
            ("imaging_json", "TEXT"),
            ("segmentation_job_json", "TEXT"),
            ("meshes_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("landmarks_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("measurements_json", "TEXT"),
            ("planning_measurements_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("implant_plan_json", "TEXT"),
            ("implant_assets_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("implant_reference_points_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("reports_json", "TEXT NOT NULL DEFAULT '[]'"),
        ]
        v2_cases_columns: List[Tuple[str, str]] = [
            ("planning_versions_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("viewer_preferences_json", "TEXT"),
        ]
        v3_cases_columns: List[Tuple[str, str]] = [
            ("created_by_user_id", "TEXT"),
            ("assigned_doctor_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("is_archived", "INTEGER NOT NULL DEFAULT 0"),
        ]
        v4_cases_columns: List[Tuple[str, str]] = [
            ("registration_json", "TEXT"),
            ("bone_quality_metrics_json", "TEXT"),
        ]

        if effective_version < 1:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS cases (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    is_demo INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'created',
                    subject_id TEXT NOT NULL DEFAULT '',
                    affected_side TEXT NOT NULL DEFAULT 'right',
                    demographics_json TEXT NOT NULL,
                    imaging_json TEXT,
                    segmentation_job_json TEXT,
                    meshes_json TEXT NOT NULL DEFAULT '[]',
                    landmarks_json TEXT NOT NULL DEFAULT '[]',
                    measurements_json TEXT,
                    planning_measurements_json TEXT NOT NULL DEFAULT '[]',
                    implant_plan_json TEXT,
                    implant_assets_json TEXT NOT NULL DEFAULT '[]',
                    implant_reference_points_json TEXT NOT NULL DEFAULT '[]',
                    reports_json TEXT NOT NULL DEFAULT '[]'
                )
                """
            )
            self._ensure_missing_columns(cursor, "cases", v1_cases_columns)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_cases_created_at ON cases(created_at DESC)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_cases_subject_id ON cases(subject_id)")

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT UNIQUE NOT NULL,
                    hashed_password TEXT NOT NULL,
                    salt TEXT NOT NULL,
                    full_name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    title TEXT,
                    specialty TEXT,
                    organization TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                )
                """
            )
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_users_email ON users(email)")

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    ip_address TEXT,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at)")

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS password_resets (
                    token TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                )
                """
            )

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id TEXT PRIMARY KEY,
                    user_id TEXT,
                    user_email TEXT,
                    action TEXT NOT NULL,
                    resource_type TEXT NOT NULL,
                    resource_id TEXT,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    ip_address TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_audit_created_at ON audit_logs(created_at DESC)")

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS digital_twin_versions (
                    id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL,
                    version_number INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    user_id TEXT,
                    user_email TEXT,
                    segmentation_version INTEGER,
                    landmark_state_json TEXT NOT NULL DEFAULT '[]',
                    implant_state_json TEXT NOT NULL DEFAULT '{}',
                    measurement_state_json TEXT NOT NULL DEFAULT '[]',
                    model_refs_json TEXT NOT NULL DEFAULT '[]',
                    change_description TEXT NOT NULL DEFAULT '',
                    UNIQUE(case_id, version_number)
                )
                """
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_dt_versions_case ON digital_twin_versions(case_id, version_number DESC)"
            )
            cursor.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                (1, "Initial ShoulderTwin SQLite schema", datetime.now(timezone.utc).isoformat()),
            )

        if effective_version < 2:
            self._ensure_missing_columns(cursor, "cases", v2_cases_columns)
            self._ensure_missing_columns(
                cursor,
                "users",
                [("updated_at", "TEXT"), ("last_login_at", "TEXT")],
            )
            cursor.execute("UPDATE users SET updated_at = created_at WHERE updated_at IS NULL")
            self._ensure_missing_columns(
                cursor,
                "password_resets",
                [("is_used", "INTEGER NOT NULL DEFAULT 0")],
            )
            cursor.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                (
                    2,
                    "Add planning, implant assets, user timestamps, and reset flags",
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

        if effective_version < 3:
            self._ensure_missing_columns(cursor, "cases", v3_cases_columns)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_cases_is_archived ON cases(is_archived)")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS invitations (
                    id TEXT PRIMARY KEY,
                    token TEXT UNIQUE NOT NULL,
                    email TEXT NOT NULL,
                    full_name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    title TEXT,
                    specialty TEXT,
                    organization TEXT,
                    assigned_case_ids_json TEXT NOT NULL DEFAULT '[]',
                    created_by_user_id TEXT,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    is_used INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_invitations_token ON invitations(token)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_invitations_email ON invitations(email)")
            cursor.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                (
                    3,
                    "Add invitations, case ownership, archive flag, and doctor assignments",
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

        if effective_version < 4:
            self._ensure_missing_columns(cursor, "cases", v4_cases_columns)
            cursor.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                (
                    4,
                    "Add registration_json, bone_quality_metrics_json, and missing legacy columns",
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

        if effective_version < 5:
            self._ensure_missing_columns(cursor, "cases", [("evidence_intelligence_json", "TEXT")])
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS evidence_audit_events (
                    id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL,
                    structure_key TEXT NOT NULL,
                    previous_status TEXT,
                    new_status TEXT NOT NULL,
                    action TEXT NOT NULL,
                    reviewer_id TEXT,
                    reviewer_email TEXT,
                    notes TEXT,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(case_id) REFERENCES cases(id) ON DELETE CASCADE
                )
                """
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_evidence_audit_case ON evidence_audit_events(case_id, created_at DESC)"
            )
            cursor.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                (
                    5,
                    "Add evidence_intelligence_json and evidence_audit_events for Module 1",
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

        if effective_version < 6:
            ev_cols = {
                row["name"]
                for row in cursor.execute("PRAGMA table_info(evidence_audit_events)").fetchall()
            }
            ev_fks = cursor.execute("PRAGMA foreign_key_list(evidence_audit_events)").fetchall()
            if "case_deleted" not in ev_cols or "retention_policy" not in ev_cols or len(ev_fks) > 0:
                case_deleted_expr = "COALESCE(case_deleted, 0)" if "case_deleted" in ev_cols else "0"
                retention_expr = "COALESCE(retention_policy, 'retained_no_phi')" if "retention_policy" in ev_cols else "'retained_no_phi'"
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS evidence_audit_events_v6 (
                        id TEXT PRIMARY KEY,
                        case_id TEXT NOT NULL,
                        structure_key TEXT NOT NULL,
                        previous_status TEXT,
                        new_status TEXT NOT NULL,
                        action TEXT NOT NULL,
                        reviewer_id TEXT,
                        reviewer_email TEXT,
                        notes TEXT,
                        details_json TEXT NOT NULL DEFAULT '{}',
                        case_deleted INTEGER NOT NULL DEFAULT 0,
                        retention_policy TEXT NOT NULL DEFAULT 'retained_no_phi',
                        created_at TEXT NOT NULL
                    )
                    """
                )
                cursor.execute(
                    f"""
                    INSERT INTO evidence_audit_events_v6 (
                        id, case_id, structure_key, previous_status, new_status,
                        action, reviewer_id, reviewer_email, notes, details_json,
                        case_deleted, retention_policy, created_at
                    )
                    SELECT
                        id, case_id, structure_key, previous_status, new_status,
                        action, reviewer_id, reviewer_email, notes, details_json,
                        {case_deleted_expr}, {retention_expr}, created_at
                    FROM evidence_audit_events
                    """
                )
                cursor.execute("DROP TABLE evidence_audit_events")
                cursor.execute("ALTER TABLE evidence_audit_events_v6 RENAME TO evidence_audit_events")
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS idx_evidence_audit_case ON evidence_audit_events(case_id, created_at DESC)"
                )
            cursor.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?)",
                (
                    6,
                    "Retain non-PHI evidence_audit_events across case deletion with case_deleted tombstone",
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

        # Defensive column verification in case a pre-existing DB lacks newly audited columns
        _, expected_cases_cols, expected_user_cols, expected_reset_cols = self._expected_schema_spec()
        self._ensure_missing_columns(cursor, "cases", expected_cases_cols)
        self._ensure_missing_columns(cursor, "users", expected_user_cols)
        self._ensure_missing_columns(cursor, "password_resets", expected_reset_cols)

    def initialize(self) -> None:
        """Initialize schema, run verified atomic migrations, and bootstrap initial users."""
        self.last_backup_path = None
        with self._migration_lock():
            current_version, needs_migration, needs_backup = self._inspect_migration_need()

            if needs_backup:
                self._create_pre_migration_backup()

            if needs_migration or self.db_path == ":memory:":
                if self.db_path != ":memory:":
                    parent_dir = os.path.dirname(os.path.abspath(self.db_path))
                    if parent_dir and not os.path.exists(parent_dir):
                        os.makedirs(parent_dir, exist_ok=True)

                mig_conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
                mig_conn.row_factory = sqlite3.Row
                try:
                    mig_conn.execute("PRAGMA foreign_keys = ON;")
                    mig_conn.execute("PRAGMA busy_timeout = 15000;")
                    mig_conn.execute("BEGIN IMMEDIATE;")
                    self._apply_migrations(mig_conn, current_version)
                    mig_conn.execute("COMMIT;")
                except Exception:
                    if mig_conn.in_transaction:
                        try:
                            mig_conn.execute("ROLLBACK;")
                        except sqlite3.Error:
                            pass
                    raise
                finally:
                    mig_conn.close()

            # Seed initial default users if none exist (development only)
            self._seed_default_users()
            # Bootstrap first production admin if users table contains no admin and env vars are provided
            self._bootstrap_initial_admin()
            self._initialized = True

    def _init_db(self) -> None:
        """Backward-compatible alias delegating to explicit initialize()."""
        self.initialize()

    def _bootstrap_initial_admin(self) -> None:
        """
        Create the first admin account idempotently if no admin exists in users table and credentials are set.
        SECURITY POLICY:
        - If ANY admin account exists, do nothing (preserve existing admin users and credentials).
        - If an account with INITIAL_ADMIN_EMAIL already exists as a non-admin, NEVER silently elevate or overwrite it
          (avoids privilege escalation and preserves existing users and passwords).
        - Only create the Admin account if no admin exists AND no user conflict exists for INITIAL_ADMIN_EMAIL.
        """
        admin_email = os.getenv("INITIAL_ADMIN_EMAIL", "").strip().lower()
        admin_password = os.getenv("INITIAL_ADMIN_PASSWORD", "")
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM users WHERE role = 'admin' LIMIT 1")
            if cursor.fetchone():
                return  # Admin already exists; never overwrite existing admin

            if not admin_email or not admin_password:
                logger.warning(
                    "Admin bootstrap skipped: No admin account exists in SQLite database and INITIAL_ADMIN_EMAIL / INITIAL_ADMIN_PASSWORD are not configured."
                )
                return

            if len(admin_password) < 8:
                logger.warning(
                    "Admin bootstrap skipped: INITIAL_ADMIN_PASSWORD must be at least 8 characters."
                )
                return

            cursor.execute("SELECT id, role, email FROM users WHERE LOWER(email) = LOWER(?)", (admin_email,))
            existing_user = cursor.fetchone()
            if existing_user:
                # Security safeguard: Refuse silent privilege elevation of existing non-admin
                logger.warning(
                    "Admin bootstrap skipped: User '%s' already exists with role '%s'. Refusing silent elevation to Admin.",
                    admin_email,
                    existing_user["role"],
                )
                return

            now_iso = datetime.now(timezone.utc).isoformat()
            user_id = f"usr-{uuid.uuid4().hex[:8]}"
            hashed, salt = hash_password(admin_password)
            cursor.execute(
                """
                INSERT INTO users (
                    id, email, hashed_password, salt, full_name, role,
                    title, specialty, organization, is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    user_id,
                    admin_email,
                    hashed,
                    salt,
                    os.getenv("INITIAL_ADMIN_NAME", "Systems Administrator"),
                    UserRole.ADMIN.value,
                    "Lead Administrator",
                    "Medical Imaging Infrastructure",
                    "ShoulderTwin Core Operations",
                    now_iso,
                    now_iso,
                ),
            )

            cursor.execute(
                """
                INSERT INTO audit_logs (
                    id, user_id, user_email, action, resource_type, resource_id, details_json, created_at
                ) VALUES (?, ?, ?, 'INITIAL_ADMIN_BOOTSTRAPPED', 'user', ?, '{}', ?)
                """,
                (f"aud-{uuid.uuid4().hex[:10]}", user_id, admin_email, user_id, now_iso),
            )
            conn.commit()

    def _seed_default_users(self) -> None:
        """Seed initial real accounts for Doctor, Researcher, and Administrator in development mode only."""
        if not settings.ALLOW_DEV_SEEDING or settings.ENVIRONMENT == "production":
            return

        default_accounts = [
            {
                "email": "doctor@shouldertwin.org",
                "password": "DoctorPass123!",
                "fullName": "Dr. Sharma",
                "role": UserRole.DOCTOR.value,
                "title": "MD, FRCS (Tr & Orth)",
                "specialty": "Shoulder & Elbow Reconstruction",
                "organization": "Department of Orthopedic Surgery",
            },
            {
                "email": "researcher@shouldertwin.org",
                "password": "ResearcherPass123!",
                "fullName": "Dr. Sarah Chen",
                "role": UserRole.RESEARCHER.value,
                "title": "PhD",
                "specialty": "Computational Biomechanics & Morphometry",
                "organization": "Orthopedic Biomechanics Research Institute",
            },
            {
                "email": "admin@shouldertwin.org",
                "password": "AdminPass123!",
                "fullName": "Systems Administrator",
                "role": UserRole.ADMIN.value,
                "title": "Lead Administrator",
                "specialty": "Medical Imaging Infrastructure",
                "organization": "ShoulderTwin Core Operations",
            },
        ]

        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            for acc in default_accounts:
                cursor.execute("SELECT id FROM users WHERE LOWER(email) = LOWER(?)", (acc["email"],))
                if not cursor.fetchone():
                    user_id = f"usr-{uuid.uuid4().hex[:8]}"
                    hashed_pw, salt = hash_password(acc["password"])
                    cursor.execute(
                        """
                        INSERT INTO users (
                            id, email, hashed_password, salt, full_name, role,
                            title, specialty, organization, is_active, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                        """,
                        (
                            user_id,
                            acc["email"].lower(),
                            hashed_pw,
                            salt,
                            acc["fullName"],
                            acc["role"],
                            acc["title"],
                            acc["specialty"],
                            acc["organization"],
                            now_iso,
                            now_iso,
                        ),
                    )
            conn.commit()

    # ================= User & Session Management =================

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM users WHERE LOWER(email) = LOWER(?)", (email.strip(),))
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_user_by_id(self, user_id: str) -> Optional[UserProfile]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return UserProfile(
                id=row["id"],
                email=row["email"],
                fullName=row["full_name"],
                role=UserRole(row["role"]),
                title=row["title"],
                specialty=row["specialty"],
                organization=row["organization"],
                isActive=bool(row["is_active"]),
                createdAt=row["created_at"],
                lastLoginAt=row["last_login_at"],
            )

    def list_users(self) -> List[UserProfile]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM users ORDER BY created_at ASC")
            rows = cursor.fetchall()
            return [
                UserProfile(
                    id=row["id"],
                    email=row["email"],
                    fullName=row["full_name"],
                    role=UserRole(row["role"]),
                    title=row["title"],
                    specialty=row["specialty"],
                    organization=row["organization"],
                    isActive=bool(row["is_active"]),
                    createdAt=row["created_at"],
                    lastLoginAt=row["last_login_at"],
                )
                for row in rows
            ]

    def create_user(
        self,
        email: Any,
        password: Optional[str] = None,
        full_name: Optional[str] = None,
        role: Optional[UserRole] = None,
        title: Optional[str] = None,
        specialty: Optional[str] = None,
        organization: Optional[str] = None,
    ) -> UserProfile:
        if hasattr(email, "email") and hasattr(email, "password"):
            req = email
            email_val = req.email.strip().lower()
            password_val = req.password
            full_name_val = getattr(req, "fullName", getattr(req, "full_name", "")).strip()
            role_val = req.role.value if hasattr(req.role, "value") else str(req.role)
            title_val = getattr(req, "title", None)
            specialty_val = getattr(req, "specialty", None)
            org_val = getattr(req, "organization", None)
        else:
            email_val = str(email).strip().lower()
            password_val = password or ""
            full_name_val = full_name.strip() if full_name else ""
            role_val = role.value if hasattr(role, "value") else str(role)
            title_val = title
            specialty_val = specialty
            org_val = organization

        user_id = f"usr-{uuid.uuid4().hex[:8]}"
        hashed_pw, salt = hash_password(password_val)
        now_iso = datetime.now(timezone.utc).isoformat()

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO users (
                    id, email, hashed_password, salt, full_name, role,
                    title, specialty, organization, is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    user_id,
                    email_val,
                    hashed_pw,
                    salt,
                    full_name_val,
                    role_val,
                    title_val,
                    specialty_val,
                    org_val,
                    now_iso,
                    now_iso,
                ),
            )
            conn.commit()

        return self.get_user_by_id(user_id)

    def update_password(self, user_id: str, new_password: str) -> bool:
        hashed_pw, salt = hash_password(new_password)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE users SET hashed_password = ?, salt = ?, updated_at = ? WHERE id = ?",
                (hashed_pw, salt, now_iso, user_id),
            )
            # Invalidate all prior sessions for security
            cursor.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            conn.commit()
            return cursor.rowcount > 0

    def update_user_profile(
        self,
        user_id: str,
        full_name: Optional[str] = None,
        title: Optional[str] = None,
        specialty: Optional[str] = None,
        organization: Optional[str] = None,
        role: Optional[UserRole] = None,
        is_active: Optional[bool] = None,
    ) -> Optional[UserProfile]:
        existing = self.get_user_by_id(user_id)
        if not existing:
            return None

        now_iso = datetime.now(timezone.utc).isoformat()
        new_name = full_name if full_name is not None else existing.fullName
        new_title = title if title is not None else existing.title
        new_spec = specialty if specialty is not None else existing.specialty
        new_org = organization if organization is not None else existing.organization
        new_role = role.value if role is not None else existing.role.value
        new_active = int(is_active) if is_active is not None else int(existing.isActive)

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE users SET
                    full_name = ?,
                    title = ?,
                    specialty = ?,
                    organization = ?,
                    role = ?,
                    is_active = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (new_name, new_title, new_spec, new_org, new_role, new_active, now_iso, user_id),
            )
            if is_active is False:
                # Immediate session revocation when user is deactivated
                cursor.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            conn.commit()

        return self.get_user_by_id(user_id)

    def update_user_status(self, user_id: str, is_active: bool) -> Optional[UserProfile]:
        return self.update_user_profile(user_id=user_id, is_active=is_active)

    def create_session(self, user_id: str, ip_address: Optional[str] = None, hours_valid: int = 24) -> Tuple[str, str]:
        token = generate_session_token()
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(hours=hours_valid)
        now_iso = now.isoformat()
        expires_iso = expires_at.isoformat()

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO sessions (token, user_id, created_at, expires_at, ip_address) VALUES (?, ?, ?, ?, ?)",
                (token, user_id, now_iso, expires_iso, ip_address),
            )
            cursor.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_iso, user_id))
            conn.commit()

        return token, expires_iso

    def get_user_by_session_token(self, token: str) -> Optional[UserProfile]:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT u.* FROM users u
                JOIN sessions s ON u.id = s.user_id
                WHERE s.token = ? AND s.expires_at > ? AND u.is_active = 1
                """,
                (token, now_iso),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return UserProfile(
                id=row["id"],
                email=row["email"],
                fullName=row["full_name"],
                role=UserRole(row["role"]),
                title=row["title"],
                specialty=row["specialty"],
                organization=row["organization"],
                isActive=bool(row["is_active"]),
                createdAt=row["created_at"],
                lastLoginAt=row["last_login_at"],
            )

    def delete_session(self, token: str) -> bool:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM sessions WHERE token = ?", (token,))
            conn.commit()
            return cursor.rowcount > 0

    def create_password_reset(self, user_id: str, minutes_valid: int = 60) -> str:
        raw_token = generate_reset_token()
        hashed_token = hash_token(raw_token)
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(minutes=minutes_valid)

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO password_resets (token, user_id, created_at, expires_at, is_used) VALUES (?, ?, ?, ?, 0)",
                (hashed_token, user_id, now.isoformat(), expires_at.isoformat()),
            )
            conn.commit()

        return raw_token

    def verify_and_use_reset_token(self, token: str) -> Optional[str]:
        """Returns user_id if token is valid and unexpired, then marks it used."""
        now_iso = datetime.now(timezone.utc).isoformat()
        hashed_token = hash_token(token)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT user_id FROM password_resets WHERE token = ? AND expires_at > ? AND is_used = 0",
                (hashed_token, now_iso),
            )
            row = cursor.fetchone()
            if not row:
                return None
            user_id = row["user_id"]
            cursor.execute("UPDATE password_resets SET is_used = 1 WHERE token = ?", (hashed_token,))
            conn.commit()
            return user_id

    # ================= Doctor Invitation Management =================

    def create_invitation(
        self,
        email: str,
        full_name: str,
        role: UserRole = UserRole.DOCTOR,
        title: Optional[str] = None,
        specialty: Optional[str] = None,
        organization: Optional[str] = None,
        assigned_case_ids: Optional[List[str]] = None,
        created_by_user_id: Optional[str] = None,
        expires_in_hours: int = 48,
    ) -> Dict[str, Any]:
        token = secrets.token_urlsafe(32)
        invitation_id = f"inv-{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc)
        expires = now + timedelta(hours=expires_in_hours)
        cases_json = json.dumps(assigned_case_ids or [])

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO invitations (
                    id, token, email, full_name, role, title, specialty,
                    organization, assigned_case_ids_json, created_by_user_id,
                    created_at, expires_at, is_used
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    invitation_id,
                    token,
                    email.strip().lower(),
                    full_name.strip(),
                    role.value if hasattr(role, "value") else str(role),
                    title,
                    specialty,
                    organization,
                    cases_json,
                    created_by_user_id,
                    now.isoformat(),
                    expires.isoformat(),
                ),
            )
            conn.commit()

        return {
            "id": invitation_id,
            "token": token,
            "email": email.strip().lower(),
            "fullName": full_name.strip(),
            "role": role,
            "title": title,
            "specialty": specialty,
            "organization": organization,
            "assignedCaseIds": assigned_case_ids or [],
            "createdAt": now.isoformat(),
            "expiresAt": expires.isoformat(),
            "isUsed": False,
            "isExpired": False,
        }

    def get_invitation_by_token(self, token: str) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM invitations WHERE token = ?", (token,))
            row = cursor.fetchone()
            if not row:
                return None
            expires_at = datetime.fromisoformat(row["expires_at"])
            is_expired = datetime.now(timezone.utc) > expires_at
            return {
                "id": row["id"],
                "token": row["token"],
                "email": row["email"],
                "fullName": row["full_name"],
                "role": UserRole(row["role"]),
                "title": row["title"],
                "specialty": row["specialty"],
                "organization": row["organization"],
                "assignedCaseIds": _parse_json_list(row["assigned_case_ids_json"]),
                "createdAt": row["created_at"],
                "expiresAt": row["expires_at"],
                "isUsed": bool(row["is_used"]),
                "isExpired": is_expired,
            }

    def list_invitations(self) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM invitations ORDER BY created_at DESC")
            rows = cursor.fetchall()
            now = datetime.now(timezone.utc)
            results = []
            for r in rows:
                expires_at = datetime.fromisoformat(r["expires_at"])
                results.append({
                    "id": r["id"],
                    "token": r["token"],
                    "email": r["email"],
                    "fullName": r["full_name"],
                    "role": UserRole(r["role"]),
                    "title": r["title"],
                    "specialty": r["specialty"],
                    "organization": r["organization"],
                    "assignedCaseIds": _parse_json_list(r["assigned_case_ids_json"]),
                    "createdAt": r["created_at"],
                    "expiresAt": r["expires_at"],
                    "isUsed": bool(r["is_used"]),
                    "isExpired": now > expires_at,
                })
            return results

    def revoke_invitation(self, token: str) -> bool:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM invitations WHERE token = ?", (token,))
            conn.commit()
            return cursor.rowcount > 0

    def accept_invitation(self, token: str, password: str) -> Tuple[UserProfile, str, str]:
        """
        Accept single-use invitation, create user account, assign cases,
        and issue initial active session.
        """
        invitation = self.get_invitation_by_token(token)
        if not invitation:
            raise ValueError("Invitation token not found.")
        if invitation["isUsed"]:
            raise ValueError("This invitation has already been accepted and cannot be reused.")
        if invitation["isExpired"]:
            raise ValueError("This invitation has expired. Please contact an administrator for a new invite.")

        # Check if user already exists
        existing = self.get_user_by_email(invitation["email"])
        if existing:
            raise ValueError(f"An account for '{invitation['email']}' already exists.")

        user = self.create_user(
            email=invitation["email"],
            password=password,
            full_name=invitation["fullName"],
            role=invitation["role"],
            title=invitation.get("title"),
            specialty=invitation.get("specialty"),
            organization=invitation.get("organization"),
        )

        # Mark invitation used
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE invitations SET is_used = 1 WHERE token = ?", (token,))
            conn.commit()

        # Assign cases if any were designated
        assigned_case_ids = invitation.get("assignedCaseIds", [])
        if assigned_case_ids:
            self.assign_cases_to_doctor(user.id, assigned_case_ids)

        # Create session
        session_token, expires_at = self.create_session(user.id)
        return user, session_token, expires_at

    # ================= Case Assignments =================

    def assign_cases_to_doctor(self, doctor_id: str, case_ids: List[str]) -> bool:
        doctor = self.get_user_by_id(doctor_id)
        if not doctor:
            return False

        with self._get_connection() as conn:
            cursor = conn.cursor()
            for cid in case_ids:
                cursor.execute("SELECT assigned_doctor_ids_json FROM cases WHERE id = ?", (cid,))
                row = cursor.fetchone()
                if row:
                    current_ids = _parse_json_list(row["assigned_doctor_ids_json"])
                    if doctor_id not in current_ids:
                        current_ids.append(doctor_id)
                        cursor.execute(
                            "UPDATE cases SET assigned_doctor_ids_json = ? WHERE id = ?",
                            (json.dumps(current_ids), cid),
                        )
            conn.commit()
            return True

    def unassign_case_from_doctor(self, doctor_id: str, case_id: str) -> bool:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT assigned_doctor_ids_json FROM cases WHERE id = ?", (case_id,))
            row = cursor.fetchone()
            if not row:
                return False
            current_ids = _parse_json_list(row["assigned_doctor_ids_json"])
            if doctor_id in current_ids:
                current_ids.remove(doctor_id)
                cursor.execute(
                    "UPDATE cases SET assigned_doctor_ids_json = ? WHERE id = ?",
                    (json.dumps(current_ids), case_id),
                )
                conn.commit()
                return True
            return False

    def get_assigned_cases_for_doctor(self, doctor_id: str) -> List[ResearchCase]:
        all_cases = self.list_cases(include_archived=True)
        return [c for c in all_cases if doctor_id in (c.assignedDoctorIds or [])]

    # ================= Audit Logging =================

    def log_audit(
        self,
        action: str,
        resource_type: str,
        resource_id: Optional[str] = None,
        user_id: Optional[str] = None,
        user_email: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        ip_address: Optional[str] = None,
    ) -> AuditLogRecord:
        log_id = f"aud-{uuid.uuid4().hex[:10]}"
        now_iso = datetime.now(timezone.utc).isoformat()
        details_json = json.dumps(details or {})

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO audit_logs (
                    id, user_id, user_email, action, resource_type,
                    resource_id, details_json, ip_address, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (log_id, user_id, user_email, action, resource_type, resource_id, details_json, ip_address, now_iso),
            )
            conn.commit()

        return AuditLogRecord(
            id=log_id,
            userId=user_id,
            userEmail=user_email,
            action=action,
            resourceType=resource_type,
            resourceId=resource_id,
            details=details or {},
            ipAddress=ip_address,
            createdAt=now_iso,
        )

    def list_audit_logs(self, limit: int = 50) -> List[AuditLogRecord]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?", (limit,))
            rows = cursor.fetchall()
            return [
                AuditLogRecord(
                    id=row["id"],
                    userId=row["user_id"],
                    userEmail=row["user_email"],
                    action=row["action"],
                    resourceType=row["resource_type"],
                    resourceId=row["resource_id"],
                    details=_parse_json_optional(row["details_json"], {}),
                    ipAddress=row["ip_address"],
                    createdAt=row["created_at"],
                )
                for row in rows
            ]

    # ================= Case Storage (Existing Core Preserved) =================

    def _row_to_case(self, row: sqlite3.Row) -> ResearchCase:
        """Safely deserialize SQLite row into typed ResearchCase model."""
        demographics_data = json.loads(row["demographics_json"])
        subject_fallback = _row_val(row, "subject_id") or ""
        side_fallback = _row_val(row, "affected_side") or "right"
        demographics = PatientDemographics(
            researchSubjectId=demographics_data.get("researchSubjectId", subject_fallback),
            ageBand=demographics_data.get("ageBand", "61-75"),
            biologicalSex=demographics_data.get("biologicalSex", "undisclosed"),
            indication=demographics_data.get("indication", "Primary Osteoarthritis"),
            affectedSide=AnatomicalSide(demographics_data.get("affectedSide", side_fallback)),
        )

        imaging_raw = _row_val(row, "imaging_json")
        imaging = _parse_json_optional(imaging_raw, None)
        seg_raw = _row_val(row, "segmentation_job_json") or _row_val(row, "segmentation_json")
        segmentation_job = _parse_json_optional(seg_raw, None)
        meshes = _parse_json_list(_row_val(row, "meshes_json"))
        landmarks = _parse_json_list(_row_val(row, "landmarks_json"))
        measurements = _parse_json_optional(_row_val(row, "measurements_json"), None)
        implant_plan = _parse_json_optional(_row_val(row, "implant_plan_json"), None)
        planning_versions = _parse_json_list(_row_val(row, "planning_versions_json"))
        implant_assets = _parse_json_list(_row_val(row, "implant_assets_json"))
        implant_reference_points = _parse_json_list(_row_val(row, "implant_reference_points_json"))
        planning_measurements = _parse_json_list(_row_val(row, "planning_measurements_json"))
        registration = _parse_json_optional(_row_val(row, "registration_json"), None)
        bone_quality_metrics = _parse_json_optional(_row_val(row, "bone_quality_metrics_json"), None)
        evidence_intelligence = _parse_json_optional(_row_val(row, "evidence_intelligence_json"), None)
        reports = _parse_json_list(_row_val(row, "reports_json"))
        viewer_preferences = _parse_json_optional(_row_val(row, "viewer_preferences_json"), None)

        created_by_user_id = _row_val(row, "created_by_user_id")
        assigned_doctor_ids = _parse_json_list(_row_val(row, "assigned_doctor_ids_json"))
        is_archived = bool(_row_val(row, "is_archived", 0))
        is_demo = bool(_row_val(row, "is_demo", 0))
        status_val = _row_val(row, "status") or CaseStatus.created.value

        return ResearchCase(
            id=row["id"],
            name=row["name"],
            createdAt=row["created_at"],
            updatedAt=row["updated_at"],
            isDemo=is_demo,
            status=CaseStatus(status_val),
            demographics=demographics,
            imaging=imaging,
            segmentationJob=segmentation_job,
            meshes=meshes,
            landmarks=landmarks,
            measurements=measurements,
            implantPlan=implant_plan,
            planningVersions=planning_versions,
            implantAssets=implant_assets,
            implantReferencePoints=implant_reference_points,
            planningMeasurements=planning_measurements,
            registration=registration,
            boneQualityMetrics=bone_quality_metrics,
            evidenceIntelligence=evidence_intelligence,
            reports=reports,
            viewerPreferences=viewer_preferences,
            createdByUserId=created_by_user_id,
            assignedDoctorIds=assigned_doctor_ids,
            isArchived=is_archived,
        )

    def user_can_access_case(self, user: UserProfile, case: ResearchCase) -> bool:
        """
        Evaluate read permissions for a research case:
        - Admin: full access to all cases.
        - Doctor: access to demo cases, cases created by this doctor, OR cases assigned to this doctor.
        - Researcher: access to cases they created, cases assigned to them, and demo cases.
        """
        if user.role == UserRole.ADMIN:
            return True
        if case.isDemo:
            return True
        if user.role == UserRole.DOCTOR:
            if case.createdByUserId and case.createdByUserId == user.id:
                return True
            if user.id in (case.assignedDoctorIds or []):
                return True
            return False
        if user.role == UserRole.RESEARCHER:
            if case.createdByUserId and case.createdByUserId == user.id:
                return True
            if user.id in (case.assignedDoctorIds or []):
                return True
            return False
        return False

    def user_can_modify_case(self, user: UserProfile, case: ResearchCase) -> bool:
        """
        Evaluate mutate permissions (update, delete, upload imaging):
        - Admin: full modification access.
        - Doctor: can modify cases they created, cases assigned to them, or demo cases. Cannot touch other doctors' private cases.
        - Researcher: can modify cases they created or cases assigned to them. Cannot touch unassigned cases.
        """
        if user.role == UserRole.ADMIN:
            return True
        if user.role == UserRole.DOCTOR:
            if case.createdByUserId and case.createdByUserId == user.id:
                return True
            if user.id in (case.assignedDoctorIds or []):
                return True
            if case.isDemo:
                return True
            return False
        if user.role == UserRole.RESEARCHER:
            if case.createdByUserId and case.createdByUserId == user.id:
                return True
            if user.id in (case.assignedDoctorIds or []):
                return True
            return False
        return False

    def list_cases_for_user(self, user: UserProfile, include_archived: bool = False) -> List[ResearchCase]:
        """Retrieve cases filtered according to the user's role and data isolation boundary."""
        all_cases = self.list_cases(include_archived=include_archived)
        return [c for c in all_cases if self.user_can_access_case(user, c)]

    def list_cases(self, include_archived: bool = False) -> List[ResearchCase]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            if include_archived:
                cursor.execute("SELECT * FROM cases ORDER BY created_at DESC")
            else:
                cursor.execute("SELECT * FROM cases WHERE COALESCE(is_archived, 0) = 0 ORDER BY created_at DESC")
            rows = cursor.fetchall()
            return [self._row_to_case(r) for r in rows]

    def get_case(self, case_id: str) -> Optional[ResearchCase]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM cases WHERE id = ?", (case_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_case(row)

    def create_case(self, req: CaseCreateRequest, created_by_user_id: Optional[str] = None) -> ResearchCase:
        timestamp_slug = uuid.uuid4().hex[:6].upper()
        case_id = f"SHL-2026-{timestamp_slug}"
        now_iso = datetime.now(timezone.utc).isoformat()

        demographics_json = json.dumps(_dump_model(req.demographics))
        is_demo_int = 1 if req.isDemo else 0

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO cases (
                    id, name, created_at, updated_at, is_demo, status,
                    subject_id, affected_side, demographics_json,
                    imaging_json, segmentation_job_json, meshes_json,
                    landmarks_json, measurements_json, planning_measurements_json,
                    implant_plan_json, planning_versions_json, implant_assets_json,
                    implant_reference_points_json, registration_json, bone_quality_metrics_json,
                    evidence_intelligence_json, reports_json, viewer_preferences_json,
                    created_by_user_id, assigned_doctor_ids_json, is_archived
                ) VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    NULL, NULL, '[]',
                    '[]', NULL, '[]',
                    NULL, '[]', '[]',
                    '[]', NULL, NULL,
                    NULL, '[]', NULL,
                    ?, '[]', 0
                )
                """,
                (
                    case_id,
                    req.name,
                    now_iso,
                    now_iso,
                    is_demo_int,
                    CaseStatus.created.value,
                    req.demographics.researchSubjectId,
                    req.demographics.affectedSide.value if hasattr(req.demographics.affectedSide, "value") else str(req.demographics.affectedSide),
                    demographics_json,
                    created_by_user_id,
                ),
            )
            conn.commit()

        return self.get_case(case_id)  # type: ignore[return-value]

    def update_case(self, case_id: str, updates: Dict[str, Any]) -> Optional[ResearchCase]:
        existing = self.get_case(case_id)
        if not existing:
            return None

        now_iso = datetime.now(timezone.utc).isoformat()
        name = updates.get("name", existing.name)
        status = updates.get("status", existing.status.value if hasattr(existing.status, "value") else existing.status)
        if isinstance(status, CaseStatus):
            status = status.value

        demographics = updates.get("demographics", existing.demographics)
        if isinstance(demographics, dict):
            demographics = PatientDemographics(**demographics)

        demographics_json = json.dumps(_dump_model(demographics))

        imaging = updates.get("imaging", getattr(existing, "imaging", None))
        imaging_json = _dump_json_value(imaging, None)

        segmentation_job = updates.get("segmentationJob", getattr(existing, "segmentationJob", None))
        segmentation_job_json = _dump_json_value(segmentation_job, None)

        meshes = updates.get("meshes", getattr(existing, "meshes", []))
        meshes_json = _dump_json_value(meshes, "[]")

        landmarks = updates.get("landmarks", getattr(existing, "landmarks", []))
        landmarks_json = _dump_json_value(landmarks, "[]")

        measurements = updates.get("measurements", getattr(existing, "measurements", None))
        measurements_json = _dump_json_value(measurements, None)

        implant_plan = updates.get("implantPlan", getattr(existing, "implantPlan", None))
        implant_plan_json = _dump_json_value(implant_plan, None)

        planning_versions = updates.get("planningVersions", getattr(existing, "planningVersions", []))
        planning_versions_json = _dump_json_value(planning_versions, "[]")

        implant_assets = updates.get("implantAssets", getattr(existing, "implantAssets", []))
        implant_assets_json = _dump_json_value(implant_assets, "[]")

        implant_reference_points = updates.get("implantReferencePoints", getattr(existing, "implantReferencePoints", []))
        implant_reference_points_json = _dump_json_value(implant_reference_points, "[]")

        planning_measurements = updates.get("planningMeasurements", getattr(existing, "planningMeasurements", []))
        planning_measurements_json = _dump_json_value(planning_measurements, "[]")

        registration = updates.get("registration", getattr(existing, "registration", None))
        registration_json = _dump_json_value(registration, None)

        bone_quality_metrics = updates.get("boneQualityMetrics", getattr(existing, "boneQualityMetrics", None))
        bone_quality_metrics_json = _dump_json_value(bone_quality_metrics, None)

        evidence_intelligence = updates.get("evidenceIntelligence", getattr(existing, "evidenceIntelligence", None))
        evidence_intelligence_json = _dump_json_value(evidence_intelligence, None)

        reports = updates.get("reports", getattr(existing, "reports", []))
        reports_json = _dump_json_value(reports, "[]")

        viewer_preferences = updates.get("viewerPreferences", getattr(existing, "viewerPreferences", None))
        viewer_preferences_json = _dump_json_value(viewer_preferences, None)

        assigned_doctor_ids = updates.get("assignedDoctorIds", getattr(existing, "assignedDoctorIds", []))
        assigned_doctor_ids_json = _dump_json_value(assigned_doctor_ids, "[]")

        is_archived = bool(updates.get("isArchived", getattr(existing, "isArchived", False)))
        is_archived_int = 1 if is_archived else 0

        affected_side_val = (
            demographics.affectedSide.value
            if hasattr(demographics.affectedSide, "value")
            else str(demographics.affectedSide)
        )

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE cases SET
                    name = ?,
                    updated_at = ?,
                    status = ?,
                    subject_id = ?,
                    affected_side = ?,
                    demographics_json = ?,
                    imaging_json = ?,
                    segmentation_job_json = ?,
                    meshes_json = ?,
                    landmarks_json = ?,
                    measurements_json = ?,
                    implant_plan_json = ?,
                    planning_versions_json = ?,
                    implant_assets_json = ?,
                    implant_reference_points_json = ?,
                    planning_measurements_json = ?,
                    registration_json = ?,
                    bone_quality_metrics_json = ?,
                    evidence_intelligence_json = ?,
                    reports_json = ?,
                    viewer_preferences_json = ?,
                    assigned_doctor_ids_json = ?,
                    is_archived = ?
                WHERE id = ?
                """,
                (
                    name,
                    now_iso,
                    status,
                    demographics.researchSubjectId,
                    affected_side_val,
                    demographics_json,
                    imaging_json,
                    segmentation_job_json,
                    meshes_json,
                    landmarks_json,
                    measurements_json,
                    implant_plan_json,
                    planning_versions_json,
                    implant_assets_json,
                    implant_reference_points_json,
                    planning_measurements_json,
                    registration_json,
                    bone_quality_metrics_json,
                    evidence_intelligence_json,
                    reports_json,
                    viewer_preferences_json,
                    assigned_doctor_ids_json,
                    is_archived_int,
                    case_id,
                ),
            )
            conn.commit()

        return self.get_case(case_id)

    def archive_case(self, case_id: str) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE cases SET is_archived = 1, updated_at = ? WHERE id = ?", (now_iso, case_id))
            conn.commit()
            return cursor.rowcount > 0

    def unarchive_case(self, case_id: str) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE cases SET is_archived = 0, updated_at = ? WHERE id = ?", (now_iso, case_id))
            conn.commit()
            return cursor.rowcount > 0

    def delete_case(self, case_id: str) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            exists_row = cursor.execute("SELECT 1 FROM cases WHERE id = ?", (case_id,)).fetchone()
            if not exists_row:
                return False
            cursor.execute(
                "UPDATE evidence_audit_events SET case_deleted = 1 WHERE case_id = ?",
                (case_id,),
            )
            cursor.execute(
                """
                INSERT INTO evidence_audit_events (
                    id, case_id, structure_key, previous_status, new_status,
                    action, reviewer_id, reviewer_email, notes, details_json,
                    case_deleted, retention_policy, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"evi-{uuid.uuid4().hex[:10]}",
                    case_id,
                    "all",
                    None,
                    "CASE_DELETED",
                    "CASE_DELETED",
                    None,
                    None,
                    "Case record deleted; non-PHI evidence verification audit trail retained.",
                    json.dumps({"retentionPolicy": "retained_no_phi"}),
                    1,
                    "retained_no_phi",
                    now_iso,
                ),
            )
            cursor.execute("DELETE FROM cases WHERE id = ?", (case_id,))
            conn.commit()
            return cursor.rowcount > 0

    def clear(self) -> None:
        """Remove all cases from the table (primarily for test fixtures)."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM evidence_audit_events")
            cursor.execute("DELETE FROM digital_twin_versions")
            cursor.execute("DELETE FROM cases")
            conn.commit()

    def create_digital_twin_version(
        self,
        case_id: str,
        user_id: Optional[str],
        user_email: Optional[str],
        segmentation_version: Optional[int],
        landmarks: List[Dict[str, Any]],
        implant_plan: Dict[str, Any],
        measurements: List[Dict[str, Any]],
        model_refs: List[Dict[str, Any]],
        change_description: str = "",
    ) -> Dict[str, Any]:
        version_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT COALESCE(MAX(version_number), 0) FROM digital_twin_versions WHERE case_id = ?",
                (case_id,),
            )
            next_ver = int(cursor.fetchone()[0]) + 1
            cursor.execute(
                """
                INSERT INTO digital_twin_versions (
                    id, case_id, version_number, created_at, user_id, user_email,
                    segmentation_version, landmark_state_json, implant_state_json,
                    measurement_state_json, model_refs_json, change_description
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version_id,
                    case_id,
                    next_ver,
                    now,
                    user_id,
                    user_email,
                    segmentation_version,
                    json.dumps(landmarks),
                    json.dumps(implant_plan),
                    json.dumps(measurements),
                    json.dumps(model_refs),
                    change_description or f"Digital twin snapshot v{next_ver}",
                ),
            )
            conn.commit()
        return self.get_digital_twin_version(case_id, next_ver)  # type: ignore[return-value]

    def list_digital_twin_versions(self, case_id: str) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM digital_twin_versions WHERE case_id = ? ORDER BY version_number DESC",
                (case_id,),
            )
            rows = cursor.fetchall()
            return [self._row_to_version(r) for r in rows]

    def get_digital_twin_version(self, case_id: str, version_number: int) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM digital_twin_versions WHERE case_id = ? AND version_number = ?",
                (case_id, version_number),
            )
            row = cursor.fetchone()
            return self._row_to_version(row) if row else None

    @staticmethod
    def _row_to_version(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "caseId": row["case_id"],
            "versionNumber": int(row["version_number"]),
            "createdAt": row["created_at"],
            "userId": row["user_id"],
            "userEmail": row["user_email"],
            "segmentationVersion": row["segmentation_version"],
            "landmarks": _parse_json_list(row["landmark_state_json"]),
            "implantPlan": _parse_json_optional(row["implant_state_json"], {}),
            "measurements": _parse_json_list(row["measurement_state_json"]),
            "modelRefs": _parse_json_list(row["model_refs_json"]),
            "changeDescription": row["change_description"],
        }

    # ================= Evidence Intelligence Audit =================

    def record_evidence_audit(
        self,
        case_id: str,
        structure_key: str,
        new_status: str,
        action: str,
        previous_status: Optional[str] = None,
        reviewer_id: Optional[str] = None,
        reviewer_email: Optional[str] = None,
        notes: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        event_id = f"evi-{uuid.uuid4().hex[:10]}"
        now_iso = datetime.now(timezone.utc).isoformat()
        details_dict = details or {}
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO evidence_audit_events (
                    id, case_id, structure_key, previous_status, new_status,
                    action, reviewer_id, reviewer_email, notes, details_json,
                    case_deleted, retention_policy, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    case_id,
                    structure_key,
                    previous_status,
                    new_status,
                    action,
                    reviewer_id,
                    reviewer_email,
                    notes,
                    json.dumps(details_dict),
                    0,
                    "retained_no_phi",
                    now_iso,
                ),
            )
            conn.commit()
        return {
            "id": event_id,
            "caseId": case_id,
            "structureKey": structure_key,
            "previousStatus": previous_status,
            "newStatus": new_status,
            "action": action,
            "reviewerId": reviewer_id,
            "reviewerEmail": reviewer_email,
            "notes": notes,
            "details": details_dict,
            "caseDeleted": False,
            "retentionPolicy": "retained_no_phi",
            "createdAt": now_iso,
        }

    @staticmethod
    def _row_to_evidence_audit(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "caseId": row["case_id"],
            "structureKey": row["structure_key"],
            "previousStatus": row["previous_status"],
            "newStatus": row["new_status"],
            "action": row["action"],
            "reviewerId": row["reviewer_id"],
            "reviewerEmail": row["reviewer_email"],
            "notes": row["notes"],
            "details": _parse_json_optional(row["details_json"], {}),
            "caseDeleted": bool(_row_val(row, "case_deleted", 0)),
            "retentionPolicy": _row_val(row, "retention_policy", "retained_no_phi") or "retained_no_phi",
            "createdAt": row["created_at"],
        }

    def list_evidence_audit(self, case_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM evidence_audit_events WHERE case_id = ? ORDER BY created_at DESC LIMIT ?",
                (case_id, limit),
            )
            return [self._row_to_evidence_audit(row) for row in cursor.fetchall()]

    def list_retained_evidence_audit(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM evidence_audit_events ORDER BY created_at DESC LIMIT ?",
                (limit,),
            )
            return [self._row_to_evidence_audit(row) for row in cursor.fetchall()]


# Lifecycle management is handled via backend.app.storage.init_storage() / get_case_store()
case_store = None
