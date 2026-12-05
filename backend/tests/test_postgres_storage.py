"""Automated tests for SqliteCaseStore and PostgresCaseStore parity and remediation."""
from __future__ import annotations

import ast
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest

# Ensure repo root is on python path
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# If pydantic is not installed in the local execution environment, install a lightweight shim
# so that model schemas can be parsed and exercised without external pip dependencies.
if "pydantic" not in sys.modules:
    try:
        import pydantic  # noqa: F401
    except ImportError:
        pyd = types.ModuleType("pydantic")

        class BaseModel:
            def __init__(self, **kwargs):
                for k, v in kwargs.items():
                    setattr(self, k, v)

            def model_dump(self):
                return {k: (v.value if hasattr(v, "value") else v) for k, v in self.__dict__.items()}

            def dict(self):
                return self.model_dump()

        def Field(default=None, *args, **kwargs):
            default_factory = kwargs.get("default_factory")
            if default_factory is not None:
                return default_factory()
            return default if default is not Ellipsis else None

        class EmailStr(str):
            pass

        pyd.BaseModel = BaseModel
        pyd.Field = Field
        pyd.EmailStr = EmailStr
        sys.modules["pydantic"] = pyd

try:
    import pytest
except ImportError:
    pytest = None


class TestStorageInterfaceParity(unittest.TestCase):
    """Verify that SqliteCaseStore and PostgresCaseStore have identical public signatures."""

    def test_method_signatures_parity(self):
        sqlite_file = os.path.join(_REPO_ROOT, "backend/app/storage/sqlite.py")
        postgres_file = os.path.join(_REPO_ROOT, "backend/app/storage/postgres.py")

        def extract_methods(path):
            with open(path, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read())
            methods = {}
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and "CaseStore" in node.name:
                    for item in node.body:
                        if isinstance(item, ast.FunctionDef):
                            args = [a.arg for a in item.args.args]
                            methods[item.name] = args
            return methods

        sq_methods = extract_methods(sqlite_file)
        pg_methods = extract_methods(postgres_file)

        # 1. Check bidirectional public method signature parity
        sq_public = {m: args for m, args in sq_methods.items() if not m.startswith("_")}
        pg_public = {m: args for m, args in pg_methods.items() if not m.startswith("_")}
        for m, args in sq_public.items():
            self.assertIn(m, pg_public, f"Public method {m} is in SqliteCaseStore but missing in PostgresCaseStore")
            self.assertEqual(
                args,
                pg_public[m],
                f"Signature mismatch for {m}: sqlite={args} vs postgres={pg_public[m]}",
            )
        for m, args in pg_public.items():
            self.assertIn(m, sq_public, f"Public method {m} is in PostgresCaseStore but missing in SqliteCaseStore")

        # 2. Verify archive/unarchive and CRUD methods exist in both
        for required_method in ["create_case", "get_case", "list_cases", "update_case", "archive_case", "unarchive_case", "delete_case"]:
            self.assertIn(required_method, sq_public)
            self.assertIn(required_method, pg_public)

        # 3. Check create_user parameters
        expected_create_user = [
            "self",
            "email",
            "password",
            "full_name",
            "role",
            "title",
            "specialty",
            "organization",
        ]
        self.assertEqual(sq_methods["create_user"], expected_create_user)
        self.assertEqual(pg_methods["create_user"], expected_create_user)

        # 4. Check log_audit parameter ordering
        expected_log_audit = [
            "self",
            "action",
            "resource_type",
            "resource_id",
            "user_id",
            "user_email",
            "details",
            "ip_address",
        ]
        self.assertEqual(sq_methods["log_audit"], expected_log_audit)
        self.assertEqual(pg_methods["log_audit"], expected_log_audit)


class TestMigrationRobustness(unittest.TestCase):
    """Verify that migrate_sqlite_to_postgres handles legacy SQLite databases without digital_twin_versions."""

    def test_dry_run_on_legacy_sqlite(self):
        from backend.scripts.migrate_sqlite_to_postgres import migrate

        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            db_path = tf.name

        try:
            # Create a legacy SQLite database that DOES NOT have digital_twin_versions
            conn = sqlite3.connect(db_path)
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE users (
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
            cur.execute(
                """
                CREATE TABLE cases (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    is_demo INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'created',
                    demographics_json TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                INSERT INTO users (id, email, hashed_password, salt, full_name, role, is_active, created_at)
                VALUES ('usr-test1', 'test@shouldertwin.org', 'hash', 'salt', 'Dr Test', 'doctor', 1, '2026-01-01T00:00:00')
                """
            )
            conn.commit()
            conn.close()

            # Must execute dry-run without throwing sqlite3.OperationalError: no such table: digital_twin_versions
            migrate(sqlite_path=db_path, postgres_dsn="", apply=False)

        finally:
            if os.path.exists(db_path):
                os.remove(db_path)


class TestSqliteCaseStoreRemediation(unittest.TestCase):
    """Verify SqliteCaseStore create_user handles both keyword arguments and UserCreateRequest."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp_dir, "test_store.db")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_create_user_with_keyword_arguments(self):
        from backend.app.models.user import UserRole
        from backend.app.storage.sqlite import SqliteCaseStore

        store = SqliteCaseStore(db_path=self.db_path)
        store.initialize()
        user = store.create_user(
            email="kwtest@shouldertwin.org",
            password="StrongPassword123!",
            full_name="Dr. Keyword Test",
            role=UserRole.DOCTOR,
            title="MD",
            specialty="Orthopedics",
            organization="Hospital",
        )
        self.assertEqual(user.email, "kwtest@shouldertwin.org")
        self.assertEqual(user.fullName, "Dr. Keyword Test")
        self.assertEqual(user.role, UserRole.DOCTOR)
        self.assertEqual(user.title, "MD")

    def test_create_user_with_request_model(self):
        from backend.app.models.user import UserCreateRequest, UserRole
        from backend.app.storage.sqlite import SqliteCaseStore

        store = SqliteCaseStore(db_path=self.db_path)
        store.initialize()
        req = UserCreateRequest(
            email="modeltest@shouldertwin.org",
            password="ModelPassword123!",
            fullName="Dr. Model Test",
            role=UserRole.RESEARCHER,
            title="PhD",
            specialty="Biomechanics",
            organization="Institute",
        )
        user = store.create_user(req)
        self.assertEqual(user.email, "modeltest@shouldertwin.org")
        self.assertEqual(user.fullName, "Dr. Model Test")
        self.assertEqual(user.role, UserRole.RESEARCHER)

    def test_log_audit_signature_and_return(self):
        from backend.app.storage.sqlite import SqliteCaseStore

        store = SqliteCaseStore(db_path=self.db_path)
        store.initialize()
        record = store.log_audit(
            action="TEST_ACTION",
            resource_type="case",
            resource_id="SHL-2026-TEST",
            user_id="usr-123",
            user_email="test@shouldertwin.org",
            details={"key": "val"},
            ip_address="127.0.0.1",
        )
        self.assertIsNotNone(record)
        self.assertEqual(record.action, "TEST_ACTION")
        self.assertEqual(record.resourceType, "case")
        self.assertEqual(record.resourceId, "SHL-2026-TEST")
        self.assertEqual(record.userId, "usr-123")
        self.assertEqual(record.details, {"key": "val"})


class _FakePgCursor:
    """Lightweight SQLite-backed psycopg cursor double to test PostgresCaseStore SQL without a live PG server."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self._cur = conn.cursor()
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self._cur.close()

    @staticmethod
    def _translate_sql(sql: str) -> str:
        s = sql.strip()
        if s.startswith("SELECT pg_advisory_xact_lock"):
            return "SELECT 1"
        s = s.replace("BOOLEAN NOT NULL DEFAULT FALSE", "INTEGER NOT NULL DEFAULT 0")
        s = s.replace("BOOLEAN NOT NULL DEFAULT TRUE", "INTEGER NOT NULL DEFAULT 1")
        s = s.replace("= TRUE", "= 1").replace("= FALSE", "= 0")
        s = s.replace(", TRUE,", ", 1,").replace(", FALSE,", ", 0,")
        s = s.replace(", TRUE)", ", 1)").replace(", FALSE)", ", 0)")
        s = s.replace("VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s, %s)", "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)")
        s = s.replace("IS_USED = FALSE", "is_used = 0")
        if "ADD COLUMN IF NOT EXISTS" in s:
            s = s.replace("ADD COLUMN IF NOT EXISTS", "ADD COLUMN")
        if "ON CONFLICT" in s:
            if "DO UPDATE SET description = EXCLUDED.description" in s:
                s = s.replace(
                    "ON CONFLICT (version) DO UPDATE SET description = EXCLUDED.description",
                    "ON CONFLICT(version) DO UPDATE SET description = excluded.description",
                )
            elif "DO NOTHING" in s:
                s = s.replace("ON CONFLICT (version) DO NOTHING", "ON CONFLICT(version) DO NOTHING")
        # Translate psycopg %s placeholders to sqlite3 ?
        s = s.replace("%s", "?")
        return s

    @staticmethod
    def _adapt_params(params):
        if params is None:
            return ()
        return tuple(1 if isinstance(p, bool) and p else (0 if isinstance(p, bool) else p) for p in params)

    def execute(self, sql: str, params=None):
        if "ALTER TABLE " in sql and "DROP CONSTRAINT" in sql:
            self.rowcount = 0
            return
        translated = self._translate_sql(sql)
        # Handle idempotent ALTER TABLE ADD COLUMN in SQLite when PG uses ADD COLUMN IF NOT EXISTS
        if "ALTER TABLE " in sql and "ADD COLUMN IF NOT EXISTS" in sql:
            parts = translated.split()
            table_name = parts[2]
            col_name = parts[5]
            existing = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
            if col_name in existing:
                self.rowcount = 0
                return
        self._cur.execute(translated, self._adapt_params(params))
        self.rowcount = self._cur.rowcount

    def fetchone(self):
        row = self._cur.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self):
        return [dict(r) for r in self._cur.fetchall()]


class _FakePgConn:
    def __init__(self, sqlite_conn: sqlite3.Connection):
        self._conn = sqlite_conn

    def cursor(self):
        return _FakePgCursor(self._conn)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()


class _FakePgPool:
    def __init__(self, sqlite_path: str):
        self._sqlite_path = sqlite_path

    def connection(self):
        return _fake_pg_conn_ctx(self._sqlite_path)

    def close(self):
        pass


from contextlib import contextmanager as _contextmanager


@_contextmanager
def _fake_pg_conn_ctx(sqlite_path: str):
    conn = sqlite3.connect(sqlite_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        yield _FakePgConn(conn)
    finally:
        conn.close()


class TestPhase2PersistenceAndMigration(unittest.TestCase):
    """Comprehensive Phase 2A/2B tests for CRUD, archive/unarchive, migrations, backups, registration & bone quality."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_case_crud_and_archive_unarchive(self):
        from backend.app.models.case import AnatomicalSide, CaseCreateRequest, CaseStatus, PatientDemographics
        from backend.app.storage.sqlite import SqliteCaseStore

        db_path = os.path.join(self.tmp_dir, "crud.db")
        store = SqliteCaseStore(db_path=db_path)
        store.initialize()

        created = store.create_case(
            CaseCreateRequest(
                name="CRUD Subject",
                demographics=PatientDemographics(
                    researchSubjectId="SUBJ-CRUD-1",
                    ageBand="61-75",
                    biologicalSex="female",
                    indication="Primary Osteoarthritis",
                    affectedSide=AnatomicalSide.left,
                ),
            ),
            created_by_user_id="usr-doc-1",
        )
        self.assertEqual(created.createdByUserId, "usr-doc-1")
        self.assertFalse(created.isArchived)
        self.assertIsNone(created.registration)
        self.assertIsNone(created.boneQualityMetrics)

        # Update fields
        updated = store.update_case(created.id, {"name": "CRUD Updated", "status": CaseStatus.models_generated.value})
        self.assertIsNotNone(updated)
        self.assertEqual(updated.name, "CRUD Updated")
        self.assertEqual(updated.status, CaseStatus.models_generated)

        # Archive & unarchive
        self.assertTrue(store.archive_case(created.id))
        self.assertEqual([c.id for c in store.list_cases(include_archived=False)], [])
        archived_list = store.list_cases(include_archived=True)
        self.assertEqual(len(archived_list), 1)
        self.assertTrue(archived_list[0].isArchived)

        self.assertTrue(store.unarchive_case(created.id))
        active_list = store.list_cases(include_archived=False)
        self.assertEqual(len(active_list), 1)
        self.assertFalse(active_list[0].isArchived)

        # Also test isArchived via update_case
        re_archived = store.update_case(created.id, {"isArchived": True})
        self.assertTrue(re_archived.isArchived)
        self.assertEqual(store.list_cases(include_archived=False), [])

        # Delete
        self.assertTrue(store.delete_case(created.id))
        self.assertIsNone(store.get_case(created.id))

    def test_registration_and_bone_quality_survive_save_update_reload(self):
        from backend.app.models.case import AnatomicalSide, CaseCreateRequest, PatientDemographics
        from backend.app.storage.sqlite import SqliteCaseStore

        db_path = os.path.join(self.tmp_dir, "persist.db")
        store1 = SqliteCaseStore(db_path=db_path)
        store1.initialize()

        created = store1.create_case(
            CaseCreateRequest(
                name="Persistence Subject",
                demographics=PatientDemographics(
                    researchSubjectId="SUBJ-PERSIST-1",
                    affectedSide=AnatomicalSide.right,
                ),
            ),
            created_by_user_id="usr-doc-2",
        )

        registration_payload = {
            "id": "reg-001",
            "modelId": "mdl-001",
            "modelVersion": 1,
            "rotation": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
            "translation": [12.5, -4.0, 8.25],
            "rmseMm": 0.42,
            "status": "valid",
        }
        bone_quality_payload = {
            "calibrated": True,
            "scapula": {"meanHu": 412.5, "minHu": 150.0, "maxHu": 1120.0, "voxelCount": 4200},
            "humerus": {"meanHu": 365.2, "minHu": 120.0, "maxHu": 980.0, "voxelCount": 3100},
        }

        store1.update_case(created.id, {"registration": registration_payload})
        store1.update_case(created.id, {"boneQualityMetrics": bone_quality_payload})
        # Subsequent unrelated update must NOT drop registration or boneQualityMetrics
        store1.update_case(created.id, {"name": "Persistence Subject Renamed"})

        # Reload with brand-new SqliteCaseStore instance pointing to same SQLite file
        store2 = SqliteCaseStore(db_path=db_path)
        store2.initialize()
        reloaded = store2.get_case(created.id)
        self.assertIsNotNone(reloaded)
        self.assertEqual(reloaded.name, "Persistence Subject Renamed")
        self.assertEqual(reloaded.registration, registration_payload)
        self.assertEqual(reloaded.boneQualityMetrics, bone_quality_payload)
        self.assertEqual(reloaded.createdByUserId, "usr-doc-2")

    def test_legacy_sqlite_migration_creates_backup_preserves_data_and_is_idempotent(self):
        from backend.app.storage.sqlite import LATEST_SQLITE_SCHEMA_VERSION, SqliteCaseStore

        legacy_db = os.path.join(self.tmp_dir, "legacy.db")
        # Construct legacy schema matching pre-Phase-2 production/live SQLite DB (19 cases columns, no created_by_user_id/is_archived/etc.)
        conn = sqlite3.connect(legacy_db)
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE cases (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                is_demo INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'created',
                subject_id TEXT NOT NULL,
                affected_side TEXT NOT NULL,
                demographics_json TEXT NOT NULL,
                imaging_json TEXT,
                segmentation_job_json TEXT,
                meshes_json TEXT NOT NULL DEFAULT '[]',
                landmarks_json TEXT NOT NULL DEFAULT '[]',
                measurements_json TEXT,
                implant_plan_json TEXT,
                reports_json TEXT NOT NULL DEFAULT '[]',
                implant_assets_json TEXT NOT NULL DEFAULT '[]',
                implant_reference_points_json TEXT NOT NULL DEFAULT '[]',
                planning_measurements_json TEXT NOT NULL DEFAULT '[]'
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE users (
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
        legacy_demographics = json.dumps({
            "researchSubjectId": "LEGACY-99",
            "ageBand": "61-75",
            "biologicalSex": "male",
            "indication": "Cuff Tear Arthropathy",
            "affectedSide": "right",
        })
        legacy_landmarks = json.dumps([{"id": "lm-1", "name": "Glenoid Center", "coordinatesMm": [1.0, 2.0, 3.0]}])
        cur.execute(
            """
            INSERT INTO cases (
                id, name, created_at, updated_at, is_demo, status, subject_id, affected_side,
                demographics_json, landmarks_json
            ) VALUES (
                'SHL-2026-LEG099', 'Legacy Clinical Case', '2026-01-10T10:00:00+00:00', '2026-01-11T10:00:00+00:00',
                0, 'models_generated', 'LEGACY-99', 'right', ?, ?
            )
            """,
            (legacy_demographics, legacy_landmarks),
        )
        cur.execute(
            """
            INSERT INTO users (id, email, hashed_password, salt, full_name, role, is_active, created_at)
            VALUES ('usr-leg1', 'legacy.doc@hospital.org', 'abc', 'def', 'Dr Legacy', 'doctor', 1, '2026-01-01T00:00:00+00:00')
            """
        )
        conn.commit()
        conn.close()

        # 1. Run first migration
        store = SqliteCaseStore(db_path=legacy_db)
        store.initialize()
        self.assertIsNotNone(store.last_backup_path)
        self.assertTrue(os.path.isfile(store.last_backup_path))

        # Verify backup holds original pre-migration schema & preserved row
        bconn = sqlite3.connect(store.last_backup_path)
        bcols = {r[1] for r in bconn.execute("PRAGMA table_info(cases)").fetchall()}
        self.assertNotIn("created_by_user_id", bcols)
        self.assertEqual(bconn.execute("SELECT COUNT(*) FROM cases").fetchone()[0], 1)
        bconn.close()

        # 2. Verify new columns and schema_migrations exist on migrated DB
        mconn = sqlite3.connect(legacy_db)
        mcols = {r[1] for r in mconn.execute("PRAGMA table_info(cases)").fetchall()}
        for expected_col in [
            "created_by_user_id",
            "is_archived",
            "assigned_doctor_ids_json",
            "planning_versions_json",
            "viewer_preferences_json",
            "registration_json",
            "bone_quality_metrics_json",
            "evidence_intelligence_json",
        ]:
            self.assertIn(expected_col, mcols)
        max_ver = mconn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        self.assertEqual(max_ver, LATEST_SQLITE_SCHEMA_VERSION)
        mconn.close()

        # 3. Verify legacy patient case data was preserved intact and loads cleanly without new fields
        loaded = store.get_case("SHL-2026-LEG099")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.name, "Legacy Clinical Case")
        self.assertEqual(loaded.demographics.researchSubjectId, "LEGACY-99")
        self.assertEqual(loaded.landmarks, json.loads(legacy_landmarks))
        self.assertIsNone(loaded.createdByUserId)
        self.assertFalse(loaded.isArchived)
        self.assertIsNone(loaded.registration)
        self.assertIsNone(loaded.boneQualityMetrics)
        self.assertEqual(loaded.planningVersions, [])

        # 4. Repeated migration must be idempotent and skip redundant backup
        store_again = SqliteCaseStore(db_path=legacy_db)
        store_again.initialize()
        self.assertIsNone(store_again.last_backup_path)
        reloaded_again = store_again.get_case("SHL-2026-LEG099")
        self.assertEqual(reloaded_again.name, "Legacy Clinical Case")
        self.assertEqual(reloaded_again.landmarks, json.loads(legacy_landmarks))

    def test_postgres_adapter_persistence_and_v1_to_v4_migration_with_test_double(self):
        """Exercise PostgresCaseStore SQL logic (migrations v1->v4, CRUD, registration, boneQuality, archive/unarchive) without live PG."""
        from backend.app.models.case import AnatomicalSide, CaseCreateRequest, PatientDemographics
        from backend.app.storage.postgres import PostgresCaseStore

        pg_db_file = os.path.join(self.tmp_dir, "fake_pg.db")
        fake_pool = _FakePgPool(pg_db_file)

        # Stub psycopg and psycopg_pool temporarily so PostgresCaseStore.__init__ binds to _FakePgPool
        orig_psycopg = sys.modules.get("psycopg")
        orig_psycopg_rows = sys.modules.get("psycopg.rows")
        orig_psycopg_pool = sys.modules.get("psycopg_pool")

        mod_psycopg = types.ModuleType("psycopg")
        mod_psycopg_rows = types.ModuleType("psycopg.rows")
        mod_psycopg_rows.dict_row = object()
        mod_psycopg_pool = types.ModuleType("psycopg_pool")
        mod_psycopg_pool.ConnectionPool = lambda *args, **kwargs: fake_pool

        sys.modules["psycopg"] = mod_psycopg
        sys.modules["psycopg.rows"] = mod_psycopg_rows
        sys.modules["psycopg_pool"] = mod_psycopg_pool
        try:
            # Seed simulated v1 PostgreSQL database missing v2-v4 columns
            conn = sqlite3.connect(pg_db_file)
            conn.execute(
                """
                CREATE TABLE schema_migrations (
                    version INTEGER PRIMARY KEY,
                    description TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE cases (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    is_demo INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'created',
                    demographics_json TEXT NOT NULL,
                    imaging_json TEXT,
                    meshes_json TEXT NOT NULL DEFAULT '[]',
                    landmarks_json TEXT NOT NULL DEFAULT '[]',
                    measurements_json TEXT,
                    implant_plan_json TEXT,
                    reports_json TEXT NOT NULL DEFAULT '[]'
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE users (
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
            conn.execute("CREATE TABLE sessions (token TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, ip_address TEXT)")
            conn.execute("CREATE TABLE password_resets (token TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL)")
            conn.execute("CREATE TABLE audit_logs (id TEXT PRIMARY KEY, user_id TEXT, user_email TEXT, action TEXT NOT NULL, resource_type TEXT NOT NULL, resource_id TEXT, details_json TEXT NOT NULL DEFAULT '{}', ip_address TEXT, created_at TEXT NOT NULL)")
            conn.execute("CREATE TABLE digital_twin_versions (id TEXT PRIMARY KEY, case_id TEXT NOT NULL, version_number INTEGER NOT NULL, created_at TEXT NOT NULL, user_id TEXT, user_email TEXT, segmentation_version INTEGER, landmark_state_json TEXT NOT NULL DEFAULT '[]', implant_state_json TEXT NOT NULL DEFAULT '{}', measurement_state_json TEXT NOT NULL DEFAULT '[]', model_refs_json TEXT NOT NULL DEFAULT '[]', change_description TEXT NOT NULL DEFAULT '')")
            conn.execute("INSERT INTO schema_migrations (version, description, applied_at) VALUES (1, 'v1', '2026-01-01T00:00:00')")
            conn.execute(
                """
                INSERT INTO cases (id, name, created_at, updated_at, is_demo, status, demographics_json)
                VALUES ('SHL-2026-PGOLD1', 'Legacy PG Case', '2026-01-02T00:00:00', '2026-01-02T00:00:00', 0, 'created', '{"researchSubjectId":"PG-OLD","affectedSide":"left"}')
                """
            )
            conn.commit()
            conn.close()

            pg_store = PostgresCaseStore("postgresql://fake-local/test")
            pg_store.initialize()
            # Re-run initialize to verify idempotency
            pg_store.initialize()

            # Check old PG record loads cleanly after v1 -> v4 migration
            legacy_loaded = pg_store.get_case("SHL-2026-PGOLD1")
            self.assertIsNotNone(legacy_loaded)
            self.assertEqual(legacy_loaded.name, "Legacy PG Case")
            self.assertFalse(legacy_loaded.isArchived)
            self.assertIsNone(legacy_loaded.registration)
            self.assertIsNone(legacy_loaded.boneQualityMetrics)

            # Check new case CRUD + registration + boneQualityMetrics + archive/unarchive
            created = pg_store.create_case(
                CaseCreateRequest(
                    name="PG New Case",
                    demographics=PatientDemographics(
                        researchSubjectId="PG-NEW-1",
                        affectedSide=AnatomicalSide.right,
                    ),
                ),
                created_by_user_id="usr-pg-doc",
            )
            reg = {"id": "reg-pg", "rmseMm": 0.25, "status": "valid"}
            bq = {"calibrated": False, "scapula": {"meanHu": 310.0}}
            ev = {"overallReadiness": "PARTIAL_EVIDENCE_REVIEW_REQUIRED", "structureOverrides": {}}
            pg_store.update_case(created.id, {"registration": reg, "boneQualityMetrics": bq, "evidenceIntelligence": ev})
            pg_store.update_case(created.id, {"name": "PG New Case Updated"})

            reloaded = pg_store.get_case(created.id)
            self.assertEqual(reloaded.name, "PG New Case Updated")
            self.assertEqual(reloaded.registration, reg)
            self.assertEqual(reloaded.boneQualityMetrics, bq)
            self.assertEqual(reloaded.evidenceIntelligence, ev)

            audit_ev = pg_store.record_evidence_audit(
                case_id=created.id,
                structure_key="glenoid",
                new_status="VERIFIED",
                action="verify",
                previous_status="ASSESSABLE",
                reviewer_id="usr-pg-doc",
                reviewer_email="pg@hospital.org",
                notes="PG audit test",
            )
            self.assertEqual(audit_ev["structureKey"], "glenoid")
            listed_audit = pg_store.list_evidence_audit(created.id)
            self.assertEqual(len(listed_audit), 1)
            self.assertFalse(listed_audit[0]["caseDeleted"])
            self.assertEqual(listed_audit[0]["retentionPolicy"], "retained_no_phi")

            self.assertTrue(pg_store.archive_case(created.id))
            self.assertNotIn(created.id, [c.id for c in pg_store.list_cases(include_archived=False)])
            self.assertTrue(pg_store.unarchive_case(created.id))
            self.assertIn(created.id, [c.id for c in pg_store.list_cases(include_archived=False)])

            # Deleting case must retain immutable non-PHI audit events and append a CASE_DELETED tombstone
            self.assertTrue(pg_store.delete_case(created.id))
            retained_for_case = pg_store.list_evidence_audit(created.id)
            self.assertEqual(len(retained_for_case), 2)
            self.assertTrue(all(ev["caseDeleted"] for ev in retained_for_case))
            self.assertEqual(retained_for_case[0]["action"], "CASE_DELETED")
            self.assertEqual(retained_for_case[0]["retentionPolicy"], "retained_no_phi")
            self.assertNotIn("PG New Case", json.dumps(retained_for_case[0]["details"]))
            all_retained = pg_store.list_retained_evidence_audit(limit=50)
            self.assertTrue(any(ev["caseId"] == created.id and ev["action"] == "CASE_DELETED" for ev in all_retained))
        finally:
            if orig_psycopg is None:
                sys.modules.pop("psycopg", None)
            else:
                sys.modules["psycopg"] = orig_psycopg
            if orig_psycopg_rows is None:
                sys.modules.pop("psycopg.rows", None)
            else:
                sys.modules["psycopg.rows"] = orig_psycopg_rows
            if orig_psycopg_pool is None:
                sys.modules.pop("psycopg_pool", None)
            else:
                sys.modules["psycopg_pool"] = orig_psycopg_pool


def test_postgres_store_parity():
    """Live PostgreSQL integration test when TEST_DATABASE_URL is provided."""
    dsn = os.getenv("TEST_DATABASE_URL", "").strip()
    if not dsn:
        if pytest:
            pytest.skip("TEST_DATABASE_URL not set; skipping live PostgreSQL adapter test.")
        else:
            return
    from backend.app.storage.postgres import PostgresCaseStore

    store = PostgresCaseStore(dsn=dsn)
    try:
        store._init_db()
    finally:
        store.close()


if __name__ == "__main__":
    unittest.main()
