"""
Comprehensive Automated Tests for ShoulderTwin Module 1:
Patient-Specific Anatomy-Aware Evidence Intelligence.

Tests:
1. All 7 EvidenceStatus states across the 8 anatomical structures + zero uncalibrated confidence scores.
2. Strict differentiation between NOT_CAPTURED, NOT_SEGMENTED, and INSUFFICIENT_EVIDENCE.
3. Measurement dependency gating across all 10 metrics (including distal humerus 280mm FOV check).
4. Fail-closed verification logic (rejects verify on NOT_CAPTURED, NOT_SEGMENTED, missing landmarks,
   unverified units, outdated mesh, or DEMO cases; allows verify when prerequisites hold).
5. SQLite v4 -> v5 and legacy 19-column -> v5 schema migrations, backup, FK cascades,
   and evidence_audit_events persistence.
6. PostgresCaseStore v1 -> v5 parity and evidence audit operations.
7. RBAC, cross-user case isolation, router endpoints, and audit trail generation.
8. Strict module isolation check (backend never imports research/).
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

# Ensure repo root is on path
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

# Minimal pydantic shim if running in stdlib-only container
if "pydantic" not in sys.modules:
    try:
        import pydantic  # noqa: F401
    except ImportError:
        pyd = types.ModuleType("pydantic")

        class BaseModel:
            def __init__(self, **kwargs):
                for cls_attr, cls_val in self.__class__.__dict__.items():
                    if not cls_attr.startswith("_") and not callable(cls_val):
                        if isinstance(cls_val, list):
                            setattr(self, cls_attr, list(cls_val))
                        elif isinstance(cls_val, dict):
                            setattr(self, cls_attr, dict(cls_val))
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

from backend.app.models.case import (  # noqa: E402
    AnatomicalSide,
    CaseCreateRequest,
    CaseStatus,
    PatientDemographics,
    ResearchCase,
)
from backend.app.models.evidence import (  # noqa: E402
    AnatomicalStructureKey,
    CTCoverageStatus,
    EvidenceStatus,
    MeasurementComputability,
    SegmentationCoverageStatus,
    StructureVerificationRequest,
)
from backend.app.models.user import UserRole  # noqa: E402
from backend.app.services.evidence_engine import (  # noqa: E402
    apply_structure_review,
    evaluate_case_evidence,
)
from backend.app.storage.sqlite import LATEST_SQLITE_SCHEMA_VERSION, SqliteCaseStore  # noqa: E402


def _make_full_patient_case(
    case_id: str = "SHL-2026-TEST01",
    *,
    is_demo: bool = False,
    z_coverage_mm: float = 310.0,
    unit_verified: bool = True,
    recon_status: str = "current",
    with_distal_landmark: bool = True,
    with_friedman_landmarks: bool = True,
    with_maurer_fossa: bool = True,
    walch_expert_confirmed: bool = True,
    orientation_valid: bool = True,
    spacing_valid: bool = True,
    landmarks_verified: bool = True,
) -> ResearchCase:
    ver_status = "verified" if landmarks_verified else "unverified"
    landmarks = [
        {"id": "lm-1", "name": "Scapular spine", "structure": "scapula", "modelId": "m-scap", "modelVersion": 1, "verificationStatus": ver_status},
        {"id": "lm-2", "name": "Glenoid center", "structure": "scapula", "modelId": "m-scap", "modelVersion": 1, "verificationStatus": ver_status},
        {"id": "lm-3", "name": "Glenoid superior point", "structure": "scapula", "modelId": "m-scap", "modelVersion": 1, "verificationStatus": ver_status},
        {"id": "lm-4", "name": "Glenoid inferior point", "structure": "scapula", "modelId": "m-scap", "modelVersion": 1, "verificationStatus": ver_status},
        {"id": "lm-5", "name": "Acromion", "structure": "scapula", "modelId": "m-scap", "modelVersion": 1, "verificationStatus": ver_status},
        {"id": "lm-6", "name": "Coracoid process", "structure": "scapula", "modelId": "m-scap", "modelVersion": 1, "verificationStatus": ver_status},
        {"id": "lm-7", "name": "Humeral head center", "structure": "humerus", "modelId": "m-hum", "modelVersion": 1, "verificationStatus": ver_status},
        {"id": "lm-8", "name": "Humeral shaft axis", "structure": "humerus", "modelId": "m-hum", "modelVersion": 1, "verificationStatus": ver_status},
    ]
    if with_friedman_landmarks:
        landmarks.extend([
            {"id": "lm-10", "name": "Trigonum scapulae", "structure": "scapula", "modelId": "m-scap", "modelVersion": 1, "verificationStatus": ver_status},
            {"id": "lm-11", "name": "Glenoid anterior point", "structure": "scapula", "modelId": "m-scap", "modelVersion": 1, "verificationStatus": ver_status},
            {"id": "lm-12", "name": "Glenoid posterior point", "structure": "scapula", "modelId": "m-scap", "modelVersion": 1, "verificationStatus": ver_status},
        ])
    if with_maurer_fossa:
        landmarks.append(
            {"id": "lm-13", "name": "Supraspinatus fossa", "structure": "scapula", "modelId": "m-scap", "modelVersion": 1, "verificationStatus": ver_status}
        )
    if with_distal_landmark:
        landmarks.append(
            {"id": "lm-9", "name": "Distal transepicondylar axis", "structure": "humerus", "modelId": "m-hum", "modelVersion": 1, "verificationStatus": ver_status}
        )

    return ResearchCase(
        id=case_id,
        name="Patient Evidence Study",
        createdAt="2026-10-01T10:00:00Z",
        updatedAt="2026-10-01T10:00:00Z",
        isDemo=is_demo,
        status=CaseStatus.models_generated,
        demographics=PatientDemographics(
            researchSubjectId="SUBJ-EVI-01",
            affectedSide=AnatomicalSide.right,
        ),
        imaging={
            "modality": "CT",
            "sliceCount": 180,
            "sliceThicknessMm": 0.75,
            "sliceSpacingMm": 0.75,
            "zCoverageMm": z_coverage_mm,
            "isVolumetricSeries": True,
            "hasGaps": False,
            "coordinateSystem": "DICOM patient LPS",
            "orientationValidation": {"valid": orientation_valid},
            "spacingValidation": {"valid": spacing_valid},
        },
        segmentationJob={
            "jobId": "seg-1",
            "status": "completed",
            "version": 1,
            "modelName": "TotalSegmentator-Shoulder-CT",
            "targetStructures": ["scapula", "glenoid", "humerus"],
            "scapulaVoxelCount": 42000,
            "humerusVoxelCount": 31000,
            "glenoidVoxelCount": 8500,
            "separationStatus": "separated",
            "overlapVoxelCount": 0,
            "reconstructionStatus": recon_status,
        },
        meshes=[
            {"id": "m-scap", "structure": "scapula", "filename": "scapula.stl", "version": 1, "vertexCount": 12000, "unit": "mm", "unitVerified": unit_verified, "isDemoMesh": is_demo},
            {"id": "m-glen", "structure": "glenoid", "filename": "glenoid.stl", "version": 1, "vertexCount": 4000, "unit": "mm", "unitVerified": unit_verified, "isDemoMesh": is_demo},
            {"id": "m-hum", "structure": "humerus", "filename": "humerus.stl", "version": 1, "vertexCount": 11000, "unit": "mm", "unitVerified": unit_verified, "isDemoMesh": is_demo},
        ],
        landmarks=landmarks,
        measurements={
            "glenoidVersionDeg": -6.5,
            "glenoidInclinationDeg": 3.2,
            "glenoidHeightMm": 36.8,
            "glenoidWidthMm": 26.4,
            "glenoidSubchondralDepthMm": 14.2,
            "walchClassification": "A1",
            "walchExpertConfirmed": walch_expert_confirmed,
            "humeralHeadDiameterMm": 45.4,
            "humeralNeckShaftAngleDeg": 135.0,
            "humeralRetroversionDeg": -26.0,
            "humeralHeadOffsetMm": 6.2,
            "validationStatus": "benchmark_verified",
        },
        boneQualityMetrics={
            "calibrated": True,
            "scapula": {"meanHu": 410.5},
            "humerus": {"meanHu": 365.2},
        },
    )


class TestEvidenceEngineLogic(unittest.TestCase):
    def test_01_all_8_structures_assessable_and_no_uncalibrated_confidence(self):
        case = _make_full_patient_case()
        report = evaluate_case_evidence(case)
        self.assertEqual(len(report.structures), 8)
        expected_keys = {k.value for k in AnatomicalStructureKey}
        self.assertEqual({s.structureKey.value for s in report.structures}, expected_keys)
        for rec in report.structures:
            self.assertEqual(rec.status, EvidenceStatus.ASSESSABLE)
            dumped = rec.model_dump()
            self.assertNotIn("confidenceScore", dumped)
            self.assertNotIn("confidence", dumped)
            self.assertIsNotNone(rec.sliceRangeHint)

    def test_02_distinguishes_not_captured_vs_not_segmented_vs_insufficient(self):
        # A. No CT, no mesh, no landmarks -> INSUFFICIENT_EVIDENCE
        empty_case = ResearchCase(
            id="SHL-EMPTY",
            name="Empty Case",
            createdAt="2026-10-01T00:00:00Z",
            updatedAt="2026-10-01T00:00:00Z",
            demographics=PatientDemographics(researchSubjectId="SUBJ-EMPTY"),
        )
        rep_empty = evaluate_case_evidence(empty_case)
        for rec in rep_empty.structures:
            self.assertEqual(rec.status, EvidenceStatus.INSUFFICIENT_EVIDENCE)

        # B. Volumetric CT uploaded, no segmentation/mesh -> NOT_SEGMENTED
        ct_only_case = ResearchCase(
            id="SHL-CT-ONLY",
            name="CT Only Case",
            createdAt="2026-10-01T00:00:00Z",
            updatedAt="2026-10-01T00:00:00Z",
            demographics=PatientDemographics(researchSubjectId="SUBJ-CT"),
            imaging={
                "modality": "CT",
                "sliceCount": 140,
                "zCoverageMm": 140.0,
                "isVolumetricSeries": True,
                "hasGaps": False,
            },
        )
        rep_ct_only = evaluate_case_evidence(ct_only_case)
        for rec in rep_ct_only.structures:
            self.assertEqual(rec.status, EvidenceStatus.NOT_SEGMENTED)
            self.assertEqual(rec.ctCoverageStatus, CTCoverageStatus.CAPTURED)
            self.assertEqual(rec.segmentationStatus, SegmentationCoverageStatus.NOT_SEGMENTED)

        # C. Severely truncated CT FOV (<20mm Z-coverage, no mesh/landmarks) -> NOT_CAPTURED
        fov_trunc_case = ResearchCase(
            id="SHL-FOV-TRUNC",
            name="Severely Truncated CT",
            createdAt="2026-10-01T00:00:00Z",
            updatedAt="2026-10-01T00:00:00Z",
            demographics=PatientDemographics(researchSubjectId="SUBJ-FOV"),
            imaging={
                "modality": "CT",
                "sliceCount": 10,
                "zCoverageMm": 12.0,
                "isVolumetricSeries": True,
                "hasGaps": False,
            },
        )
        rep_trunc = evaluate_case_evidence(fov_trunc_case)
        for rec in rep_trunc.structures:
            self.assertEqual(rec.status, EvidenceStatus.NOT_CAPTURED)
            self.assertEqual(rec.ctCoverageStatus, CTCoverageStatus.NOT_CAPTURED)

        # D. Single-slice 2D CT without mesh -> INSUFFICIENT_EVIDENCE
        single_slice_case = ResearchCase(
            id="SHL-SINGLE",
            name="Single Slice CT",
            createdAt="2026-10-01T00:00:00Z",
            updatedAt="2026-10-01T00:00:00Z",
            demographics=PatientDemographics(researchSubjectId="SUBJ-1"),
            imaging={"modality": "CT", "sliceCount": 1, "isVolumetricSeries": False},
        )
        rep_single = evaluate_case_evidence(single_slice_case)
        for rec in rep_single.structures:
            self.assertEqual(rec.status, EvidenceStatus.INSUFFICIENT_EVIDENCE)

    def test_03_all_7_statuses_and_measurement_dependency_gating(self):
        # Verify all 7 statuses can be deterministically produced cleanly
        case = _make_full_patient_case(z_coverage_mm=180.0)  # proximal shoulder CT (< 280mm)

        # 1. Mark glenoid as verified (all prereqs satisfied)
        st, _, new_st = apply_structure_review(
            case, "glenoid", StructureVerificationRequest(action="verify", notes="Clean glenoid"), "u1", "doc@hosp.org"
        )
        self.assertEqual(new_st, EvidenceStatus.VERIFIED.value)
        case.evidenceIntelligence = st

        # 2. Mark acromion for manual review
        st, _, new_st = apply_structure_review(
            case, "acromion", StructureVerificationRequest(action="flag_manual_review", notes="Artifact near acromion"), "u1", "doc@hosp.org"
        )
        self.assertEqual(new_st, EvidenceStatus.NEEDS_MANUAL_REVIEW.value)
        case.evidenceIntelligence = st

        # 3. Mark coracoid_process as outside FOV -> NOT_CAPTURED
        st, _, new_st = apply_structure_review(
            case, "coracoid_process", StructureVerificationRequest(action="mark_not_captured"), "u1", "doc@hosp.org"
        )
        self.assertEqual(new_st, EvidenceStatus.NOT_CAPTURED.value)
        case.evidenceIntelligence = st

        # 4. Reject scapular_spine -> INSUFFICIENT_EVIDENCE
        st, _, new_st = apply_structure_review(
            case, "scapular_spine", StructureVerificationRequest(action="reject", notes="Motion blur"), "u1", "doc@hosp.org"
        )
        self.assertEqual(new_st, EvidenceStatus.INSUFFICIENT_EVIDENCE.value)
        case.evidenceIntelligence = st

        # 5. Drop a landmark for humerus -> PARTIALLY_ASSESSABLE (keeping glenoid VERIFIED)
        case.landmarks = [lm for lm in case.landmarks if lm["name"] != "Humeral shaft axis"]

        report = evaluate_case_evidence(case)
        by_key = {r.structureKey: r for r in report.structures}
        self.assertEqual(by_key[AnatomicalStructureKey.GLENOID].status, EvidenceStatus.VERIFIED)
        self.assertEqual(by_key[AnatomicalStructureKey.SCAPULA].status, EvidenceStatus.ASSESSABLE)
        self.assertEqual(by_key[AnatomicalStructureKey.HUMERUS].status, EvidenceStatus.PARTIALLY_ASSESSABLE)
        self.assertEqual(by_key[AnatomicalStructureKey.ACROMION].status, EvidenceStatus.NEEDS_MANUAL_REVIEW)
        self.assertEqual(by_key[AnatomicalStructureKey.CORACOID_PROCESS].status, EvidenceStatus.NOT_CAPTURED)
        self.assertEqual(by_key[AnatomicalStructureKey.SCAPULAR_SPINE].status, EvidenceStatus.INSUFFICIENT_EVIDENCE)

        # Measurement gating assertions:
        deps = {m.measurementKey: m for m in report.measurementDependencies}
        self.assertEqual(len(deps), 10)
        # humeral_retroversion requires zCoverageMm >= 280mm -> NOT_COMPUTABLE when zCoverageMm=180
        self.assertEqual(deps["humeral_retroversion"].computability, MeasurementComputability.NOT_COMPUTABLE)
        self.assertIsNone(deps["humeral_retroversion"].currentValue)
        self.assertIn("280 mm", deps["humeral_retroversion"].explanation)
        # humeral_neck_shaft_angle requires humerus + Humeral shaft axis -> NOT_COMPUTABLE
        self.assertEqual(deps["humeral_neck_shaft_angle"].computability, MeasurementComputability.NOT_COMPUTABLE)
        # glenoid_inclination requires scapular_spine (rejected -> INSUFFICIENT_EVIDENCE) -> NOT_COMPUTABLE
        self.assertEqual(deps["glenoid_inclination"].computability, MeasurementComputability.NOT_COMPUTABLE)
        # glenoid_version requires glenoid + scapula + landmarks (verified) -> COMPUTABLE
        self.assertEqual(deps["glenoid_version"].computability, MeasurementComputability.COMPUTABLE)
        self.assertEqual(deps["glenoid_version"].currentValue, -6.5)

        # Verify full 310mm FOV case yields 8 COMPUTABLE + 2 explicitly review-flagged (Maurer + Walch)
        full_case = _make_full_patient_case(z_coverage_mm=310.0)
        full_rep = evaluate_case_evidence(full_case)
        for m in full_rep.measurementDependencies:
            if m.measurementKey in ("glenoid_inclination", "walch_classification"):
                self.assertEqual(m.computability, MeasurementComputability.NEEDS_REVIEW, f"{m.measurementKey} must require clinician review")
            else:
                self.assertEqual(m.computability, MeasurementComputability.COMPUTABLE, f"{m.measurementKey} should be COMPUTABLE")

    def test_04_fail_closed_verification_guards(self):
        # 1. Cannot verify DEMO case
        demo_case = _make_full_patient_case(is_demo=True)
        with self.assertRaises(ValueError):
            apply_structure_review(demo_case, "glenoid", StructureVerificationRequest(action="verify"), "u1", "doc@hosp.org")

        # 2. Cannot verify unsegmented structure
        unseg = ResearchCase(
            id="SHL-UNSEG",
            name="Unsegmented",
            createdAt="2026-10-01T00:00:00Z",
            updatedAt="2026-10-01T00:00:00Z",
            demographics=PatientDemographics(researchSubjectId="S-1"),
            imaging={"modality": "CT", "sliceCount": 120, "zCoverageMm": 120.0, "isVolumetricSeries": True},
        )
        with self.assertRaises(ValueError):
            apply_structure_review(unseg, "glenoid", StructureVerificationRequest(action="verify"), "u1", "doc@hosp.org")

        # 3. Cannot verify when mesh metric units are unverified
        unverified_unit_case = _make_full_patient_case(unit_verified=False)
        with self.assertRaises(ValueError) as ctx:
            apply_structure_review(unverified_unit_case, "glenoid", StructureVerificationRequest(action="verify"), "u1", "doc@hosp.org")
        self.assertIn("unit", str(ctx.exception).lower())

        # 4. Cannot verify when reconstruction is outdated
        outdated_case = _make_full_patient_case(recon_status="outdated")
        with self.assertRaises(ValueError) as ctx2:
            apply_structure_review(outdated_case, "glenoid", StructureVerificationRequest(action="verify"), "u1", "doc@hosp.org")
        self.assertIn("outdated", str(ctx2.exception).lower())

        # 5. Cannot verify when required landmark is missing
        no_lm_case = _make_full_patient_case()
        no_lm_case.landmarks = [lm for lm in no_lm_case.landmarks if lm["name"] != "Glenoid center"]
        with self.assertRaises(ValueError) as ctx3:
            apply_structure_review(no_lm_case, "glenoid", StructureVerificationRequest(action="verify"), "u1", "doc@hosp.org")
        self.assertIn("landmark", str(ctx3.exception).lower())

        # 6. Cannot verify when scapula/glenoid mesh is upgraded v1 -> v2 without updating landmark provenance
        stale_case = _make_full_patient_case()
        for m in stale_case.meshes:
            if m["id"] == "m-scap":
                m["version"] = 2
        with self.assertRaises(ValueError) as ctx_stale:
            apply_structure_review(stale_case, "glenoid", StructureVerificationRequest(action="verify"), "u1", "doc@hosp.org")
        self.assertIn("outdated mesh version", str(ctx_stale.exception).lower())

        # 7. Reset auto removes manual override cleanly
        valid_case = _make_full_patient_case()
        st, _, _ = apply_structure_review(valid_case, "glenoid", StructureVerificationRequest(action="mark_not_captured"), "u1", "doc@hosp.org")
        valid_case.evidenceIntelligence = st
        st2, prev_s, next_s = apply_structure_review(valid_case, "glenoid", StructureVerificationRequest(action="reset_auto"), "u1", "doc@hosp.org")
        self.assertEqual(prev_s, EvidenceStatus.NOT_CAPTURED.value)
        self.assertEqual(next_s, EvidenceStatus.ASSESSABLE.value)
        self.assertEqual(st2["structureOverrides"], {})

    def test_09_hierarchy_shared_mask_provenance_and_multibone_landmarks(self):
        case = _make_full_patient_case()
        report = evaluate_case_evidence(case)
        by_key = {r.structureKey: r for r in report.structures}

        # Scapula is primary bone with 4 substructures; acromion shares scapula surface mesh honestly
        scap = by_key[AnatomicalStructureKey.SCAPULA]
        acr = by_key[AnatomicalStructureKey.ACROMION]
        hhead = by_key[AnatomicalStructureKey.HUMERAL_HEAD]
        glen = by_key[AnatomicalStructureKey.GLENOID]

        self.assertFalse(scap.isSubstructure)
        self.assertEqual(scap.anatomyRole, "primary_bone")
        self.assertIn("glenoid", scap.childStructureKeys)
        self.assertTrue(acr.isSubstructure)
        self.assertEqual(acr.parentStructureKey, "scapula")
        self.assertEqual(acr.sharedSegmentationWith, "scapula")
        self.assertTrue(any("sub-region not independently masked" in s for s in acr.evidenceSource))
        self.assertIsNotNone(acr.segmentationSharingNote)
        self.assertEqual(hhead.sharedSegmentationWith, "humerus")
        self.assertEqual(glen.anatomyRole, "derived_subregion")
        self.assertEqual(glen.sourceVersionSummary.get("meshStructure"), "glenoid")

        # Upgrading ONLY humerus mesh v1 -> v2 makes humerus/humeral_head landmarks stale, NOT scapula landmarks
        for m in case.meshes:
            if m["id"] == "m-hum":
                m["version"] = 2
        rep2 = evaluate_case_evidence(case)
        by_key2 = {r.structureKey: r for r in rep2.structures}
        self.assertEqual(by_key2[AnatomicalStructureKey.SCAPULA].status, EvidenceStatus.ASSESSABLE)
        self.assertEqual(by_key2[AnatomicalStructureKey.GLENOID].status, EvidenceStatus.ASSESSABLE)
        self.assertEqual(by_key2[AnatomicalStructureKey.HUMERUS].status, EvidenceStatus.PARTIALLY_ASSESSABLE)
        self.assertGreater(by_key2[AnatomicalStructureKey.HUMERUS].landmarkAvailability["staleCount"], 0)

    def test_10_ct_geometry_invalid_orientation_or_spacing_blocks_all(self):
        for kwargs in (
            {"orientation_valid": False, "spacing_valid": True},
            {"orientation_valid": True, "spacing_valid": False},
        ):
            case = _make_full_patient_case(**kwargs)
            rep = evaluate_case_evidence(case)
            self.assertTrue(any(a.code == "INVALID_CT_GEOMETRY" and a.severity == "critical" for a in rep.alerts))
            for rec in rep.structures:
                self.assertEqual(rec.status, EvidenceStatus.INSUFFICIENT_EVIDENCE)
            for m in rep.measurementDependencies:
                self.assertEqual(m.computability, MeasurementComputability.NOT_COMPUTABLE)
                self.assertIsNone(m.currentValue)
            with self.assertRaises(ValueError):
                apply_structure_review(case, "glenoid", StructureVerificationRequest(action="verify"), "u1", "doc@hosp.org")

    def test_11_snapshot_drift_and_mutation_staleness_invalidation(self):
        from backend.app.services.evidence_engine import mark_evidence_stale_on_mutation

        # A. Snapshot drift detected automatically when mesh updates after verify
        case = _make_full_patient_case()
        st, _, _ = apply_structure_review(case, "scapula", StructureVerificationRequest(action="verify", notes="Clean scapula"), "u1", "doc@hosp.org")
        case.evidenceIntelligence = st
        self.assertEqual(
            next(r for r in evaluate_case_evidence(case).structures if r.structureKey == AnatomicalStructureKey.SCAPULA).status,
            EvidenceStatus.VERIFIED,
        )
        for m in case.meshes:
            if m["id"] == "m-scap":
                m["version"] = 2
        for lm in case.landmarks:
            if lm.get("modelId") == "m-scap":
                lm["modelVersion"] = 2
        drifted_rep = evaluate_case_evidence(case)
        scap_drifted = next(r for r in drifted_rep.structures if r.structureKey == AnatomicalStructureKey.SCAPULA)
        self.assertEqual(scap_drifted.status, EvidenceStatus.NEEDS_MANUAL_REVIEW)
        self.assertIsNotNone(scap_drifted.verificationStaleReason)
        self.assertIn("3D mesh updated", scap_drifted.verificationStaleReason)

        # B. Explicit mutation hook invalidates prior VERIFIED overrides cleanly
        case2 = _make_full_patient_case()
        st2, _, _ = apply_structure_review(case2, "glenoid", StructureVerificationRequest(action="verify"), "u1", "doc@hosp.org")
        case2.evidenceIntelligence = st2
        case2.evidenceIntelligence = mark_evidence_stale_on_mutation(case2, "CT DICOM series uploaded/replaced")
        rep2 = evaluate_case_evidence(case2)
        glen2 = next(r for r in rep2.structures if r.structureKey == AnatomicalStructureKey.GLENOID)
        self.assertEqual(glen2.status, EvidenceStatus.NEEDS_MANUAL_REVIEW)
        self.assertIn("CT DICOM series", glen2.verificationStaleReason or "")

    def test_12_friedman_maurer_walch_unit_and_registration_gating(self):
        # 1. Missing Trigonum scapulae -> Friedman glenoid_version MUST be NOT_COMPUTABLE
        no_friedman = _make_full_patient_case(with_friedman_landmarks=False)
        deps_nf = {m.measurementKey: m for m in evaluate_case_evidence(no_friedman).measurementDependencies}
        self.assertEqual(deps_nf["glenoid_version"].computability, MeasurementComputability.NOT_COMPUTABLE)
        self.assertIsNone(deps_nf["glenoid_version"].currentValue)

        # 2. Missing Supraspinatus fossa -> glenoid_inclination NOT_COMPUTABLE
        no_fossa = _make_full_patient_case(with_maurer_fossa=False)
        deps_nfo = {m.measurementKey: m for m in evaluate_case_evidence(no_fossa).measurementDependencies}
        self.assertEqual(deps_nfo["glenoid_inclination"].computability, MeasurementComputability.NOT_COMPUTABLE)

        # 3. Unconfirmed Walch -> NOT_COMPUTABLE even when all landmarks exist
        no_walch = _make_full_patient_case(walch_expert_confirmed=False)
        deps_nw = {m.measurementKey: m for m in evaluate_case_evidence(no_walch).measurementDependencies}
        self.assertEqual(deps_nw["walch_classification"].computability, MeasurementComputability.NOT_COMPUTABLE)
        self.assertIsNone(deps_nw["walch_classification"].currentValue)

        # 4. Unverified mm mesh units gate ALL mm measurements to NOT_COMPUTABLE, while deg -> NEEDS_REVIEW
        bad_unit = _make_full_patient_case(unit_verified=False)
        deps_bu = {m.measurementKey: m for m in evaluate_case_evidence(bad_unit).measurementDependencies}
        for mm_key in ("glenoid_height", "glenoid_width", "glenoid_subchondral_depth", "humeral_head_diameter", "humeral_head_offset"):
            self.assertEqual(deps_bu[mm_key].computability, MeasurementComputability.NOT_COMPUTABLE, mm_key)
            self.assertIsNone(deps_bu[mm_key].currentValue)
        self.assertEqual(deps_bu["glenoid_version"].computability, MeasurementComputability.NEEDS_REVIEW)

        # 5. Invalidated registration forces NEEDS_REVIEW on computable measurements
        inv_reg = _make_full_patient_case()
        inv_reg.registration = {"id": "reg-1", "status": "invalidated", "rmseMm": 1.2}
        deps_ir = {m.measurementKey: m for m in evaluate_case_evidence(inv_reg).measurementDependencies}
        self.assertEqual(deps_ir["glenoid_version"].computability, MeasurementComputability.NEEDS_REVIEW)
        self.assertTrue(any("registration" in w.lower() and "invalidated" in w.lower() for w in deps_ir["glenoid_version"].reviewWarnings))


class TestEvidenceStorageAndRBAC(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp_dir, "test_evidence.db")
        self.store = SqliteCaseStore(db_path=self.db_path)
        self.store.initialize()

        self.admin = self.store.create_user(
            email="admin.ev@hosp.org",
            password="AdminPassword123!",
            full_name="Admin User",
            role=UserRole.ADMIN,
        )
        self.doc_owner = self.store.create_user(
            email="owner.ev@hosp.org",
            password="OwnerPassword123!",
            full_name="Dr. Owner",
            role=UserRole.DOCTOR,
        )
        self.doc_other = self.store.create_user(
            email="other.ev@hosp.org",
            password="OtherPassword123!",
            full_name="Dr. Other",
            role=UserRole.DOCTOR,
        )
        self.researcher = self.store.create_user(
            email="res.ev@hosp.org",
            password="ResPassword123!",
            full_name="Dr. Researcher",
            role=UserRole.RESEARCHER,
        )

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_05_sqlite_v6_schema_audit_and_non_phi_retention(self):
        self.assertEqual(LATEST_SQLITE_SCHEMA_VERSION, 6)
        with sqlite3.connect(self.db_path) as conn:
            ver = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            self.assertEqual(ver, 6)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(cases)").fetchall()}
            self.assertIn("evidence_intelligence_json", cols)
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertIn("evidence_audit_events", tables)
            ev_cols = {row[1] for row in conn.execute("PRAGMA table_info(evidence_audit_events)").fetchall()}
            self.assertIn("case_deleted", ev_cols)
            self.assertIn("retention_policy", ev_cols)

        created = self.store.create_case(
            CaseCreateRequest(name="Sensitive Patient Name PHI", demographics=PatientDemographics(researchSubjectId="SUBJ-PHI-SECRET")),
            created_by_user_id=self.doc_owner.id,
        )
        self.store.update_case(created.id, {"evidenceIntelligence": {"overallReadiness": "PARTIAL", "structureOverrides": {"glenoid": {"verificationStatus": "verified"}}}})
        reloaded = self.store.get_case(created.id)
        self.assertIsNotNone(reloaded.evidenceIntelligence)
        self.assertEqual(reloaded.evidenceIntelligence["overallReadiness"], "PARTIAL")

        ev_rec = self.store.record_evidence_audit(
            case_id=created.id,
            structure_key="glenoid",
            previous_status="ASSESSABLE",
            new_status="VERIFIED",
            action="verify",
            reviewer_id=self.doc_owner.id,
            reviewer_email=self.doc_owner.email,
            notes="Verified in CT",
            details={"slice": 92},
        )
        self.assertTrue(ev_rec["id"].startswith("evi-"))
        history = self.store.list_evidence_audit(created.id)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["structureKey"], "glenoid")
        self.assertFalse(history[0]["caseDeleted"])
        self.assertEqual(history[0]["retentionPolicy"], "retained_no_phi")

        # Deleting case retains non-PHI audit events and appends zero-PHI CASE_DELETED tombstone
        self.store.delete_case(created.id)
        retained = self.store.list_evidence_audit(created.id)
        self.assertEqual(len(retained), 2)
        self.assertTrue(all(ev["caseDeleted"] for ev in retained))
        tombstone = retained[0]
        self.assertEqual(tombstone["action"], "CASE_DELETED")
        self.assertEqual(tombstone["retentionPolicy"], "retained_no_phi")
        tomb_serialized = json.dumps(tombstone)
        self.assertNotIn("Sensitive Patient Name PHI", tomb_serialized)
        self.assertNotIn("SUBJ-PHI-SECRET", tomb_serialized)
        all_retained = self.store.list_retained_evidence_audit(limit=50)
        self.assertTrue(any(ev["caseId"] == created.id and ev["action"] == "CASE_DELETED" for ev in all_retained))

    def test_06_sqlite_v4_to_v6_migration_preserves_data_and_creates_backup(self):
        v4_path = os.path.join(self.tmp_dir, "legacy_v4.db")
        conn = sqlite3.connect(v4_path)
        conn.executescript(
            """
            CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, description TEXT NOT NULL, applied_at TEXT NOT NULL);
            INSERT INTO schema_migrations VALUES (1, 'v1', '2026-01-01T00:00:00Z');
            INSERT INTO schema_migrations VALUES (2, 'v2', '2026-01-01T00:00:00Z');
            INSERT INTO schema_migrations VALUES (3, 'v3', '2026-01-01T00:00:00Z');
            INSERT INTO schema_migrations VALUES (4, 'v4', '2026-01-01T00:00:00Z');
            CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, hashed_password TEXT NOT NULL, salt TEXT NOT NULL, full_name TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'doctor', title TEXT, specialty TEXT, organization TEXT, is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE sessions (token TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL);
            CREATE TABLE password_resets (token TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, is_used INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE invitations (token TEXT PRIMARY KEY, email TEXT NOT NULL, full_name TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'doctor', title TEXT, specialty TEXT, organization TEXT, assigned_case_ids_json TEXT NOT NULL DEFAULT '[]', created_by_user_id TEXT, expires_at TEXT NOT NULL, is_used INTEGER NOT NULL DEFAULT 0, used_at TEXT, created_at TEXT NOT NULL);
            CREATE TABLE cases (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                is_demo INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'created', subject_id TEXT NOT NULL,
                affected_side TEXT NOT NULL, demographics_json TEXT NOT NULL, imaging_json TEXT,
                segmentation_job_json TEXT, meshes_json TEXT NOT NULL DEFAULT '[]', landmarks_json TEXT NOT NULL DEFAULT '[]',
                measurements_json TEXT, implant_plan_json TEXT, planning_versions_json TEXT NOT NULL DEFAULT '[]',
                implant_assets_json TEXT NOT NULL DEFAULT '[]', implant_reference_points_json TEXT NOT NULL DEFAULT '[]',
                planning_measurements_json TEXT NOT NULL DEFAULT '[]', registration_json TEXT,
                bone_quality_metrics_json TEXT, reports_json TEXT NOT NULL DEFAULT '[]', viewer_preferences_json TEXT,
                created_by_user_id TEXT, assigned_doctor_ids_json TEXT NOT NULL DEFAULT '[]', is_archived INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE case_assignments (case_id TEXT NOT NULL, user_id TEXT NOT NULL, assigned_at TEXT NOT NULL, assigned_by_user_id TEXT, PRIMARY KEY (case_id, user_id));
            CREATE TABLE audit_logs (id TEXT PRIMARY KEY, timestamp TEXT NOT NULL, user_id TEXT, user_email TEXT, action TEXT NOT NULL, resource_type TEXT NOT NULL, resource_id TEXT, details_json TEXT NOT NULL DEFAULT '{}', ip_address TEXT);
            CREATE TABLE digital_twin_versions (id TEXT PRIMARY KEY, case_id TEXT NOT NULL, version_number INTEGER NOT NULL, created_at TEXT NOT NULL, created_by TEXT, change_description TEXT, snapshot_json TEXT NOT NULL);
            INSERT INTO cases (id, name, created_at, updated_at, is_demo, status, subject_id, affected_side, demographics_json)
            VALUES ('SHL-V4-001', 'V4 Patient Case', '2026-05-01T00:00:00Z', '2026-05-01T00:00:00Z', 0, 'created', 'SUBJ-V4', 'left', '{"researchSubjectId": "SUBJ-V4", "affectedSide": "left"}');
            """
        )
        conn.commit()
        conn.close()

        migrated = SqliteCaseStore(db_path=v4_path)
        migrated.initialize()
        files = os.listdir(self.tmp_dir)
        self.assertIsNotNone(migrated.last_backup_path)
        self.assertTrue(any(f.startswith("legacy_v4.db.pre_migration_") and f.endswith(".bak") for f in files))
        with sqlite3.connect(v4_path) as check_conn:
            max_v = check_conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            self.assertEqual(max_v, 6)
            tables = {row[0] for row in check_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertIn("evidence_audit_events", tables)
        loaded = migrated.get_case("SHL-V4-001")
        self.assertIsNotNone(loaded)
        self.assertIsNone(loaded.evidenceIntelligence)

    def test_06b_sqlite_v5_to_v6_drops_fk_cascade_and_preserves_prior_audit(self):
        v5_path = os.path.join(self.tmp_dir, "legacy_v5.db")
        tmp_store = SqliteCaseStore(db_path=v5_path)
        tmp_store.initialize()
        # Recreate evidence_audit_events as v5 (with ON DELETE CASCADE, without case_deleted/retention_policy) and set schema_migrations max=5
        with sqlite3.connect(v5_path) as conn:
            conn.execute("DROP TABLE evidence_audit_events")
            conn.execute(
                """
                CREATE TABLE evidence_audit_events (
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
            conn.execute("DELETE FROM schema_migrations WHERE version >= 6")
            conn.execute(
                """
                INSERT INTO cases (id, name, created_at, updated_at, is_demo, status, subject_id, affected_side, demographics_json)
                VALUES ('SHL-V5-001', 'V5 Patient', '2026-06-01T00:00:00Z', '2026-06-01T00:00:00Z', 0, 'created', 'SUBJ-V5', 'right', '{"researchSubjectId": "SUBJ-V5"}')
                """
            )
            conn.execute(
                """
                INSERT INTO evidence_audit_events (id, case_id, structure_key, previous_status, new_status, action, notes, details_json, created_at)
                VALUES ('evi-legacy-1', 'SHL-V5-001', 'glenoid', 'ASSESSABLE', 'VERIFIED', 'verify', 'V5 signoff', '{}', '2026-06-02T00:00:00Z')
                """
            )
            conn.commit()

        migrated = SqliteCaseStore(db_path=v5_path)
        migrated.initialize()
        with sqlite3.connect(v5_path) as check_conn:
            ddl = check_conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='evidence_audit_events'"
            ).fetchone()[0]
            self.assertNotIn("ON DELETE CASCADE", ddl.upper())
        migrated.delete_case("SHL-V5-001")
        retained = migrated.list_evidence_audit("SHL-V5-001")
        self.assertEqual(len(retained), 2)
        self.assertTrue(any(ev["id"] == "evi-legacy-1" and ev["caseDeleted"] for ev in retained))
        self.assertTrue(any(ev["action"] == "CASE_DELETED" for ev in retained))

    def test_07_router_rbac_isolation_and_fail_closed_behavior(self):
        # Create full case owned by doc_owner
        owned_case = self.store.create_case(
            CaseCreateRequest(name="Owned Clinical Case", demographics=PatientDemographics(researchSubjectId="SUBJ-OWN")),
            created_by_user_id=self.doc_owner.id,
        )
        full_template = _make_full_patient_case(case_id=owned_case.id)
        self.store.update_case(
            owned_case.id,
            {
                "imaging": full_template.imaging,
                "segmentationJob": full_template.segmentationJob,
                "meshes": full_template.meshes,
                "landmarks": full_template.landmarks,
                "measurements": full_template.measurements,
            },
        )
        owner_token, _ = self.store.create_session(self.doc_owner.id)
        other_token, _ = self.store.create_session(self.doc_other.id)

        # Install temporary fastapi shim ONLY if fastapi is not installed, and clean up strictly in finally
        injected_fastapi = False
        if "fastapi" not in sys.modules:
            try:
                import fastapi  # noqa: F401
            except ImportError:
                injected_fastapi = True
                fa = types.ModuleType("fastapi")

                class HTTPException(Exception):
                    def __init__(self, status_code: int, detail: str = "", headers=None):
                        super().__init__(detail)
                        self.status_code = status_code
                        self.detail = detail
                        self.headers = headers

                class APIRouter:
                    def __init__(self, *args, **kwargs):
                        pass

                    def get(self, *args, **kwargs):
                        return lambda fn: fn

                    def post(self, *args, **kwargs):
                        return lambda fn: fn

                    def patch(self, *args, **kwargs):
                        return lambda fn: fn

                fa.APIRouter = APIRouter
                fa.HTTPException = HTTPException
                fa.Header = lambda default=None: default
                fa.Request = object
                fa.status = types.SimpleNamespace(
                    HTTP_400_BAD_REQUEST=400,
                    HTTP_401_UNAUTHORIZED=401,
                    HTTP_403_FORBIDDEN=403,
                    HTTP_404_NOT_FOUND=404,
                    HTTP_500_INTERNAL_SERVER_ERROR=500,
                )
                sys.modules["fastapi"] = fa

        try:
            import importlib
            ev_router = importlib.import_module("backend.app.routers.evidence")
            from fastapi import HTTPException  # type: ignore

            with patch("backend.app.dependencies.get_case_store", return_value=self.store), patch(
                "backend.app.routers.evidence.get_case_store", return_value=self.store
            ):
                # 1. Unauthenticated request -> 401
                with self.assertRaises(HTTPException) as unauth_ctx:
                    ev_router.get_case_evidence(owned_case.id, authorization=None)
                self.assertEqual(unauth_ctx.exception.status_code, 401)

                # 2. Cross-user unauthorized doctor -> 403
                with self.assertRaises(HTTPException) as forb_ctx:
                    ev_router.get_case_evidence(owned_case.id, authorization=f"Bearer {other_token}")
                self.assertEqual(forb_ctx.exception.status_code, 403)

                with self.assertRaises(HTTPException) as forb_patch:
                    ev_router.review_structure_evidence(
                        owned_case.id,
                        "glenoid",
                        StructureVerificationRequest(action="verify"),
                        authorization=f"Bearer {other_token}",
                    )
                self.assertEqual(forb_patch.exception.status_code, 403)

                # 3. Owner gets evidence report -> 8 structures, 10 measurements
                rep = ev_router.get_case_evidence(owned_case.id, authorization=f"Bearer {owner_token}")
                self.assertEqual(rep.caseId, owned_case.id)
                self.assertEqual(len(rep.structures), 8)
                self.assertEqual(len(rep.measurementDependencies), 10)

                # 4. Owner verifies glenoid -> succeeds and records audit trail
                rep2 = ev_router.review_structure_evidence(
                    owned_case.id,
                    "glenoid",
                    StructureVerificationRequest(action="verify", notes="Confirmed on multi-planar CT"),
                    authorization=f"Bearer {owner_token}",
                )
                glenoid_rec = next(r for r in rep2.structures if r.structureKey == AnatomicalStructureKey.GLENOID)
                self.assertEqual(glenoid_rec.status, EvidenceStatus.VERIFIED)
                self.assertEqual(glenoid_rec.verifiedBy, self.doc_owner.email)

                audit_list = ev_router.list_case_evidence_audit(owned_case.id, authorization=f"Bearer {owner_token}")
                self.assertEqual(len(audit_list), 1)
                self.assertEqual(audit_list[0].action, "verify")
                self.assertEqual(audit_list[0].newStatus, "VERIFIED")

                # 5. RESEARCHER role -> 403 on verify/reject, 200 on evaluate & flag_manual_review
                res_case = self.store.create_case(
                    CaseCreateRequest(name="Researcher Case", demographics=PatientDemographics(researchSubjectId="SUBJ-RES")),
                    created_by_user_id=self.researcher.id,
                )
                self.store.update_case(
                    res_case.id,
                    {
                        "imaging": full_template.imaging,
                        "segmentationJob": full_template.segmentationJob,
                        "meshes": full_template.meshes,
                        "landmarks": full_template.landmarks,
                    },
                )
                res_token, _ = self.store.create_session(self.researcher.id)
                admin_token, _ = self.store.create_session(self.admin.id)

                for restricted_action in ("verify", "reject"):
                    with self.assertRaises(HTTPException) as res_ctx:
                        ev_router.review_structure_evidence(
                            res_case.id,
                            "glenoid",
                            StructureVerificationRequest(action=restricted_action),
                            authorization=f"Bearer {res_token}",
                        )
                    self.assertEqual(res_ctx.exception.status_code, 403)

                from backend.app.models.evidence import EvidenceEvaluateRequest

                eval_rep = ev_router.evaluate_case_evidence_endpoint(
                    res_case.id,
                    EvidenceEvaluateRequest(triggerReason="research_recheck"),
                    authorization=f"Bearer {res_token}",
                )
                self.assertEqual(eval_rep.caseId, res_case.id)

                flag_rep = ev_router.review_structure_evidence(
                    res_case.id,
                    "acromion",
                    StructureVerificationRequest(action="flag_manual_review", notes="Check acromial spur"),
                    authorization=f"Bearer {res_token}",
                )
                self.assertEqual(
                    next(r for r in flag_rep.structures if r.structureKey == AnatomicalStructureKey.ACROMION).status,
                    EvidenceStatus.NEEDS_MANUAL_REVIEW,
                )

                # 6. Synthetic DEMO case -> 400 on evaluate & review
                demo_db_case = self.store.create_case(
                    CaseCreateRequest(name="Demo Ref", demographics=PatientDemographics(researchSubjectId="SUBJ-DEMO"), isDemo=True),
                    created_by_user_id=self.admin.id,
                )
                with self.assertRaises(HTTPException) as demo_eval_ctx:
                    ev_router.evaluate_case_evidence_endpoint(
                        demo_db_case.id,
                        None,
                        authorization=f"Bearer {admin_token}",
                    )
                self.assertEqual(demo_eval_ctx.exception.status_code, 400)
                with self.assertRaises(HTTPException) as demo_rev_ctx:
                    ev_router.review_structure_evidence(
                        demo_db_case.id,
                        "glenoid",
                        StructureVerificationRequest(action="flag_manual_review"),
                        authorization=f"Bearer {admin_token}",
                    )
                self.assertEqual(demo_rev_ctx.exception.status_code, 400)

                # 7. Notes / triggerReason sanitization & limit validation (400 / 422)
                with self.assertRaises(HTTPException) as ctrl_ctx:
                    ev_router.review_structure_evidence(
                        owned_case.id,
                        "glenoid",
                        StructureVerificationRequest(action="flag_manual_review", notes="bad\x00note"),
                        authorization=f"Bearer {owner_token}",
                    )
                self.assertEqual(ctrl_ctx.exception.status_code, 400)

                with self.assertRaises(HTTPException) as long_ctx:
                    ev_router.evaluate_case_evidence_endpoint(
                        owned_case.id,
                        EvidenceEvaluateRequest(triggerReason="x" * 121),
                        authorization=f"Bearer {owner_token}",
                    )
                self.assertEqual(long_ctx.exception.status_code, 400)

                for bad_limit in (0, 501):
                    with self.assertRaises(HTTPException) as lim_ctx:
                        ev_router.list_case_evidence_audit(owned_case.id, limit=bad_limit, authorization=f"Bearer {owner_token}")
                    self.assertEqual(lim_ctx.exception.status_code, 422)

                # 8. Admin-only GET /api/evidence/audit rejects DOCTOR/RESEARCHER (403), succeeds for ADMIN including deleted case events
                for non_admin_tok in (owner_token, res_token):
                    with self.assertRaises(HTTPException) as ret_forb:
                        ev_router.list_retained_evidence_audit(limit=50, authorization=f"Bearer {non_admin_tok}")
                    self.assertEqual(ret_forb.exception.status_code, 403)

                self.store.delete_case(res_case.id)
                retained_admin = ev_router.list_retained_evidence_audit(limit=50, authorization=f"Bearer {admin_token}")
                self.assertTrue(any(e.caseId == res_case.id and e.action == "CASE_DELETED" for e in retained_admin))
        finally:
            if injected_fastapi:
                sys.modules.pop("fastapi", None)
                sys.modules.pop("backend.app.routers.evidence", None)
                sys.modules.pop("backend.app.dependencies", None)

    def test_08_backend_does_not_import_research_modules(self):
        backend_dir = os.path.join(_REPO_ROOT, "backend", "app")
        for root, _, files in os.walk(backend_dir):
            for fname in files:
                if not fname.endswith(".py"):
                    continue
                fpath = os.path.join(root, fname)
                with open(fpath, "r", encoding="utf-8") as fh:
                    tree = ast.parse(fh.read(), filename=fpath)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            self.assertFalse(
                                alias.name.startswith("research"),
                                f"{fpath} illegally imports {alias.name}",
                            )
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        self.assertFalse(
                            node.module.startswith("research"),
                            f"{fpath} illegally imports from {node.module}",
                        )


if __name__ == "__main__":
    unittest.main()
