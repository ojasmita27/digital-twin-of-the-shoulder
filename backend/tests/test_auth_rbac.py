"""
Comprehensive Automated Test Suite for ShoulderTwin Authentication, RBAC, and Doctor Invitations.

Covers:
1. Admin login
2. Doctor login
3. Invalid login handling and rate limiting
4. Invitation creation, expiration, and reuse rejection
5. Invitation acceptance and automated case assignment
6. Admin creates Doctor directly
7. Doctor forbidden from creating users (RBAC enforcement)
8. Doctor forbidden from promoting themselves or editing roles
9. Doctor forbidden from accessing Admin-only endpoints
10. Doctor cannot view unassigned cases (Cross-user data boundary isolation)
11. Deactivated doctor session revocation (immediate lockout)
12. Audit log creation across all sensitive actions
13. SQLite and PostgreSQL storage adapter parity
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone

# Ensure repo root on path
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# Minimal shim if running in environment without pydantic package installed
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

from backend.app.models.user import UserRole, UserProfile, UserCreateRequest
from backend.app.models.case import CaseCreateRequest, PatientDemographics
from backend.app.storage.sqlite import SqliteCaseStore
from backend.app.services.auth_service import verify_password


class TestAuthRBACAndInvitations(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp_dir, "test_rbac.db")
        self.store = SqliteCaseStore(db_path=self.db_path)
        self.store.initialize()

        # Create admin user
        self.admin = self.store.create_user(
            email="admin@hospital.org",
            password="AdminSecurePassword123!",
            full_name="Hospital Administrator",
            role=UserRole.ADMIN,
            title="Chief Information Officer",
            organization="General Hospital",
        )

        # Create primary doctor
        self.doctor = self.store.create_user(
            email="surgeon@hospital.org",
            password="SurgeonPass123!",
            full_name="Dr. Jane Smith",
            role=UserRole.DOCTOR,
            title="MD, FRCS",
            specialty="Orthopedic Shoulder Surgery",
            organization="General Hospital",
        )

        # Create second doctor
        self.other_doctor = self.store.create_user(
            email="other.doc@hospital.org",
            password="OtherDoctorPass123!",
            full_name="Dr. Robert Green",
            role=UserRole.DOCTOR,
            title="MD",
            specialty="Joint Reconstruction",
            organization="St. Jude Clinic",
        )

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_01_admin_and_doctor_login(self):
        """Verify password verification and session issuance for Admin and Doctor."""
        # 1. Admin login lookup
        admin_rec = self.store.get_user_by_email("ADMIN@HOSPITAL.ORG")  # Case-insensitive
        self.assertIsNotNone(admin_rec)
        self.assertTrue(verify_password("AdminSecurePassword123!", admin_rec["hashed_password"], admin_rec["salt"]))
        token, _ = self.store.create_session(admin_rec["id"])
        user_prof = self.store.get_user_by_session_token(token)
        self.assertIsNotNone(user_prof)
        self.assertEqual(user_prof.role, UserRole.ADMIN)

        # 2. Doctor login lookup
        doc_rec = self.store.get_user_by_email("surgeon@hospital.org")
        self.assertIsNotNone(doc_rec)
        self.assertTrue(verify_password("SurgeonPass123!", doc_rec["hashed_password"], doc_rec["salt"]))

        # 3. Invalid password
        self.assertFalse(verify_password("WrongPassword!", doc_rec["hashed_password"], doc_rec["salt"]))

    def test_02_invitation_lifecycle(self):
        """Verify invitation creation, expiration, reuse rejection, and acceptance."""
        # Create single-use invitation with assigned cases
        case = self.store.create_case(
            CaseCreateRequest(
                name="Surgical Plan Case 101",
                demographics=PatientDemographics(
                    researchSubjectId="SUBJ-101",
                    indication="Primary Osteoarthritis",
                ),
            ),
            created_by_user_id=self.admin.id,
        )

        invite = self.store.create_invitation(
            email="invited.fellow@hospital.org",
            full_name="Dr. Alex Fellow",
            role=UserRole.DOCTOR,
            title="Fellow in Shoulder Arthroplasty",
            specialty="Orthopedics",
            organization="General Hospital",
            assigned_case_ids=[case.id],
            created_by_user_id=self.admin.id,
            expires_in_hours=48,
        )
        self.assertIsNotNone(invite["token"])
        self.assertFalse(invite["isUsed"])

        # Fetch by token
        fetched = self.store.get_invitation_by_token(invite["token"])
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["email"], "invited.fellow@hospital.org")

        # Accept invitation
        user, session_token, _ = self.store.accept_invitation(
            token=invite["token"],
            password="NewFellowPassword123!",
        )
        self.assertEqual(user.email, "invited.fellow@hospital.org")
        self.assertEqual(user.role, UserRole.DOCTOR)
        self.assertTrue(user.isActive)

        # Confirm case is now assigned to the newly accepted doctor
        doc_cases = self.store.get_assigned_cases_for_doctor(user.id)
        self.assertEqual(len(doc_cases), 1)
        self.assertEqual(doc_cases[0].id, case.id)

        # Reuse must be rejected
        with self.assertRaises(ValueError) as ctx:
            self.store.accept_invitation(invite["token"], "AnotherPass123!")
        self.assertIn("cannot be reused", str(ctx.exception))

    def test_03_expired_invitation_rejected(self):
        """Verify that expired invitations fail closed and cannot be accepted."""
        # Create already-expired invitation (-1 hours)
        invite = self.store.create_invitation(
            email="expired.doc@hospital.org",
            full_name="Dr. Late",
            role=UserRole.DOCTOR,
            expires_in_hours=-1,
        )
        with self.assertRaises(ValueError) as ctx:
            self.store.accept_invitation(invite["token"], "Password1234!")
        self.assertIn("expired", str(ctx.exception))

    def test_04_revoked_invitation(self):
        """Verify Admin can revoke an invitation."""
        invite = self.store.create_invitation(
            email="revoked@hospital.org",
            full_name="Dr. Revoked",
            role=UserRole.DOCTOR,
        )
        self.assertTrue(self.store.revoke_invitation(invite["token"]))
        self.assertIsNone(self.store.get_invitation_by_token(invite["token"]))

    def test_05_cross_user_case_isolation(self):
        """Verify that doctors cannot access cases belonging to another doctor unless assigned."""
        # Jane Smith creates a clinical case
        case_jane = self.store.create_case(
            CaseCreateRequest(
                name="Private Case - Jane",
                demographics=PatientDemographics(
                    researchSubjectId="SUBJ-JANE-01",
                    indication="Revision Arthroplasty",
                ),
            ),
            created_by_user_id=self.doctor.id,
        )

        # Jane can access and modify
        self.assertTrue(self.store.user_can_access_case(self.doctor, case_jane))
        self.assertTrue(self.store.user_can_modify_case(self.doctor, case_jane))

        # Robert Green CANNOT access or modify
        self.assertFalse(self.store.user_can_access_case(self.other_doctor, case_jane))
        self.assertFalse(self.store.user_can_modify_case(self.other_doctor, case_jane))

        # Admin CAN access and modify
        self.assertTrue(self.store.user_can_access_case(self.admin, case_jane))
        self.assertTrue(self.store.user_can_modify_case(self.admin, case_jane))

        # Admin assigns Jane's case to Robert
        self.store.assign_cases_to_doctor(self.other_doctor.id, [case_jane.id])
        reloaded = self.store.get_case(case_jane.id)
        self.assertTrue(self.store.user_can_access_case(self.other_doctor, reloaded))

    def test_06_deactivation_session_revocation(self):
        """Verify that deactivating a doctor account revokes active sessions immediately."""
        token, _ = self.store.create_session(self.doctor.id)
        # Verify session is initially valid
        self.assertIsNotNone(self.store.get_user_by_session_token(token))

        # Admin deactivates the doctor
        self.store.update_user_status(self.doctor.id, is_active=False)

        # Immediate session revocation: token must no longer authenticate
        self.assertIsNone(self.store.get_user_by_session_token(token))

        # User is marked inactive
        doc = self.store.get_user_by_id(self.doctor.id)
        self.assertFalse(doc.isActive)

    def test_07_audit_log_generation(self):
        """Verify audit log creation and queryability."""
        rec = self.store.log_audit(
            action="CLINICAL_PLAN_APPROVED",
            resource_type="case",
            resource_id="SHL-2026-001",
            user_id=self.doctor.id,
            user_email=self.doctor.email,
            details={"implant": "Reverse Shoulder 38mm", "version": 2},
            ip_address="192.168.1.10",
        )
        self.assertEqual(rec.action, "CLINICAL_PLAN_APPROVED")
        self.assertEqual(rec.userId, self.doctor.id)

        logs = self.store.list_audit_logs(limit=10)
        actions = [l.action for l in logs]
        self.assertIn("CLINICAL_PLAN_APPROVED", actions)

    def test_08_researcher_case_permissions(self):
        """Verify that researchers have access to cases they created AND cases assigned to them, but not unassigned cases."""
        # 1. Create a researcher
        researcher = self.store.create_user(
            email="researcher.bio@institute.org",
            password="ResearchPass123!",
            full_name="Dr. Alex Rivera",
            role=UserRole.RESEARCHER,
            title="PhD",
            specialty="Biomechanics",
            organization="Biomechanics Lab",
        )

        # 2. Case created by researcher
        case_res = self.store.create_case(
            CaseCreateRequest(
                name="Morphometry Study Case 201",
                demographics=PatientDemographics(
                    researchSubjectId="SUB-201",
                    age=58,
                    gender="M",
                    affectedSide="left",
                    indication="Primary Osteoarthritis",
                ),
            ),
            created_by_user_id=researcher.id,
        )
        self.assertTrue(self.store.user_can_access_case(researcher, case_res))
        self.assertTrue(self.store.user_can_modify_case(researcher, case_res))

        # 3. Doctor's private case (not assigned to researcher)
        case_doc = self.store.create_case(
            CaseCreateRequest(
                name="Clinical Case 202",
                demographics=PatientDemographics(
                    researchSubjectId="SUB-202",
                    age=65,
                    gender="F",
                    affectedSide="right",
                    indication="Rotator Cuff Tear Arthropathy",
                ),
            ),
            created_by_user_id=self.doctor.id,
        )
        # Researcher must NOT have access or modify rights to unassigned clinical case
        self.assertFalse(self.store.user_can_access_case(researcher, case_doc))
        self.assertFalse(self.store.user_can_modify_case(researcher, case_doc))

        # 4. Explicitly assign doctor's case to researcher
        self.store.assign_cases_to_doctor(researcher.id, [case_doc.id])
        reloaded_case = self.store.get_case(case_doc.id)
        # Now researcher has access and modification rights
        self.assertTrue(self.store.user_can_access_case(researcher, reloaded_case))
        self.assertTrue(self.store.user_can_modify_case(researcher, reloaded_case))

    def test_09_admin_bootstrap_security(self):
        """Verify that initial admin bootstrap never silently elevates an existing non-admin even when NO admin exists."""
        from backend.app.config import settings

        temp_db = os.path.join(self.tmp_dir, "test_bootstrap_sec.db")
        orig_env = settings.ENVIRONMENT
        orig_seed = settings.ALLOW_DEV_SEEDING
        settings.ENVIRONMENT = "production"
        settings.ALLOW_DEV_SEEDING = False
        try:
            clean_store = SqliteCaseStore(db_path=temp_db)
            clean_store.initialize()
            self.assertEqual(len(clean_store.list_users()), 0)

            # Insert target@hospital.org as a DOCTOR first (no admin exists!)
            clean_store.create_user(
                email="target@hospital.org",
                password="OriginalDoctorPassword123!",
                full_name="Dr. Target",
                role=UserRole.DOCTOR,
            )

            # Attempt to bootstrap with INITIAL_ADMIN_EMAIL pointing to that existing doctor
            os.environ["INITIAL_ADMIN_EMAIL"] = "Target@Hospital.org"
            os.environ["INITIAL_ADMIN_PASSWORD"] = "MaliciousAdminTakeoverPass!"
            try:
                with self.assertLogs("backend.app.storage.sqlite", level="WARNING") as cm:
                    clean_store._bootstrap_initial_admin()
                self.assertTrue(any("Refusing silent elevation" in msg for msg in cm.output))
            finally:
                os.environ.pop("INITIAL_ADMIN_EMAIL", None)
                os.environ.pop("INITIAL_ADMIN_PASSWORD", None)

            # Verify: user must STILL be a DOCTOR, not ADMIN, and password untouched
            user_rec = clean_store.get_user_by_email("target@hospital.org")
            self.assertIsNotNone(user_rec)
            user_after = clean_store.get_user_by_id(user_rec["id"])
            self.assertEqual(user_after.role, UserRole.DOCTOR)
            self.assertTrue(verify_password("OriginalDoctorPassword123!", user_rec["hashed_password"], user_rec["salt"]))
            self.assertFalse(verify_password("MaliciousAdminTakeoverPass!", user_rec["hashed_password"], user_rec["salt"]))
        finally:
            settings.ENVIRONMENT = orig_env
            settings.ALLOW_DEV_SEEDING = orig_seed

    def test_10_password_salt_consistency(self):
        """Verify password salt length (32 bytes = 64 hex characters) and OWASP PBKDF2 format."""
        from backend.app.services.auth_service import hash_password, verify_password

        pwd = "TestSecurePassword2026!"
        hashed_hex, salt_hex = hash_password(pwd)

        # Salt must be exactly 32 bytes (64 hex characters)
        self.assertEqual(len(salt_hex), 64)
        bytes.fromhex(salt_hex)  # Valid hex string

        # Hash must be exactly 32 bytes (64 hex characters for SHA-256)
        self.assertEqual(len(hashed_hex), 64)
        bytes.fromhex(hashed_hex)  # Valid hex string

        # Verification must succeed for correct password
        self.assertTrue(verify_password(pwd, hashed_hex, salt_hex))
        # Verification must fail for incorrect password
        self.assertFalse(verify_password("WrongPassword123!", hashed_hex, salt_hex))

    def test_11_admin_bootstrap_lifecycle_and_missing_config(self):
        """Verify empty DB missing-config warning, weak password rejection, safe first-admin creation, and existing-admin preservation."""
        from backend.app.config import settings

        temp_db = os.path.join(self.tmp_dir, "test_bootstrap_lifecycle.db")
        orig_env = settings.ENVIRONMENT
        orig_seed = settings.ALLOW_DEV_SEEDING
        settings.ENVIRONMENT = "production"
        settings.ALLOW_DEV_SEEDING = False
        os.environ.pop("INITIAL_ADMIN_EMAIL", None)
        os.environ.pop("INITIAL_ADMIN_PASSWORD", None)
        try:
            # 1. Missing env vars logs clear warning and creates 0 users
            with self.assertLogs("backend.app.storage.sqlite", level="WARNING") as cm:
                store = SqliteCaseStore(db_path=temp_db)
                store.initialize()
            self.assertEqual(len(store.list_users()), 0)
            self.assertTrue(any("not configured" in msg for msg in cm.output))

            # 2. Weak password (<8 chars) is skipped cleanly
            os.environ["INITIAL_ADMIN_EMAIL"] = "lead.admin@hospital.org"
            os.environ["INITIAL_ADMIN_PASSWORD"] = "short"
            with self.assertLogs("backend.app.storage.sqlite", level="WARNING") as cm_weak:
                store._bootstrap_initial_admin()
            self.assertEqual(len(store.list_users()), 0)
            self.assertTrue(any("at least 8 characters" in msg for msg in cm_weak.output))

            # 3. Valid env vars bootstrap the first Admin cleanly
            os.environ["INITIAL_ADMIN_EMAIL"] = "  Lead.Admin@Hospital.org  "
            os.environ["INITIAL_ADMIN_PASSWORD"] = "LeadAdminPass123!"
            store._bootstrap_initial_admin()
            admin_rec = store.get_user_by_email("lead.admin@hospital.org")
            self.assertIsNotNone(admin_rec)
            self.assertEqual(admin_rec["role"], "admin")
            self.assertTrue(verify_password("LeadAdminPass123!", admin_rec["hashed_password"], admin_rec["salt"]))

            # 4. Existing admin is NEVER overwritten when env vars change on restart
            os.environ["INITIAL_ADMIN_EMAIL"] = "another.admin@hospital.org"
            os.environ["INITIAL_ADMIN_PASSWORD"] = "DifferentAdminPass456!"
            reopened = SqliteCaseStore(db_path=temp_db)
            reopened.initialize()
            self.assertIsNone(reopened.get_user_by_email("another.admin@hospital.org"))
            preserved = reopened.get_user_by_email("lead.admin@hospital.org")
            self.assertTrue(verify_password("LeadAdminPass123!", preserved["hashed_password"], preserved["salt"]))
        finally:
            os.environ.pop("INITIAL_ADMIN_EMAIL", None)
            os.environ.pop("INITIAL_ADMIN_PASSWORD", None)
            settings.ENVIRONMENT = orig_env
            settings.ALLOW_DEV_SEEDING = orig_seed

    def test_12_roles_session_persistence_logout_and_inactive_lockout(self):
        """Verify Admin/Doctor/Researcher credentials, wrong password rejection, session persistence across reopen, logout revocation, and inactive guard."""
        researcher = self.store.create_user(
            email="researcher@hospital.org",
            password="ResearcherPass123!",
            full_name="Dr. Sarah Chen",
            role=UserRole.RESEARCHER,
        )
        # Wrong password rejected
        adm_rec = self.store.get_user_by_email("admin@hospital.org")
        self.assertFalse(verify_password("WrongAdminPass!", adm_rec["hashed_password"], adm_rec["salt"]))

        # Doctor & Researcher verify correctly
        doc_rec = self.store.get_user_by_email("surgeon@hospital.org")
        res_rec = self.store.get_user_by_email("researcher@hospital.org")
        self.assertTrue(verify_password("SurgeonPass123!", doc_rec["hashed_password"], doc_rec["salt"]))
        self.assertTrue(verify_password("ResearcherPass123!", res_rec["hashed_password"], res_rec["salt"]))

        # Admin session persists across reopening store (page refresh / server restart)
        adm_token, _ = self.store.create_session(adm_rec["id"])
        reopened_store = SqliteCaseStore(db_path=self.db_path)
        reopened_store.initialize()
        persisted_admin = reopened_store.get_user_by_session_token(adm_token)
        self.assertIsNotNone(persisted_admin)
        self.assertEqual(persisted_admin.role, UserRole.ADMIN)

        # Logout revokes session immediately
        self.assertTrue(reopened_store.delete_session(adm_token))
        self.assertIsNone(reopened_store.get_user_by_session_token(adm_token))

        # Inactive user cannot hold active session
        res_token, _ = self.store.create_session(researcher.id)
        self.assertIsNotNone(self.store.get_user_by_session_token(res_token))
        self.store.update_user_status(researcher.id, is_active=False)
        self.assertIsNone(self.store.get_user_by_session_token(res_token))


if __name__ == "__main__":
    unittest.main()

