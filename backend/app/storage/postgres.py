"""
PostgreSQL storage adapter for ShoulderTwin using psycopg 3 + ConnectionPool.
Implements the same interface as SqliteCaseStore with explicit versioned migrations.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

from ..config import settings
from ..models.case import (
    AnatomicalSide,
    CaseCreateRequest,
    CaseStatus,
    PatientDemographics,
    ResearchCase,
)
from ..models.user import (
    AuditLogRecord,
    UserCreateRequest,
    UserProfile,
    UserRole,
)
from ..services.auth_service import (
    generate_reset_token,
    generate_session_token,
    hash_password,
    hash_token,
    verify_password,
)


def _dump_model(model: Any) -> Dict[str, Any]:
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


class PostgresCaseStore:
    """PostgreSQL-backed store with deferred connection pooling and versioned schema migrations."""

    def __init__(self, dsn: str):
        """Construct the store configuration without opening connections or running migrations."""
        self._dsn = dsn
        self._pool = None
        self._pool_lock = threading.Lock()
        self._initialized = False

    def _ensure_pool(self):
        with self._pool_lock:
            if self._pool is not None:
                return self._pool
            try:
                from psycopg.rows import dict_row
                from psycopg_pool import ConnectionPool
            except ImportError as exc:
                raise RuntimeError(
                    "psycopg[binary] and psycopg-pool are required when DATABASE_URL is set."
                ) from exc

            self._pool = ConnectionPool(
                conninfo=self._dsn,
                min_size=1,
                max_size=10,
                kwargs={"row_factory": dict_row},
                open=True,
            )
            return self._pool

    @contextmanager
    def _get_connection(self):
        pool = self._ensure_pool()
        with pool.connection() as conn:
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def close(self) -> None:
        with self._pool_lock:
            if getattr(self, "_pool", None) is not None:
                try:
                    self._pool.close()
                finally:
                    self._pool = None
            self._initialized = False

    def initialize(self) -> None:
        """Open connection pool if needed, apply explicit versioned PostgreSQL migrations, and bootstrap users."""
        self._ensure_pool()
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(84729104)")
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY,
                        description TEXT NOT NULL,
                        applied_at TEXT NOT NULL
                    )
                    """
                )
                cur.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations")
                current_version = int(cur.fetchone()["v"])

                if current_version < 1:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS cases (
                            id TEXT PRIMARY KEY,
                            name TEXT NOT NULL,
                            created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL,
                            is_demo BOOLEAN NOT NULL DEFAULT FALSE,
                            status TEXT NOT NULL DEFAULT 'created',
                            subject_id TEXT,
                            affected_side TEXT,
                            demographics_json TEXT NOT NULL,
                            imaging_json TEXT,
                            segmentation_job_json TEXT,
                            meshes_json TEXT NOT NULL DEFAULT '[]',
                            landmarks_json TEXT NOT NULL DEFAULT '[]',
                            measurements_json TEXT,
                            planning_measurements_json TEXT NOT NULL DEFAULT '[]',
                            implant_plan_json TEXT,
                            planning_versions_json TEXT NOT NULL DEFAULT '[]',
                            implant_assets_json TEXT NOT NULL DEFAULT '[]',
                            implant_reference_points_json TEXT NOT NULL DEFAULT '[]',
                            registration_json TEXT,
                            bone_quality_metrics_json TEXT,
                            evidence_intelligence_json TEXT,
                            reports_json TEXT NOT NULL DEFAULT '[]',
                            viewer_preferences_json TEXT,
                            created_by_user_id TEXT,
                            assigned_doctor_ids_json TEXT NOT NULL DEFAULT '[]',
                            is_archived BOOLEAN NOT NULL DEFAULT FALSE
                        )
                        """
                    )
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_cases_created_at ON cases(created_at DESC)")
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_cases_subject_id ON cases(subject_id)")

                    cur.execute(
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
                            is_active BOOLEAN NOT NULL DEFAULT TRUE,
                            created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL,
                            last_login_at TEXT
                        )
                        """
                    )
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_users_email ON users(email)")

                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS sessions (
                            token TEXT PRIMARY KEY,
                            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                            created_at TEXT NOT NULL,
                            expires_at TEXT NOT NULL,
                            ip_address TEXT
                        )
                        """
                    )
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id)")
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at)")

                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS password_resets (
                            token TEXT PRIMARY KEY,
                            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                            created_at TEXT NOT NULL,
                            expires_at TEXT NOT NULL,
                            is_used BOOLEAN NOT NULL DEFAULT FALSE
                        )
                        """
                    )

                    cur.execute(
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
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_audit_created_at ON audit_logs(created_at DESC)")

                    cur.execute(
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
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_dt_versions_case ON digital_twin_versions(case_id, version_number DESC)")

                    cur.execute(
                        "INSERT INTO schema_migrations (version, description, applied_at) VALUES (%s, %s, %s) ON CONFLICT (version) DO NOTHING",
                        (1, "Initial ShoulderTwin schema", datetime.now(timezone.utc).isoformat()),
                    )

                if current_version < 2:
                    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS updated_at TEXT")
                    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login_at TEXT")
                    cur.execute("UPDATE users SET updated_at = created_at WHERE updated_at IS NULL")
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS subject_id TEXT")
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS affected_side TEXT")
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS segmentation_job_json TEXT")
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS planning_measurements_json TEXT NOT NULL DEFAULT '[]'")
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS planning_versions_json TEXT NOT NULL DEFAULT '[]'")
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS implant_assets_json TEXT NOT NULL DEFAULT '[]'")
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS implant_reference_points_json TEXT NOT NULL DEFAULT '[]'")
                    cur.execute("ALTER TABLE password_resets ADD COLUMN IF NOT EXISTS is_used BOOLEAN NOT NULL DEFAULT FALSE")
                    cur.execute(
                        "INSERT INTO schema_migrations (version, description, applied_at) VALUES (%s, %s, %s) ON CONFLICT (version) DO UPDATE SET description = EXCLUDED.description",
                        (2, "Add SQLite parity columns to users and cases", datetime.now(timezone.utc).isoformat()),
                    )

                if current_version < 3:
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS assigned_doctor_ids_json TEXT NOT NULL DEFAULT '[]'")
                    cur.execute(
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
                            is_used BOOLEAN NOT NULL DEFAULT FALSE
                        )
                        """
                    )
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_invitations_token ON invitations(token)")
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_invitations_email ON invitations(email)")
                    cur.execute(
                        "INSERT INTO schema_migrations (version, description, applied_at) VALUES (%s, %s, %s) ON CONFLICT (version) DO UPDATE SET description = EXCLUDED.description",
                        (3, "Add invitations and doctor case assignments", datetime.now(timezone.utc).isoformat()),
                    )

                if current_version < 4:
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS viewer_preferences_json TEXT")
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS created_by_user_id TEXT")
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS is_archived BOOLEAN NOT NULL DEFAULT FALSE")
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS registration_json TEXT")
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS bone_quality_metrics_json TEXT")
                    cur.execute(
                        "INSERT INTO schema_migrations (version, description, applied_at) VALUES (%s, %s, %s) ON CONFLICT (version) DO UPDATE SET description = EXCLUDED.description",
                        (4, "Add registration_json, bone_quality_metrics_json, and backfill ownership/archive columns", datetime.now(timezone.utc).isoformat()),
                    )

                if current_version < 5:
                    cur.execute("ALTER TABLE cases ADD COLUMN IF NOT EXISTS evidence_intelligence_json TEXT")
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS evidence_audit_events (
                            id TEXT PRIMARY KEY,
                            case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                            structure_key TEXT NOT NULL,
                            previous_status TEXT,
                            new_status TEXT NOT NULL,
                            action TEXT NOT NULL,
                            reviewer_id TEXT,
                            reviewer_email TEXT,
                            notes TEXT,
                            details_json TEXT NOT NULL DEFAULT '{}',
                            created_at TEXT NOT NULL
                        )
                        """
                    )
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_evidence_audit_case ON evidence_audit_events(case_id, created_at DESC)")
                    cur.execute(
                        "INSERT INTO schema_migrations (version, description, applied_at) VALUES (%s, %s, %s) ON CONFLICT (version) DO UPDATE SET description = EXCLUDED.description",
                        (5, "Add evidence_intelligence_json and evidence_audit_events for Module 1", datetime.now(timezone.utc).isoformat()),
                    )

                if current_version < 6:
                    cur.execute("ALTER TABLE evidence_audit_events DROP CONSTRAINT IF EXISTS evidence_audit_events_case_id_fkey")
                    cur.execute("ALTER TABLE evidence_audit_events ADD COLUMN IF NOT EXISTS case_deleted BOOLEAN NOT NULL DEFAULT FALSE")
                    cur.execute("ALTER TABLE evidence_audit_events ADD COLUMN IF NOT EXISTS retention_policy TEXT NOT NULL DEFAULT 'retained_no_phi'")
                    cur.execute(
                        "INSERT INTO schema_migrations (version, description, applied_at) VALUES (%s, %s, %s) ON CONFLICT (version) DO UPDATE SET description = EXCLUDED.description",
                        (6, "Retain non-PHI evidence_audit_events across case deletion with case_deleted tombstone", datetime.now(timezone.utc).isoformat()),
                    )

        self._seed_default_users()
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
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM users WHERE role = 'admin' LIMIT 1")
                if cur.fetchone():
                    return  # Admin already exists; do not overwrite

                if not admin_email or not admin_password:
                    logger.warning(
                        "Admin bootstrap skipped: No admin account exists in PostgreSQL database and INITIAL_ADMIN_EMAIL / INITIAL_ADMIN_PASSWORD are not configured."
                    )
                    return

                if len(admin_password) < 8:
                    logger.warning(
                        "Admin bootstrap skipped: INITIAL_ADMIN_PASSWORD must be at least 8 characters."
                    )
                    return

                cur.execute("SELECT id, role, email FROM users WHERE LOWER(email) = LOWER(%s)", (admin_email,))
                existing_user = cur.fetchone()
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
                cur.execute(
                    """
                    INSERT INTO users (
                        id, email, hashed_password, salt, full_name, role,
                        title, specialty, organization, is_active, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s, %s)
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

                cur.execute(
                    """
                    INSERT INTO audit_logs (
                        id, user_id, user_email, action, resource_type, resource_id, details_json, ip_address, created_at
                    ) VALUES (%s, %s, %s, 'INITIAL_ADMIN_BOOTSTRAPPED', 'user', %s, '{}', NULL, %s)
                    """,
                    (f"aud-{uuid.uuid4().hex[:10]}", user_id, admin_email, user_id, now_iso),
                )

    def _seed_default_users(self) -> None:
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
            with conn.cursor() as cur:
                for acc in default_accounts:
                    cur.execute("SELECT id FROM users WHERE LOWER(email) = LOWER(%s)", (acc["email"],))
                    if not cur.fetchone():
                        hashed, salt = hash_password(acc["password"])
                        cur.execute(
                            """
                            INSERT INTO users (
                                id, email, hashed_password, salt, full_name, role,
                                title, specialty, organization, is_active, created_at, updated_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s, %s)
                            """,
                            (
                                f"usr-{uuid.uuid4().hex[:8]}",
                                acc["email"].lower(),
                                hashed,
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

    # ================= User & Session Management =================

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE LOWER(email) = LOWER(%s)", (email.strip(),))
                row = cur.fetchone()
                return dict(row) if row else None

    def get_user_by_id(self, user_id: str) -> Optional[UserProfile]:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
                if not row:
                    return None
                return UserProfile(
                    id=row["id"],
                    email=row["email"],
                    fullName=row["full_name"],
                    role=UserRole(row["role"]),
                    title=row.get("title"),
                    specialty=row.get("specialty"),
                    organization=row.get("organization"),
                    isActive=bool(row["is_active"]),
                    createdAt=row["created_at"],
                    lastLoginAt=row.get("last_login_at"),
                )

    def list_users(self) -> List[UserProfile]:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users ORDER BY created_at ASC")
                rows = cur.fetchall()
                return [
                    UserProfile(
                        id=r["id"],
                        email=r["email"],
                        fullName=r["full_name"],
                        role=UserRole(r["role"]),
                        title=r.get("title"),
                        specialty=r.get("specialty"),
                        organization=r.get("organization"),
                        isActive=bool(r["is_active"]),
                        createdAt=r["created_at"],
                        lastLoginAt=r.get("last_login_at"),
                    )
                    for r in rows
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
        hashed, salt = hash_password(password_val)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO users (
                        id, email, hashed_password, salt, full_name, role,
                        title, specialty, organization, is_active, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s, %s)
                    """,
                    (
                        user_id,
                        email_val,
                        hashed,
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
        return self.get_user_by_id(user_id)  # type: ignore[return-value]

    def update_password(self, user_id: str, new_password: str) -> bool:
        hashed, salt = hash_password(new_password)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET hashed_password = %s, salt = %s, updated_at = %s WHERE id = %s",
                    (hashed, salt, now_iso, user_id),
                )
                cur.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
                return cur.rowcount > 0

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
        updates: List[str] = ["updated_at = %s"]
        params: List[Any] = [now_iso]

        if full_name is not None:
            updates.append("full_name = %s")
            params.append(full_name.strip())
        if title is not None:
            updates.append("title = %s")
            params.append(title)
        if specialty is not None:
            updates.append("specialty = %s")
            params.append(specialty)
        if organization is not None:
            updates.append("organization = %s")
            params.append(organization)
        if role is not None:
            updates.append("role = %s")
            params.append(role.value if hasattr(role, "value") else str(role))
        if is_active is not None:
            updates.append("is_active = %s")
            params.append(bool(is_active))

        params.append(user_id)
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = %s", tuple(params))
                if is_active is False:
                    # Immediate session revocation
                    cur.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
        return self.get_user_by_id(user_id)

    def update_user_status(self, user_id: str, is_active: bool) -> Optional[UserProfile]:
        return self.update_user_profile(user_id=user_id, is_active=is_active)

    def create_session(
        self,
        user_id: str,
        ip_address: Optional[str] = None,
        hours_valid: int = 24,
    ) -> Tuple[str, str]:
        token = generate_session_token()
        now = datetime.now(timezone.utc)
        expires = now + timedelta(hours=hours_valid)
        now_iso = now.isoformat()
        expires_iso = expires.isoformat()
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO sessions (token, user_id, created_at, expires_at, ip_address) VALUES (%s, %s, %s, %s, %s)",
                    (token, user_id, now_iso, expires_iso, ip_address),
                )
                cur.execute("UPDATE users SET last_login_at = %s WHERE id = %s", (now_iso, user_id))
        return token, expires_iso

    def get_user_by_session_token(self, token: str) -> Optional[UserProfile]:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT u.* FROM users u
                    JOIN sessions s ON u.id = s.user_id
                    WHERE s.token = %s AND s.expires_at > %s AND u.is_active = TRUE
                    """,
                    (token, now_iso),
                )
                row = cur.fetchone()
                if not row:
                    return None
                return UserProfile(
                    id=row["id"],
                    email=row["email"],
                    fullName=row["full_name"],
                    role=UserRole(row["role"]),
                    title=row.get("title"),
                    specialty=row.get("specialty"),
                    organization=row.get("organization"),
                    isActive=bool(row["is_active"]),
                    createdAt=row["created_at"],
                    lastLoginAt=row.get("last_login_at"),
                )

    def delete_session(self, token: str) -> bool:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM sessions WHERE token = %s", (token,))
                return cur.rowcount > 0

    def create_password_reset(self, user_id: str, minutes_valid: int = 60) -> str:
        raw_token = generate_reset_token()
        hashed_token = hash_token(raw_token)
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(minutes=minutes_valid)

        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO password_resets (token, user_id, created_at, expires_at, is_used) VALUES (%s, %s, %s, %s, FALSE)",
                    (hashed_token, user_id, now.isoformat(), expires_at.isoformat()),
                )
        return raw_token

    def verify_and_use_reset_token(self, token: str) -> Optional[str]:
        now_iso = datetime.now(timezone.utc).isoformat()
        hashed_token = hash_token(token)
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT user_id, expires_at, is_used FROM password_resets WHERE token = %s AND expires_at > %s AND is_used = FALSE",
                    (hashed_token, now_iso),
                )
                row = cur.fetchone()
                if not row:
                    return None
                user_id = row["user_id"]
                cur.execute("UPDATE password_resets SET is_used = TRUE WHERE token = %s", (hashed_token,))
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
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO invitations (
                        id, token, email, full_name, role, title, specialty,
                        organization, assigned_case_ids_json, created_by_user_id,
                        created_at, expires_at, is_used
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE)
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
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM invitations WHERE token = %s", (token,))
                row = cur.fetchone()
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
                    "title": row.get("title"),
                    "specialty": row.get("specialty"),
                    "organization": row.get("organization"),
                    "assignedCaseIds": _parse_json_list(row["assigned_case_ids_json"]),
                    "createdAt": row["created_at"],
                    "expiresAt": row["expires_at"],
                    "isUsed": bool(row["is_used"]),
                    "isExpired": is_expired,
                }

    def list_invitations(self) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM invitations ORDER BY created_at DESC")
                rows = cur.fetchall()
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
                        "title": r.get("title"),
                        "specialty": r.get("specialty"),
                        "organization": r.get("organization"),
                        "assignedCaseIds": _parse_json_list(r["assigned_case_ids_json"]),
                        "createdAt": r["created_at"],
                        "expiresAt": r["expires_at"],
                        "isUsed": bool(r["is_used"]),
                        "isExpired": now > expires_at,
                    })
                return results

    def revoke_invitation(self, token: str) -> bool:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM invitations WHERE token = %s", (token,))
                return cur.rowcount > 0

    def accept_invitation(self, token: str, password: str) -> Tuple[UserProfile, str, str]:
        invitation = self.get_invitation_by_token(token)
        if not invitation:
            raise ValueError("Invitation token not found.")
        if invitation["isUsed"]:
            raise ValueError("This invitation has already been accepted and cannot be reused.")
        if invitation["isExpired"]:
            raise ValueError("This invitation has expired. Please contact an administrator for a new invite.")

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

        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE invitations SET is_used = TRUE WHERE token = %s", (token,))

        assigned_case_ids = invitation.get("assignedCaseIds", [])
        if assigned_case_ids:
            self.assign_cases_to_doctor(user.id, assigned_case_ids)

        session_token, expires_at = self.create_session(user.id)
        return user, session_token, expires_at

    # ================= Case Assignments =================

    def assign_cases_to_doctor(self, doctor_id: str, case_ids: List[str]) -> bool:
        doctor = self.get_user_by_id(doctor_id)
        if not doctor:
            return False

        with self._get_connection() as conn:
            with conn.cursor() as cur:
                for cid in case_ids:
                    cur.execute("SELECT assigned_doctor_ids_json FROM cases WHERE id = %s", (cid,))
                    row = cur.fetchone()
                    if row:
                        current_ids = _parse_json_list(row["assigned_doctor_ids_json"])
                        if doctor_id not in current_ids:
                            current_ids.append(doctor_id)
                            cur.execute(
                                "UPDATE cases SET assigned_doctor_ids_json = %s WHERE id = %s",
                                (json.dumps(current_ids), cid),
                            )
            return True

    def unassign_case_from_doctor(self, doctor_id: str, case_id: str) -> bool:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT assigned_doctor_ids_json FROM cases WHERE id = %s", (case_id,))
                row = cur.fetchone()
                if not row:
                    return False
                current_ids = _parse_json_list(row["assigned_doctor_ids_json"])
                if doctor_id in current_ids:
                    current_ids.remove(doctor_id)
                    cur.execute(
                        "UPDATE cases SET assigned_doctor_ids_json = %s WHERE id = %s",
                        (json.dumps(current_ids), case_id),
                    )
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
        details_dict = details or {}
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO audit_logs (
                        id, user_id, user_email, action, resource_type, resource_id,
                        details_json, ip_address, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        log_id,
                        user_id,
                        user_email,
                        action,
                        resource_type,
                        resource_id,
                        json.dumps(details_dict),
                        ip_address,
                        now_iso,
                    ),
                )
        return AuditLogRecord(
            id=log_id,
            userId=user_id,
            userEmail=user_email,
            action=action,
            resourceType=resource_type,
            resourceId=resource_id,
            details=details_dict,
            ipAddress=ip_address,
            createdAt=now_iso,
        )

    def list_audit_logs(self, limit: int = 50) -> List[AuditLogRecord]:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT %s", (limit,))
                rows = cur.fetchall()
                return [
                    AuditLogRecord(
                        id=r["id"],
                        userId=r["user_id"],
                        userEmail=r["user_email"],
                        action=r["action"],
                        resourceType=r["resource_type"],
                        resourceId=r["resource_id"],
                        details=_parse_json_optional(r["details_json"], {}),
                        ipAddress=r["ip_address"],
                        createdAt=r["created_at"],
                    )
                    for r in rows
                ]

    # ================= Case Storage =================

    def _row_to_case(self, row: Dict[str, Any]) -> ResearchCase:
        demographics_data = json.loads(row["demographics_json"])
        demographics = PatientDemographics(
            researchSubjectId=demographics_data.get("researchSubjectId", row.get("subject_id") or ""),
            ageBand=demographics_data.get("ageBand", "61-75"),
            biologicalSex=demographics_data.get("biologicalSex", "undisclosed"),
            indication=demographics_data.get("indication", "Primary Osteoarthritis"),
            affectedSide=AnatomicalSide(demographics_data.get("affectedSide", row.get("affected_side") or "right")),
        )
        return ResearchCase(
            id=row["id"],
            name=row["name"],
            createdAt=row["created_at"],
            updatedAt=row["updated_at"],
            status=CaseStatus(row["status"]),
            createdByUserId=row.get("created_by_user_id"),
            assignedDoctorIds=_parse_json_list(row.get("assigned_doctor_ids_json")),
            isArchived=bool(row.get("is_archived", False)),
            demographics=demographics,
            imaging=_parse_json_optional(row.get("imaging_json"), None),
            segmentationJob=_parse_json_optional(row.get("segmentation_job_json") or row.get("segmentation_json"), None),
            meshes=_parse_json_list(row.get("meshes_json")),
            landmarks=_parse_json_list(row.get("landmarks_json")),
            measurements=_parse_json_optional(row.get("measurements_json"), None),
            implantPlan=_parse_json_optional(row.get("implant_plan_json"), None),
            planningVersions=_parse_json_list(row.get("planning_versions_json")),
            implantAssets=_parse_json_list(row.get("implant_assets_json")),
            implantReferencePoints=_parse_json_list(row.get("implant_reference_points_json")),
            planningMeasurements=_parse_json_list(row.get("planning_measurements_json")),
            registration=_parse_json_optional(row.get("registration_json"), None),
            boneQualityMetrics=_parse_json_optional(row.get("bone_quality_metrics_json"), None),
            evidenceIntelligence=_parse_json_optional(row.get("evidence_intelligence_json"), None),
            reports=_parse_json_list(row.get("reports_json")),
            viewerPreferences=_parse_json_optional(row.get("viewer_preferences_json"), None),
            isDemo=bool(row.get("is_demo", False)),
        )

    def user_can_access_case(self, user: UserProfile, case: ResearchCase) -> bool:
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
        all_cases = self.list_cases(include_archived=include_archived)
        return [c for c in all_cases if self.user_can_access_case(user, c)]

    def list_cases(self, include_archived: bool = False) -> List[ResearchCase]:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                if include_archived:
                    cur.execute("SELECT * FROM cases ORDER BY created_at DESC")
                else:
                    cur.execute("SELECT * FROM cases WHERE COALESCE(is_archived, FALSE) = FALSE ORDER BY created_at DESC")
                return [self._row_to_case(r) for r in cur.fetchall()]

    def get_case(self, case_id: str) -> Optional[ResearchCase]:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM cases WHERE id = %s", (case_id,))
                row = cur.fetchone()
                return self._row_to_case(row) if row else None

    def create_case(self, req: CaseCreateRequest, created_by_user_id: Optional[str] = None) -> ResearchCase:
        timestamp_slug = uuid.uuid4().hex[:6].upper()
        case_id = f"SHL-2026-{timestamp_slug}"
        now_iso = datetime.now(timezone.utc).isoformat()
        demographics_dict = req.demographics.model_dump() if hasattr(req.demographics, "model_dump") else dict(req.demographics)
        demographics_json = json.dumps(demographics_dict)
        is_demo_bool = bool(req.isDemo)

        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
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
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s,
                        NULL, NULL, '[]',
                        '[]', NULL, '[]',
                        NULL, '[]', '[]',
                        '[]', NULL, NULL,
                        NULL, '[]', NULL,
                        %s, '[]', FALSE
                    )
                    """,
                    (
                        case_id,
                        req.name,
                        now_iso,
                        now_iso,
                        is_demo_bool,
                        CaseStatus.created.value if hasattr(CaseStatus.created, "value") else str(CaseStatus.created),
                        req.demographics.researchSubjectId,
                        req.demographics.affectedSide.value if hasattr(req.demographics.affectedSide, "value") else str(req.demographics.affectedSide),
                        demographics_json,
                        created_by_user_id,
                    ),
                )
        return self.get_case(case_id)  # type: ignore[return-value]

    def update_case(self, case_id: str, updates: Dict[str, Any]) -> Optional[ResearchCase]:
        existing = self.get_case(case_id)
        if not existing:
            return None

        now_iso = datetime.now(timezone.utc).isoformat()
        name = updates.get("name", existing.name)
        status = updates.get("status", existing.status)
        status_val = status.value if hasattr(status, "value") else str(status)

        demographics = updates.get("demographics", existing.demographics)
        if isinstance(demographics, dict):
            demographics = PatientDemographics(**demographics)
        demographics_json = json.dumps(_dump_model(demographics))
        affected_side_val = demographics.affectedSide.value if hasattr(demographics.affectedSide, "value") else str(demographics.affectedSide)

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

        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE cases SET
                        name = %s,
                        updated_at = %s,
                        status = %s,
                        subject_id = %s,
                        affected_side = %s,
                        demographics_json = %s,
                        imaging_json = %s,
                        segmentation_job_json = %s,
                        meshes_json = %s,
                        landmarks_json = %s,
                        measurements_json = %s,
                        implant_plan_json = %s,
                        planning_versions_json = %s,
                        implant_assets_json = %s,
                        implant_reference_points_json = %s,
                        planning_measurements_json = %s,
                        registration_json = %s,
                        bone_quality_metrics_json = %s,
                        evidence_intelligence_json = %s,
                        reports_json = %s,
                        viewer_preferences_json = %s,
                        assigned_doctor_ids_json = %s,
                        is_archived = %s
                    WHERE id = %s
                    """,
                    (
                        name,
                        now_iso,
                        status_val,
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
                        is_archived,
                        case_id,
                    ),
                )
        return self.get_case(case_id)

    def archive_case(self, case_id: str) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE cases SET is_archived = TRUE, updated_at = %s WHERE id = %s", (now_iso, case_id))
                return cur.rowcount > 0

    def unarchive_case(self, case_id: str) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE cases SET is_archived = FALSE, updated_at = %s WHERE id = %s", (now_iso, case_id))
                return cur.rowcount > 0

    def delete_case(self, case_id: str) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM cases WHERE id = %s", (case_id,))
                if not cur.fetchone():
                    return False
                cur.execute(
                    "UPDATE evidence_audit_events SET case_deleted = TRUE WHERE case_id = %s",
                    (case_id,),
                )
                cur.execute(
                    """
                    INSERT INTO evidence_audit_events (
                        id, case_id, structure_key, previous_status, new_status,
                        action, reviewer_id, reviewer_email, notes, details_json,
                        case_deleted, retention_policy, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                        True,
                        "retained_no_phi",
                        now_iso,
                    ),
                )
                cur.execute("DELETE FROM cases WHERE id = %s", (case_id,))
                return cur.rowcount > 0

    def clear(self) -> None:
        if settings.ENVIRONMENT == "production":
            raise RuntimeError("clear() is disabled in production.")
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM evidence_audit_events")
                cur.execute("DELETE FROM digital_twin_versions")
                cur.execute("DELETE FROM cases")

    # ================= Digital Twin Versions =================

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
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COALESCE(MAX(version_number), 0) AS max_v FROM digital_twin_versions WHERE case_id = %s",
                    (case_id,),
                )
                next_ver = int(cur.fetchone()["max_v"]) + 1
                cur.execute(
                    """
                    INSERT INTO digital_twin_versions (
                        id, case_id, version_number, created_at, user_id, user_email,
                        segmentation_version, landmark_state_json, implant_state_json,
                        measurement_state_json, model_refs_json, change_description
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
        return self.get_digital_twin_version(case_id, next_ver)  # type: ignore[return-value]

    def list_digital_twin_versions(self, case_id: str) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM digital_twin_versions WHERE case_id = %s ORDER BY version_number DESC",
                    (case_id,),
                )
                return [self._row_to_version(r) for r in cur.fetchall()]

    def get_digital_twin_version(self, case_id: str, version_number: int) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM digital_twin_versions WHERE case_id = %s AND version_number = %s",
                    (case_id, version_number),
                )
                row = cur.fetchone()
                return self._row_to_version(row) if row else None

    @staticmethod
    def _row_to_version(row: Dict[str, Any]) -> Dict[str, Any]:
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
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO evidence_audit_events (
                        id, case_id, structure_key, previous_status, new_status,
                        action, reviewer_id, reviewer_email, notes, details_json,
                        case_deleted, retention_policy, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                        False,
                        "retained_no_phi",
                        now_iso,
                    ),
                )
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
    def _row_to_evidence_audit(r: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": r["id"],
            "caseId": r["case_id"],
            "structureKey": r["structure_key"],
            "previousStatus": r["previous_status"],
            "newStatus": r["new_status"],
            "action": r["action"],
            "reviewerId": r["reviewer_id"],
            "reviewerEmail": r["reviewer_email"],
            "notes": r["notes"],
            "details": _parse_json_optional(r["details_json"], {}),
            "caseDeleted": bool(r.get("case_deleted", False)),
            "retentionPolicy": r.get("retention_policy") or "retained_no_phi",
            "createdAt": r["created_at"],
        }

    def list_evidence_audit(self, case_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM evidence_audit_events WHERE case_id = %s ORDER BY created_at DESC LIMIT %s",
                    (case_id, limit),
                )
                return [self._row_to_evidence_audit(r) for r in cur.fetchall()]

    def list_retained_evidence_audit(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM evidence_audit_events ORDER BY created_at DESC LIMIT %s",
                    (limit,),
                )
                return [self._row_to_evidence_audit(r) for r in cur.fetchall()]
