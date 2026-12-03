"""P0 stabilization regression tests covering pdf_service, imaging UserProfile access,
requirements coverage, and frontend dialog/date guards.

Pure-Python checks run under both stdlib `unittest` and `pytest`; full FastAPI
endpoint tests execute automatically when `fastapi` + `pydantic` are installed.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from backend.app.services.pdf_service import _build_report_lines, generate_case_pdf_bytes

try:
    from fastapi.testclient import TestClient  # type: ignore
    import pydantic  # noqa: F401

    HAS_FASTAPI = True
except ImportError:
    TestClient = None  # type: ignore
    HAS_FASTAPI = False


class TestPdfServiceMeasurementsRegression(unittest.TestCase):
    """Regression coverage for dict vs list measurements in pdf_service.py."""

    def test_pdf_handles_dict_morphometric_and_manual_measurements(self):
        case_data = {
            "id": "SHL-2026-PDFDICT",
            "name": "Dict Measurements Subject",
            "demographics": {
                "researchSubjectId": "SUBJ-PDF-01",
                "affectedSide": "right",
                "indication": "Primary Osteoarthritis",
            },
            "measurements": {
                "glenoidVersionDeg": -7.5,
                "walchClassification": "B2",
                "manualMeasurements": [
                    {
                        "id": "m-1",
                        "type": "point_to_point",
                        "label": "Glenoid AP Width",
                        "displayDistance": 26.42,
                        "displayUnit": "mm",
                    },
                    {
                        "id": "m-2",
                        "type": "angle",
                        "label": "Beta Inclination",
                        "angleDegrees": 78.15,
                    },
                ],
            },
            "planningMeasurements": [
                {
                    "id": "pm-1",
                    "type": "point_to_point",
                    "label": "Peg Clearance",
                    "rawDistance": 4.25,
                    "displayUnit": "mm",
                }
            ],
        }

        lines = _build_report_lines(case_data, user_role="doctor")
        joined = "\n".join(lines)
        self.assertIn("Glenoid Version: -7.5 deg", joined)
        self.assertIn("Walch Classification: B2", joined)
        self.assertIn("Glenoid AP Width: 26.42 mm", joined)
        self.assertIn("Beta Inclination: 78.15 deg", joined)
        self.assertIn("Peg Clearance: 4.25 mm", joined)

        pdf_bytes = generate_case_pdf_bytes(case_data, user_role="doctor")
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertGreater(len(pdf_bytes), 200)

    def test_pdf_handles_legacy_list_measurements_and_researcher_redaction(self):
        case_data = {
            "id": "SHL-2026-PDFLIST",
            "name": "List Measurements Subject",
            "demographics": {"researchSubjectId": "SUBJ-SECRET-99", "affectedSide": "left"},
            "measurements": [
                {"name": "Humeral Head Diameter", "value": 44.0, "unit": "mm"},
            ],
        }
        lines = _build_report_lines(case_data, user_role="researcher")
        joined = "\n".join(lines)
        self.assertNotIn("SUBJ-SECRET-99", joined)
        self.assertIn("Humeral Head Diameter: 44.0 mm", joined)

        pdf_bytes = generate_case_pdf_bytes(case_data, user_role="researcher")
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))


class TestStaticAndPackagingRegressions(unittest.TestCase):
    """Static guards ensuring P0 regressions do not recur."""

    def test_no_user_dict_get_in_routers(self):
        routers_dir = os.path.join(_REPO_ROOT, "backend/app/routers")
        for fname in sorted(os.listdir(routers_dir)):
            if not fname.endswith(".py"):
                continue
            with open(os.path.join(routers_dir, fname), "r", encoding="utf-8") as f:
                content = f.read()
            self.assertNotRegex(
                content,
                r"\buser\.get\(",
                msg=f"Router {fname} must access UserProfile attributes rather than calling user.get()",
            )

    def test_requirements_include_scipy_and_reportlab(self):
        req_path = os.path.join(_REPO_ROOT, "backend/requirements.txt")
        with open(req_path, "r", encoding="utf-8") as f:
            lines = [line.strip().lower() for line in f if line.strip() and not line.strip().startswith("#")]
        self.assertTrue(any(line.startswith("scipy") for line in lines), "scipy must be listed in backend/requirements.txt")
        self.assertTrue(any(line.startswith("reportlab") for line in lines), "reportlab must be listed in backend/requirements.txt")

    def test_frontend_views_free_of_stale_date_and_browser_dialogs(self):
        overview_path = os.path.join(_REPO_ROOT, "src/components/views/OverviewView.tsx")
        with open(overview_path, "r", encoding="utf-8") as f:
            overview_src = f.read()
        summary_section = overview_src.split("2. ACTIVE CASE SUMMARY BAR")[1].split("3. CLINICAL WORKFLOW")[0]
        self.assertNotIn("12 Jan 2026", summary_section)

        for rel in ("src/components/views/ImplantPlanningView.tsx", "src/components/views/AdminView.tsx"):
            with open(os.path.join(_REPO_ROOT, rel), "r", encoding="utf-8") as f:
                src = f.read()
            self.assertIsNone(re.search(r"window\.(prompt|confirm|alert)\(", src), f"{rel} must not use browser-blocking dialogs")


class TestImagingRouterUserProfileAndPdfEndpoints(unittest.TestCase):
    """Full FastAPI regression tests for UserProfile access on /versions and /report/pdf."""

    def test_versions_and_pdf_report_with_user_profile(self):
        if not HAS_FASTAPI:
            self.skipTest("fastapi/pydantic not installed in this Python environment")

        import backend.app.main as main_module
        import backend.app.storage as storage_module
        from backend.app.config import settings

        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            temp_db_path = tf.name

        orig_db_path = settings.DATABASE_PATH
        orig_db_url = settings.DATABASE_URL
        orig_env = settings.ENVIRONMENT
        orig_seed = settings.ALLOW_DEV_SEEDING

        settings.DATABASE_PATH = temp_db_path
        settings.DATABASE_URL = ""
        settings.ENVIRONMENT = "development"
        settings.ALLOW_DEV_SEEDING = True

        try:
            with TestClient(main_module.app) as client:
                login_res = client.post(
                    "/api/auth/login",
                    json={"email": "doctor@shouldertwin.org", "password": "DoctorPass123!"},
                )
                self.assertEqual(login_res.status_code, 200)
                headers = {"Authorization": f"Bearer {login_res.json()['token']}"}

                create_res = client.post(
                    "/api/cases",
                    json={
                        "name": "P0 Version & PDF Subject",
                        "demographics": {"researchSubjectId": "SUBJ-P0-VER", "affectedSide": "right"},
                    },
                    headers=headers,
                )
                self.assertEqual(create_res.status_code, 201)
                case_id = create_res.json()["id"]

                # Persist dict measurements directly via store to exercise dict snapshot + PDF generation
                store = storage_module.get_case_store()
                store.update_case(
                    case_id,
                    {
                        "measurements": {
                            "glenoidVersionDeg": -4.0,
                            "manualMeasurements": [
                                {"id": "m1", "label": "Depth", "displayDistance": 18.5, "displayUnit": "mm"}
                            ],
                        }
                    },
                )

                v1_res = client.post(
                    f"/api/cases/{case_id}/versions",
                    json={"changeDescription": "Initial snapshot"},
                    headers=headers,
                )
                self.assertEqual(v1_res.status_code, 201, v1_res.text)
                self.assertEqual(v1_res.json()["userEmail"], "doctor@shouldertwin.org")

                restore_res = client.post(f"/api/cases/{case_id}/versions/1/restore", headers=headers)
                self.assertEqual(restore_res.status_code, 200, restore_res.text)
                self.assertEqual(restore_res.json()["status"], "restored")

                pdf_res = client.get(f"/api/cases/{case_id}/report/pdf", headers=headers)
                self.assertEqual(pdf_res.status_code, 200, pdf_res.text)
                self.assertEqual(pdf_res.headers["content-type"], "application/pdf")
                self.assertTrue(pdf_res.content.startswith(b"%PDF-"))
        finally:
            settings.DATABASE_PATH = orig_db_path
            settings.DATABASE_URL = orig_db_url
            settings.ENVIRONMENT = orig_env
            settings.ALLOW_DEV_SEEDING = orig_seed
            storage_module.close_storage()
            for path in (temp_db_path, f"{temp_db_path}.migration.lock"):
                if os.path.exists(path):
                    os.remove(path)


if __name__ == "__main__":
    unittest.main()
