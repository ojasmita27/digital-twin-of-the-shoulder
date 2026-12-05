"""Phase 2C tests for explicit storage lifecycle, import safety, atomic migrations, backups, FK enforcement, and FastAPI lifespan."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

# Ensure repo root is on python path
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# Lightweight pydantic fallback when running in stdlib-only environments
if "pydantic" not in sys.modules:
    try:
        import pydantic  # noqa: F401
    except ImportError:
        pyd = types.ModuleType("pydantic")

        class BaseModel:
            def __init__(self, **kwargs):
                for k, v in kwargs.items():
                    setattr(self, k, v)

            def model_dump(self, *args, **kwargs):
                return {k: (v.value if hasattr(v, "value") else v) for k, v in self.__dict__.items()}

            def dict(self, *args, **kwargs):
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
    from fastapi.testclient import TestClient  # type: ignore

    HAS_FASTAPI = True
except ImportError:
    TestClient = None  # type: ignore
    HAS_FASTAPI = False


def _create_legacy_19_col_db(db_path: str) -> None:
    """Create a realistic pre-Phase-2 legacy 19-column SQLite database with persisted rows."""
    conn = sqlite3.connect(db_path)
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
    cur.execute(
        """
        CREATE TABLE sessions (
            token TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            ip_address TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE password_resets (
            token TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE audit_logs (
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
    demographics = json.dumps(
        {
            "researchSubjectId": "SUBJ-LEG-2C",
            "ageBand": "61-75",
            "biologicalSex": "female",
            "indication": "Primary Osteoarthritis",
            "affectedSide": "right",
        }
    )
    landmarks = json.dumps([{"id": "lm-gc", "name": "Glenoid Center", "coordinatesMm": [2.0, 4.0, 6.0]}])
    cur.execute(
        """
        INSERT INTO users (id, email, hashed_password, salt, full_name, role, is_active, created_at)
        VALUES ('usr-leg-1', 'legacy@hospital.org', 'hash123', 'salt123', 'Dr. Legacy', 'doctor', 1, '2026-01-01T00:00:00+00:00')
        """
    )
    cur.execute(
        """
        INSERT INTO cases (
            id, name, created_at, updated_at, is_demo, status, subject_id, affected_side,
            demographics_json, landmarks_json
        ) VALUES (
            'SHL-2026-LEG02C', 'Legacy Subject 2C', '2026-01-02T00:00:00+00:00', '2026-01-03T00:00:00+00:00',
            0, 'models_generated', 'SUBJ-LEG-2C', 'right', ?, ?
        )
        """,
        (demographics, landmarks),
    )
    cur.execute(
        """
        INSERT INTO sessions (token, user_id, created_at, expires_at, ip_address)
        VALUES ('tok-leg-1', 'usr-leg-1', '2026-01-01T00:00:00+00:00', '2099-01-01T00:00:00+00:00', '127.0.0.1')
        """
    )
    cur.execute(
        """
        INSERT INTO audit_logs (id, user_id, user_email, action, resource_type, resource_id, details_json, created_at)
        VALUES ('aud-leg-1', 'usr-leg-1', 'legacy@hospital.org', 'LEGACY_EVENT', 'case', 'SHL-2026-LEG02C', '{}', '2026-01-02T00:00:00+00:00')
        """
    )
    conn.commit()
    conn.close()


class TestImportSafetyAndLifecycle(unittest.TestCase):
    """Test Categories A & B: Zero import side effects and explicit lifecycle management."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()

    def tearDown(self):
        import backend.app.storage as storage_module

        storage_module.set_case_store(None)
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_a_import_has_zero_persistent_side_effects_in_fresh_process(self):
        target_db = os.path.join(self.tmp_dir, "nested_uncreated", "shouldertwin_import_check.db")
        env = os.environ.copy()
        env["DATABASE_PATH"] = target_db
        env["DATABASE_URL"] = ""
        env["PYTHONPATH"] = _REPO_ROOT

        script = (
            "import os, sys, types\n"
            "if 'pydantic' not in sys.modules:\n"
            "    try:\n"
            "        import pydantic\n"
            "    except ImportError:\n"
            "        p = types.ModuleType('pydantic')\n"
            "        p.BaseModel = type('BaseModel', (), {})\n"
            "        p.Field = lambda *a, **k: None\n"
            "        p.EmailStr = str\n"
            "        sys.modules['pydantic'] = p\n"
            "import backend.app.storage as st\n"
            "import backend.app.storage.sqlite as st_sq\n"
            "import backend.app.storage.postgres as st_pg\n"
            "assert st_sq.case_store is None\n"
            "try:\n"
            "    st.get_case_store()\n"
            "    raise AssertionError('get_case_store() must fail before init_storage()')\n"
            "except RuntimeError:\n"
            "    pass\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=_REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"Subprocess failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
        self.assertFalse(os.path.exists(target_db))
        self.assertFalse(os.path.exists(os.path.dirname(target_db)))

    def test_a_constructors_do_not_touch_disk_or_network(self):
        from backend.app.storage.postgres import PostgresCaseStore
        from backend.app.storage.sqlite import SqliteCaseStore

        uncreated_dir = os.path.join(self.tmp_dir, "never_created")
        db_path = os.path.join(uncreated_dir, "lazy.db")
        sq = SqliteCaseStore(db_path=db_path)
        pg = PostgresCaseStore("postgresql://nonexistent-host:5432/db")

        self.assertFalse(sq._initialized)
        self.assertFalse(pg._initialized)
        self.assertIsNone(pg._pool)
        self.assertFalse(os.path.exists(db_path))
        self.assertFalse(os.path.exists(uncreated_dir))

    def test_b_explicit_init_get_and_close_storage_lifecycle(self):
        import backend.app.storage as storage_module
        from backend.app.storage.sqlite import LATEST_SQLITE_SCHEMA_VERSION, SqliteCaseStore

        storage_module.close_storage()
        with self.assertRaises(RuntimeError):
            storage_module.get_case_store()

        temp_db = os.path.join(self.tmp_dir, "explicit_lifecycle.db")
        store = storage_module.init_storage(db_path=temp_db, database_url="")
        self.assertIsInstance(store, SqliteCaseStore)
        self.assertTrue(store._initialized)
        self.assertIs(storage_module.get_case_store(), store)
        self.assertTrue(os.path.isfile(temp_db))

        # Subsequent non-forced init_storage returns same active instance
        self.assertIs(storage_module.init_storage(db_path=temp_db, database_url=""), store)

        conn = sqlite3.connect(temp_db)
        max_ver = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        conn.close()
        self.assertEqual(max_ver, LATEST_SQLITE_SCHEMA_VERSION)

        storage_module.close_storage()
        with self.assertRaises(RuntimeError):
            storage_module.get_case_store()


class TestMigrationSafetyAndHardening(unittest.TestCase):
    """Test Category C: Versioned migrations, atomic rollback, backup integrity & ACL, FK, concurrency, JSON null."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()

    def tearDown(self):
        import backend.app.storage as storage_module

        storage_module.set_case_store(None)
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_c1_legacy_migration_backup_permissions_and_idempotency(self):
        from backend.app.storage.sqlite import LATEST_SQLITE_SCHEMA_VERSION, SqliteCaseStore

        legacy_db = os.path.join(self.tmp_dir, "legacy_c1.db")
        _create_legacy_19_col_db(legacy_db)

        store = SqliteCaseStore(db_path=legacy_db)
        store.initialize()

        backup_path = store.last_backup_path
        self.assertIsNotNone(backup_path)
        self.assertTrue(os.path.isfile(backup_path))

        if os.name == "posix":
            mode = stat.S_IMODE(os.stat(backup_path).st_mode)
            self.assertEqual(mode, 0o600)
        elif os.name == "nt":
            import subprocess as _sp

            acl = _sp.run(["icacls", backup_path], capture_output=True, text=True, check=False)
            self.assertEqual(acl.returncode, 0, msg=acl.stderr)
            self.assertFalse(
                any(tok in acl.stdout.lower() for tok in ("everyone:(", "builtin\\users:(")),
                msg=f"Unexpected broad principal in backup ACL:\n{acl.stdout}",
            )

        bconn = sqlite3.connect(backup_path)
        self.assertEqual(bconn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        bcols = {r[1] for r in bconn.execute("PRAGMA table_info(cases)").fetchall()}
        self.assertEqual(len(bcols), 19)
        bconn.close()

        conn = sqlite3.connect(legacy_db)
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
        self.assertEqual(versions, [1, 2, 3, 4, 5, 6])
        self.assertEqual(versions[-1], LATEST_SQLITE_SCHEMA_VERSION)
        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        self.assertEqual(fk_violations, [])
        conn.close()

        loaded = store.get_case("SHL-2026-LEG02C")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.name, "Legacy Subject 2C")
        self.assertEqual(len(loaded.landmarks), 1)
        self.assertIsNotNone(store.get_user_by_session_token("tok-leg-1"))

        # Idempotent re-init creates no second backup
        store2 = SqliteCaseStore(db_path=legacy_db)
        store2.initialize()
        self.assertIsNone(store2.last_backup_path)

    def test_c1b_windows_acl_restriction_invokes_icacls_with_owner_rwd(self):
        from backend.app.storage.sqlite import _restrict_backup_permissions

        dummy_bak = os.path.join(self.tmp_dir, "dummy.bak")
        with open(dummy_bak, "wb") as f:
            f.write(b"bak")

        completed = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch("backend.app.storage.sqlite.os.name", "nt"):
            with patch.dict(os.environ, {"USERNAME": "Surgeon", "USERDOMAIN": "WORKSTATION"}, clear=False):
                with patch("backend.app.storage.sqlite.subprocess.run", return_value=completed) as mock_run:
                    _restrict_backup_permissions(dummy_bak)

        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[0], "icacls")
        self.assertEqual(cmd[1], dummy_bak)
        self.assertIn("/inheritance:r", cmd)
        self.assertIn("/grant:r", cmd)
        self.assertIn("WORKSTATION\\Surgeon:(R,W,D)", cmd)

    def test_c2_partial_migration_failure_rolls_back_atomically_and_preserves_backup(self):
        from backend.app.storage.sqlite import SqliteCaseStore

        legacy_db = os.path.join(self.tmp_dir, "legacy_fail_rollback.db")
        _create_legacy_19_col_db(legacy_db)

        store = SqliteCaseStore(db_path=legacy_db)
        orig_ensure = store._ensure_missing_columns
        calls = {"count": 0}

        def failing_ensure(cursor, table_name, columns):
            # Step 2 runs on (cases, v2), (users, ...), (password_resets, ...)
            # Fail inside step 3 when cases receives v3 columns
            if table_name == "cases" and any(c[0] == "is_archived" for c in columns):
                calls["count"] += 1
                raise RuntimeError("Simulated step 3 migration crash")
            return orig_ensure(cursor, table_name, columns)

        store._ensure_missing_columns = failing_ensure
        with self.assertRaisesRegex(RuntimeError, "Simulated step 3 migration crash"):
            store.initialize()

        self.assertEqual(calls["count"], 1)
        self.assertFalse(store._initialized)
        # Pre-migration backup must remain valid on disk
        self.assertIsNotNone(store.last_backup_path)
        self.assertTrue(os.path.isfile(store.last_backup_path))

        # Database MUST have rolled back step 1 & step 2 changes completely
        conn = sqlite3.connect(legacy_db)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        self.assertNotIn("schema_migrations", tables)
        self.assertNotIn("invitations", tables)
        self.assertNotIn("digital_twin_versions", tables)
        case_cols = [r[1] for r in conn.execute("PRAGMA table_info(cases)").fetchall()]
        self.assertEqual(len(case_cols), 19)
        self.assertNotIn("planning_versions_json", case_cols)
        self.assertEqual(conn.execute("SELECT name FROM cases WHERE id='SHL-2026-LEG02C'").fetchone()[0], "Legacy Subject 2C")
        self.assertEqual(conn.execute("SELECT email FROM users WHERE id='usr-leg-1'").fetchone()[0], "legacy@hospital.org")
        conn.close()

        # Restoring normal helper lets subsequent initialize() recover and upgrade cleanly
        store._ensure_missing_columns = orig_ensure
        store.initialize()
        self.assertTrue(store._initialized)
        loaded = store.get_case("SHL-2026-LEG02C")
        self.assertIsNotNone(loaded)
        self.assertFalse(loaded.isArchived)

    def test_c3_backup_integrity_failure_aborts_before_mutation_and_restore_works(self):
        from backend.app.storage.sqlite import SqliteCaseStore

        legacy_db = os.path.join(self.tmp_dir, "legacy_corrupt_backup.db")
        _create_legacy_19_col_db(legacy_db)

        store = SqliteCaseStore(db_path=legacy_db)
        real_connect = sqlite3.connect

        class _CorruptIntegrityConn(sqlite3.Connection):
            def execute(self, sql, *args, **kwargs):
                if "PRAGMA integrity_check" in sql:
                    class _Cur:
                        def fetchone(self_inner):
                            return ("*** in database main *** malformed",)

                    return _Cur()
                return super().execute(sql, *args, **kwargs)

        def fake_connect(database, *args, **kwargs):
            if isinstance(database, str) and database.endswith(".bak"):
                kwargs = dict(kwargs)
                kwargs["factory"] = _CorruptIntegrityConn
            return real_connect(database, *args, **kwargs)

        with patch.object(store, "_apply_migrations", wraps=store._apply_migrations) as spy_mig:
            with patch("backend.app.storage.sqlite.sqlite3.connect", side_effect=fake_connect):
                with self.assertRaisesRegex(RuntimeError, "integrity check failed"):
                    store.initialize()
            self.assertEqual(spy_mig.call_count, 0)

        # No .bak file left behind, and legacy DB remains completely untouched at 19 cols
        baks = [f for f in os.listdir(self.tmp_dir) if f.endswith(".bak")]
        self.assertEqual(baks, [])
        conn = sqlite3.connect(legacy_db)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        self.assertNotIn("schema_migrations", tables)
        conn.close()

        # Now run genuine migration and verify restoring from the verified .bak file works cleanly
        store.initialize()
        backup_path = store.last_backup_path
        self.assertIsNotNone(backup_path)
        restored_db = os.path.join(self.tmp_dir, "restored.db")
        shutil.copy2(backup_path, restored_db)

        rconn = sqlite3.connect(restored_db)
        self.assertEqual(rconn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(rconn.execute("SELECT COUNT(*) FROM cases").fetchone()[0], 1)
        rconn.close()

        restored_store = SqliteCaseStore(db_path=restored_db)
        restored_store.initialize()
        self.assertEqual(restored_store.get_case("SHL-2026-LEG02C").name, "Legacy Subject 2C")

    def test_c4_foreign_keys_enforced_on_every_connection(self):
        from backend.app.models.user import UserRole
        from backend.app.storage.sqlite import SqliteCaseStore

        db_path = os.path.join(self.tmp_dir, "fk_test.db")
        store = SqliteCaseStore(db_path=db_path)
        store.initialize()

        with store._get_connection() as conn:
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                    ("orphan-tok", "nonexistent-user-id", "2026-01-01T00:00:00Z", "2099-01-01T00:00:00Z"),
                )

        # Verify ON DELETE CASCADE removes child sessions
        user = store.create_user(
            email="fkuser@hospital.org",
            password="StrongPassword123!",
            full_name="FK Check User",
            role=UserRole.DOCTOR,
        )
        tok, _ = store.create_session(user.id)
        self.assertIsNotNone(store.get_user_by_session_token(tok))

        with store._get_connection() as conn:
            conn.execute("DELETE FROM users WHERE id = ?", (user.id,))
            conn.commit()
            remaining = conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id = ?", (user.id,)).fetchone()[0]
            self.assertEqual(remaining, 0)

    def test_c5_concurrent_initialization_and_migration_is_safe(self):
        from backend.app.config import settings
        from backend.app.storage.sqlite import LATEST_SQLITE_SCHEMA_VERSION, SqliteCaseStore

        legacy_db = os.path.join(self.tmp_dir, "concurrent_legacy.db")
        _create_legacy_19_col_db(legacy_db)

        orig_env = settings.ENVIRONMENT
        orig_seed = settings.ALLOW_DEV_SEEDING
        settings.ENVIRONMENT = "development"
        settings.ALLOW_DEV_SEEDING = True
        try:
            worker_count = 6
            barrier = threading.Barrier(worker_count)
            errors = []

            def worker():
                try:
                    barrier.wait(timeout=10.0)
                    s = SqliteCaseStore(db_path=legacy_db)
                    s.initialize()
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(worker_count)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30.0)

            self.assertEqual(errors, [])
            conn = sqlite3.connect(legacy_db)
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], LATEST_SQLITE_SCHEMA_VERSION)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users WHERE email='doctor@shouldertwin.org'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cases WHERE id='SHL-2026-LEG02C'").fetchone()[0], 1)
            conn.close()
        finally:
            settings.ENVIRONMENT = orig_env
            settings.ALLOW_DEV_SEEDING = orig_seed

    def test_c6_legacy_json_null_and_empty_compatibility(self):
        from backend.app.models.case import AnatomicalSide, CaseCreateRequest, PatientDemographics
        from backend.app.storage.postgres import _parse_json_list as pg_parse_json_list
        from backend.app.storage.sqlite import SqliteCaseStore, _parse_json_list as sq_parse_json_list

        db_path = os.path.join(self.tmp_dir, "json_null.db")
        store = SqliteCaseStore(db_path=db_path)
        store.initialize()

        created = store.create_case(
            CaseCreateRequest(
                name="JSON Null Compat Case",
                demographics=PatientDemographics(
                    researchSubjectId="SUBJ-JSON-NULL",
                    affectedSide=AnatomicalSide.left,
                ),
            )
        )

        # Force literal JSON 'null', SQL NULL, and '' across list & nullable JSON fields
        with store._get_connection() as conn:
            conn.execute(
                """
                UPDATE cases SET
                    meshes_json = 'null',
                    landmarks_json = 'null',
                    planning_versions_json = '',
                    implant_assets_json = 'null',
                    implant_reference_points_json = '',
                    planning_measurements_json = 'null',
                    reports_json = 'null',
                    assigned_doctor_ids_json = 'null',
                    registration_json = 'null',
                    bone_quality_metrics_json = 'null',
                    evidence_intelligence_json = 'null',
                    viewer_preferences_json = '',
                    measurements_json = 'null',
                    implant_plan_json = 'null',
                    imaging_json = 'null',
                    segmentation_job_json = 'null'
                WHERE id = ?
                """,
                (created.id,),
            )
            conn.commit()

        loaded = store.get_case(created.id)
        self.assertIsNotNone(loaded)
        for list_field in (
            loaded.meshes,
            loaded.landmarks,
            loaded.planningVersions,
            loaded.implantAssets,
            loaded.implantReferencePoints,
            loaded.planningMeasurements,
            loaded.reports,
            loaded.assignedDoctorIds,
        ):
            self.assertEqual(list_field, [])

        for opt_field in (
            loaded.registration,
            loaded.boneQualityMetrics,
            loaded.evidenceIntelligence,
            loaded.viewerPreferences,
            loaded.measurements,
            loaded.implantPlan,
            loaded.imaging,
            loaded.segmentationJob,
        ):
            self.assertIsNone(opt_field)

        # Verify audit_logs.details_json handles 'null', '', and NULL cleanly
        with store._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (id, user_id, user_email, action, resource_type, resource_id, details_json, created_at)
                VALUES ('aud-null-1', 'u1', 'a@b.org', 'TEST_NULL', 'case', ?, 'null', '2026-01-01T00:00:00Z')
                """,
                (created.id,),
            )
            conn.commit()
        logs = store.list_audit_logs(limit=10)
        null_log = next((item for item in logs if item.id == "aud-null-1"), None)
        self.assertIsNotNone(null_log)
        self.assertEqual(null_log.details, {})

        # Verify shared list helper parity between SQLite and PostgreSQL adapters
        for fn in (sq_parse_json_list, pg_parse_json_list):
            self.assertEqual(fn(None), [])
            self.assertEqual(fn(""), [])
            self.assertEqual(fn("null"), [])
            self.assertEqual(fn("{}"), [])
            self.assertEqual(fn('["case-1"]'), ["case-1"])


class TestFastAPILifespanAndRouters(unittest.TestCase):
    """Test Category D: FastAPI lifespan startup/shutdown, router store usage, and RBAC checks."""

    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()

    def tearDown(self):
        import backend.app.storage as storage_module

        storage_module.set_case_store(None)
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_d0_lifespan_and_router_wiring_ast_check(self):
        """Verify main.py lifespan ordering and dynamic get_case_store() usage across all routers/dependencies."""
        import ast

        main_path = os.path.join(_REPO_ROOT, "backend/app/main.py")
        with open(main_path, "r", encoding="utf-8") as f:
            main_src = f.read()
        main_tree = ast.parse(main_src)

        lifespan_fn = None
        for node in main_tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "lifespan":
                lifespan_fn = node
                break
        self.assertIsNotNone(lifespan_fn, "main.py must define lifespan(app)")

        call_order = [
            n.func.id
            for n in ast.walk(lifespan_fn)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        ]
        self.assertIn("validate_startup_configuration", call_order)
        self.assertIn("init_storage", call_order)
        self.assertIn("close_storage", call_order)
        self.assertLess(
            call_order.index("validate_startup_configuration"),
            call_order.index("init_storage"),
            "validate_startup_configuration() must run before init_storage()",
        )

        # Verify health.py also has no stale case_store import
        with open(os.path.join(_REPO_ROOT, "backend/app/routers/health.py"), "r", encoding="utf-8") as f:
            health_tree = ast.parse(f.read())
        for node in ast.walk(health_tree):
            if isinstance(node, ast.ImportFrom) and node.module and "storage" in node.module:
                self.assertNotIn("case_store", [alias.name for alias in node.names])

        # Verify routers and dependencies do not import stale case_store from ..storage
        checked_paths = [
            "backend/app/dependencies.py",
            "backend/app/routers/auth.py",
            "backend/app/routers/cases.py",
            "backend/app/routers/imaging.py",
            "backend/app/routers/models.py",
            "backend/app/routers/registration.py",
            "backend/app/routers/research.py",
            "backend/app/routers/evidence.py",
        ]
        for rel in checked_paths:
            full = os.path.join(_REPO_ROOT, rel)
            with open(full, "r", encoding="utf-8") as f:
                src = f.read()
            tree = ast.parse(src)
            imported_get_case_store = False
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module and "storage" in node.module:
                    names = [alias.name for alias in node.names]
                    self.assertNotIn("case_store", names, f"{rel} must not import stale case_store")
                    if "get_case_store" in names:
                        imported_get_case_store = True
            self.assertTrue(imported_get_case_store, f"{rel} must import get_case_store")

            # Ensure get_case_store() is never called at module top level
            for top_node in tree.body:
                if not isinstance(top_node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    for sub in ast.walk(top_node):
                        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                            self.assertNotEqual(
                                sub.func.id,
                                "get_case_store",
                                f"{rel} must not call get_case_store() at module import time",
                            )

    def test_d_fastapi_lifespan_initializes_once_wires_routers_and_enforces_rbac(self):
        if not HAS_FASTAPI:
            self.skipTest("fastapi is not installed in this Python environment")
        import backend.app.main as main_module
        import backend.app.storage as storage_module
        from backend.app.config import settings

        storage_module.close_storage()
        test_db = os.path.join(self.tmp_dir, "lifespan_app.db")

        orig_db_path = settings.DATABASE_PATH
        orig_db_url = settings.DATABASE_URL
        orig_env = settings.ENVIRONMENT
        orig_seed = settings.ALLOW_DEV_SEEDING

        settings.DATABASE_PATH = test_db
        settings.DATABASE_URL = ""
        settings.ENVIRONMENT = "development"
        settings.ALLOW_DEV_SEEDING = True

        real_init = main_module.init_storage
        init_calls = []

        def tracked_init(*args, **kwargs):
            init_calls.append((args, kwargs))
            return real_init(*args, **kwargs)

        try:
            with patch.object(main_module, "init_storage", side_effect=tracked_init):
                with TestClient(main_module.app) as client:
                    self.assertEqual(len(init_calls), 1)
                    active_store = storage_module.get_case_store()
                    self.assertEqual(active_store.db_path, test_db)

                    # Unauthenticated access blocked
                    self.assertEqual(client.get("/api/cases").status_code, 401)

                    # Login Doctor 1
                    login_doc = client.post(
                        "/api/auth/login",
                        json={"email": "doctor@shouldertwin.org", "password": "DoctorPass123!"},
                    )
                    self.assertEqual(login_doc.status_code, 200)
                    doc_token = login_doc.json()["token"]
                    doc_headers = {"Authorization": f"Bearer {doc_token}"}

                    # Create case via cases router
                    created_res = client.post(
                        "/api/cases",
                        json={
                            "name": "Lifespan Isolation Subject",
                            "demographics": {
                                "researchSubjectId": "SUBJ-LIFE-1",
                                "affectedSide": "right",
                            },
                            "isDemo": False,
                        },
                        headers=doc_headers,
                    )
                    self.assertEqual(created_res.status_code, 201)
                    case_id = created_res.json()["id"]

                    # Fetch via cases router hits same active store
                    self.assertEqual(client.get(f"/api/cases/{case_id}", headers=doc_headers).status_code, 200)

                    # Researcher cannot view Doctor's private unassigned case (403)
                    login_res = client.post(
                        "/api/auth/login",
                        json={"email": "researcher@shouldertwin.org", "password": "ResearcherPass123!"},
                    )
                    res_headers = {"Authorization": f"Bearer {login_res.json()['token']}"}
                    self.assertEqual(client.get(f"/api/cases/{case_id}", headers=res_headers).status_code, 403)

                    # Doctor forbidden from admin-only /api/auth/users; Admin succeeds
                    self.assertEqual(client.get("/api/auth/users", headers=doc_headers).status_code, 403)
                    login_adm = client.post(
                        "/api/auth/login",
                        json={"email": "admin@shouldertwin.org", "password": "AdminPass123!"},
                    )
                    adm_headers = {"Authorization": f"Bearer {login_adm.json()['token']}"}
                    self.assertEqual(client.get("/api/auth/users", headers=adm_headers).status_code, 200)

            # Exiting TestClient lifespan must have called close_storage()
            with self.assertRaises(RuntimeError):
                storage_module.get_case_store()
        finally:
            settings.DATABASE_PATH = orig_db_path
            settings.DATABASE_URL = orig_db_url
            settings.ENVIRONMENT = orig_env
            settings.ALLOW_DEV_SEEDING = orig_seed


if __name__ == "__main__":
    unittest.main()
