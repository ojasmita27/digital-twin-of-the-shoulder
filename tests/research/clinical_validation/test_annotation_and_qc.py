"""Tests for CT annotation schema serialization, PHI/path/unit guards, and automated QC."""

from __future__ import annotations

import math
import unittest

from research.clinical_validation import (
    ANNOTATION_SCHEMA_VERSION,
    AnnotationCompletenessStatus,
    AnnotationMethod,
    AnnotationValidationError,
    CaseAnnotationBundle,
    ImageMetadata,
    LandmarkAnnotation,
    LandmarkType,
    QCConfig,
    QCStatus,
    ROIAnnotation,
    ROIType,
    WalchExpertRecord,
    run_annotation_qc,
)
from research.round9_ate_ablation.geometry import AnatomicalSide


def _make_valid_bundle(
    *,
    case_id: str = "CASE_001",
    coord_sys: str = "DICOM_LPS",
    coord_unit: str = "mm",
    side: AnatomicalSide = AnatomicalSide.right,
    include_humeral_roi: bool = True,
    include_glenoid_roi: bool = True,
    include_neck_boundary: bool = True,
    include_walch: bool = True,
    extra_landmarks: tuple[LandmarkAnnotation, ...] = (),
) -> CaseAnnotationBundle:
    scale = 0.1 if coord_unit == "cm" else 1.0
    sign_xy = -1.0 if coord_sys == "RAS" else 1.0

    def _pt(x_lps: float, y_lps: float, z_lps: float) -> tuple[float, float, float]:
        return (sign_xy * x_lps * scale, sign_xy * y_lps * scale, z_lps * scale)

    meta = ImageMetadata(
        voxel_spacing_mm=(0.6, 0.6, 1.0),
        orientation_direction_cosines=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0),
        slice_thickness_mm=1.0,
        coordinate_system=coord_sys,
        coordinate_unit=coord_unit,
        unit_verified=True,
        deidentified_series_code=f"{case_id}_S1",
        relative_series_ref=f"imaging/{case_id}/ct01",
    )

    lms = [
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_gc",
            annotator_code="RATER_01",
            landmark_type=LandmarkType.GLENOID_CENTER,
            coordinates=_pt(0.0, 0.0, 0.0),
            coordinate_system=coord_sys,
            coordinate_unit=coord_unit,
            image_metadata=meta,
        ),
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_gs",
            annotator_code="RATER_01",
            landmark_type=LandmarkType.GLENOID_SUPERIOR,
            coordinates=_pt(0.0, 0.0, 16.0),
            coordinate_system=coord_sys,
            coordinate_unit=coord_unit,
        ),
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_gi",
            annotator_code="RATER_01",
            landmark_type=LandmarkType.GLENOID_INFERIOR,
            coordinates=_pt(0.0, 0.0, -16.0),
            coordinate_system=coord_sys,
            coordinate_unit=coord_unit,
        ),
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_ts",
            annotator_code="RATER_01",
            landmark_type=LandmarkType.TRIGONUM_SCAPULAE,
            coordinates=_pt(95.0, 0.0, 0.0) if side == AnatomicalSide.right else _pt(-95.0, 0.0, 0.0),
            coordinate_system=coord_sys,
            coordinate_unit=coord_unit,
        ),
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_ga",
            annotator_code="RATER_01",
            landmark_type=LandmarkType.GLENOID_ANTERIOR,
            coordinates=_pt(0.0, -12.0, 0.0),
            coordinate_system=coord_sys,
            coordinate_unit=coord_unit,
        ),
        LandmarkAnnotation(
            research_case_id=case_id,
            annotation_id=f"{case_id}_gp",
            annotator_code="RATER_01",
            landmark_type=LandmarkType.GLENOID_POSTERIOR,
            coordinates=_pt(0.0, 12.0, 0.0),
            coordinate_system=coord_sys,
            coordinate_unit=coord_unit,
        ),
    ]
    lms.extend(extra_landmarks)

    rois = []
    if include_glenoid_roi:
        g_pts = []
        for r in (5.0, 10.0):
            for k in range(6):
                th = 2.0 * math.pi * k / 6.0
                g_pts.append(_pt(0.0, r * math.cos(th), r * math.sin(th)))
        rois.append(
            ROIAnnotation(
                research_case_id=case_id,
                annotation_id=f"{case_id}_gl_roi",
                annotator_code="RATER_01",
                roi_type=ROIType.GLENOID_ARTICULAR_FACE_ROI,
                coordinate_system=coord_sys,
                coordinate_unit=coord_unit,
                points=tuple(g_pts),
            )
        )
    if include_humeral_roi:
        lat_sign = -1.0 if side == AnatomicalSide.right else 1.0
        cx, cy, cz, rad = lat_sign * 26.0, 0.0, 0.0, 24.0
        h_pts = []
        for phi_d in (-50.0, 0.0, 50.0):
            phi = math.radians(phi_d)
            for th_d in (0.0, 60.0, 120.0, 180.0, 240.0, 300.0):
                th = math.radians(th_d)
                px = cx + rad * math.cos(phi) * math.cos(th)
                py = cy + rad * math.cos(phi) * math.sin(th)
                pz = cz + rad * math.sin(phi)
                h_pts.append(_pt(px, py, pz))
        rois.append(
            ROIAnnotation(
                research_case_id=case_id,
                annotation_id=f"{case_id}_hum_roi",
                annotator_code="RATER_01",
                roi_type=ROIType.HUMERAL_ARTICULAR_SURFACE_ROI,
                coordinate_system=coord_sys,
                coordinate_unit=coord_unit,
                points=tuple(h_pts),
            )
        )
    if include_neck_boundary:
        rois.append(
            ROIAnnotation(
                research_case_id=case_id,
                annotation_id=f"{case_id}_neck",
                annotator_code="RATER_01",
                roi_type=ROIType.HUMERAL_ANATOMICAL_NECK_BOUNDARY,
                coordinate_system=coord_sys,
                coordinate_unit=coord_unit,
                excluded_region_verified=True,
            )
        )
    if include_walch:
        rois.append(
            ROIAnnotation(
                research_case_id=case_id,
                annotation_id=f"{case_id}_jline",
                annotator_code="RATER_01",
                roi_type=ROIType.GLENOID_NATIVE_JOINT_LINE_REF,
                coordinate_system=coord_sys,
                coordinate_unit=coord_unit,
                plane_point=_pt(0.0, 0.0, 0.0),
                plane_normal=(-1.0, 0.0, 0.0) if side == AnatomicalSide.right else (1.0, 0.0, 0.0),
            )
        )

    walch = (
        WalchExpertRecord(
            walch_label="A1",
            annotator_code="RATER_01",
            annotation_id=f"{case_id}_walch",
            reviewed_at_iso="2026-02-01T12:00:00Z",
            biconcave_neoglenoid_present=False,
            central_erosion_depth_mm=0.0,
            dysplastic_glenoid_morphology=False,
        )
        if include_walch
        else None
    )

    return CaseAnnotationBundle(
        research_case_id=case_id,
        annotator_code="RATER_01",
        annotation_session_id="SESS_01",
        side=side,
        landmarks=tuple(lms),
        rois=tuple(rois),
        image_metadata=meta,
        walch_expert=walch,
        reference_scalars={"plane_version_deg": 0.0},
    )


class TestAnnotationSchemaAndQC(unittest.TestCase):
    def test_json_roundtrip_and_ras_cm_canonicalization(self) -> None:
        bundle = _make_valid_bundle(case_id="CASE_RAS_CM", coord_sys="RAS", coord_unit="cm")
        raw_json = bundle.to_json()
        restored = CaseAnnotationBundle.from_json(raw_json)
        self.assertEqual(restored.schema_version, ANNOTATION_SCHEMA_VERSION)
        self.assertEqual(restored.research_case_id, "CASE_RAS_CM")

        lm_set = restored.to_anatomical_landmark_set()
        self.assertIsNotNone(lm_set.glenoid_superior_mm)
        self.assertAlmostEqual(lm_set.glenoid_superior_mm[2], 16.0, places=12)
        # RAS (+9.5? -> -9.5 cm -> LPS +95 mm for right trigonum)
        self.assertIsNotNone(lm_set.trigonum_scapulae_mm)
        self.assertAlmostEqual(lm_set.trigonum_scapulae_mm[0], 95.0, places=12)
        self.assertAlmostEqual(lm_set.glenoid_anterior_mm[1], -12.0, places=12)

    def test_strict_validation_rejects_phi_bad_units_paths_duplicates_and_bools(self) -> None:
        # Reject PHI key in JSON payload
        valid_dict = _make_valid_bundle().to_dict()
        valid_dict["patient_name"] = "John Doe"
        with self.assertRaises(AnnotationValidationError):
            CaseAnnotationBundle.from_dict(valid_dict)

        # Reject nested PHI key
        valid_dict2 = _make_valid_bundle().to_dict()
        valid_dict2["image_metadata"]["mrn"] = "12345"
        with self.assertRaises(AnnotationValidationError):
            CaseAnnotationBundle.from_dict(valid_dict2)

        # Reject unverified unit by default
        with self.assertRaises(AnnotationValidationError):
            LandmarkAnnotation(
                research_case_id="CASE_X",
                annotation_id="lm1",
                annotator_code="R1",
                landmark_type=LandmarkType.GLENOID_CENTER,
                coordinates=(0.0, 0.0, 0.0),
                unit_verified=False,
            )

        # Reject invalid unit name & NaN & bool coordinate
        for bad_unit in ("pixels", "deg", ""):
            with self.assertRaises(AnnotationValidationError):
                LandmarkAnnotation(
                    research_case_id="CASE_X",
                    annotation_id="lm2",
                    annotator_code="R1",
                    landmark_type=LandmarkType.GLENOID_CENTER,
                    coordinates=(0.0, 0.0, 0.0),
                    coordinate_unit=bad_unit,
                )
        with self.assertRaises(AnnotationValidationError):
            LandmarkAnnotation(
                research_case_id="CASE_X",
                annotation_id="lm3",
                annotator_code="R1",
                landmark_type=LandmarkType.GLENOID_CENTER,
                coordinates=(True, 0.0, 0.0),  # type: ignore[arg-type]
            )
        with self.assertRaises(AnnotationValidationError):
            LandmarkAnnotation(
                research_case_id="CASE_X",
                annotation_id="lm4",
                annotator_code="R1",
                landmark_type=LandmarkType.GLENOID_CENTER,
                coordinates=(math.nan, 0.0, 0.0),
            )

        # Reject absolute POSIX / Windows paths / traversal in ImageMetadata & ROIAnnotation
        for bad_path in ("/home/user/ct.nii.gz", "C:\\Users\\bob\\scan.dcm", "../secret/ct"):
            with self.assertRaises(AnnotationValidationError):
                ImageMetadata(relative_series_ref=bad_path)
            with self.assertRaises(AnnotationValidationError):
                ROIAnnotation(
                    research_case_id="CASE_X",
                    annotation_id="roi1",
                    annotator_code="R1",
                    roi_type=ROIType.GLENOID_ARTICULAR_FACE_ROI,
                    external_reference_path=bad_path,
                )

        # Reject duplicate landmark types inside single bundle
        lm_a = LandmarkAnnotation(
            research_case_id="CASE_X",
            annotation_id="a1",
            annotator_code="R1",
            landmark_type=LandmarkType.GLENOID_CENTER,
            coordinates=(0.0, 0.0, 0.0),
        )
        lm_b = LandmarkAnnotation(
            research_case_id="CASE_X",
            annotation_id="a2",
            annotator_code="R1",
            landmark_type=LandmarkType.GLENOID_CENTER,
            coordinates=(1.0, 0.0, 0.0),
        )
        with self.assertRaises(AnnotationValidationError):
            CaseAnnotationBundle(
                research_case_id="CASE_X",
                annotator_code="R1",
                annotation_session_id="S1",
                landmarks=(lm_a, lm_b),
            )

    def test_no_silent_landmark_substitution(self) -> None:
        # Mark trigonum_scapulae as MISSING explicitly -> frame must not compute or substitute anything
        gc = LandmarkAnnotation(
            research_case_id="CASE_MIS",
            annotation_id="gc",
            annotator_code="R1",
            landmark_type=LandmarkType.GLENOID_CENTER,
            coordinates=(0.0, 0.0, 0.0),
        )
        gs = LandmarkAnnotation(
            research_case_id="CASE_MIS",
            annotation_id="gs",
            annotator_code="R1",
            landmark_type=LandmarkType.GLENOID_SUPERIOR,
            coordinates=(0.0, 0.0, 15.0),
        )
        gi = LandmarkAnnotation(
            research_case_id="CASE_MIS",
            annotation_id="gi",
            annotator_code="R1",
            landmark_type=LandmarkType.GLENOID_INFERIOR,
            coordinates=(0.0, 0.0, -15.0),
        )
        ts_missing = LandmarkAnnotation(
            research_case_id="CASE_MIS",
            annotation_id="ts",
            annotator_code="R1",
            landmark_type=LandmarkType.TRIGONUM_SCAPULAE,
            coordinates=None,
            status=AnnotationCompletenessStatus.MISSING,
        )
        bundle = CaseAnnotationBundle(
            research_case_id="CASE_MIS",
            annotator_code="R1",
            annotation_session_id="S1",
            side=AnatomicalSide.right,
            landmarks=(gc, gs, gi, ts_missing),
        )
        lm_set = bundle.to_anatomical_landmark_set()
        self.assertIsNone(lm_set.trigonum_scapulae_mm)
        frame, missing, _ = lm_set.build_scapular_frame()
        self.assertIsNone(frame)
        self.assertIn("trigonum_scapulae_mm", missing)

    def test_qc_passes_complete_bundle_and_catches_failures_and_warnings(self) -> None:
        clean = _make_valid_bundle()
        qc_clean = run_annotation_qc(clean)
        self.assertEqual(qc_clean.overall_status, QCStatus.PASS)
        self.assertEqual(qc_clean.fail_count, 0)
        self.assertEqual(qc_clean.warning_count, 0)

        # Missing ROIs -> FAIL
        no_rois = _make_valid_bundle(include_humeral_roi=False, include_glenoid_roi=False, include_walch=False)
        qc_no_rois = run_annotation_qc(no_rois)
        self.assertEqual(qc_no_rois.overall_status, QCStatus.FAIL)
        by_name = {c.check_name: c for c in qc_no_rois.checks}
        self.assertEqual(by_name["humeral_head_roi_availability"].status, QCStatus.FAIL)
        self.assertEqual(by_name["glenoid_surface_roi_availability"].status, QCStatus.FAIL)
        self.assertEqual(by_name["erosion_and_walch_completeness"].status, QCStatus.NOT_ASSESSED)

        # Unverified unit (explicit fixture opt-in) -> FAIL
        unverified_bundle = CaseAnnotationBundle(
            research_case_id="CASE_UNV",
            annotator_code="R1",
            annotation_session_id="S1",
            side=AnatomicalSide.left,
            landmarks=(
                LandmarkAnnotation(
                    research_case_id="CASE_UNV",
                    annotation_id="u1",
                    annotator_code="R1",
                    landmark_type=LandmarkType.GLENOID_CENTER,
                    coordinates=(0.0, 0.0, 0.0),
                    unit_verified=False,
                    allow_unverified_unit=True,
                ),
            ),
        )
        qc_unv = run_annotation_qc(unverified_bundle)
        self.assertEqual(qc_unv.overall_status, QCStatus.FAIL)
        unv_checks = {c.check_name: c for c in qc_unv.checks}
        self.assertEqual(unv_checks["unit_consistency"].status, QCStatus.FAIL)

        # Non-canonical RAS + cm + missing neck boundary -> WARNING
        warn_bundle = _make_valid_bundle(
            case_id="CASE_WARN",
            coord_sys="RAS",
            coord_unit="cm",
            include_neck_boundary=False,
        )
        qc_warn = run_annotation_qc(warn_bundle, config=QCConfig(is_clinically_calibrated=False))
        self.assertEqual(qc_warn.overall_status, QCStatus.WARNING)
        warn_checks = {c.check_name: c for c in qc_warn.checks}
        self.assertEqual(warn_checks["coordinate_system_consistency"].status, QCStatus.WARNING)
        self.assertEqual(warn_checks["unit_consistency"].status, QCStatus.WARNING)
        self.assertEqual(warn_checks["humeral_head_roi_availability"].status, QCStatus.WARNING)

        # Degenerate collinear scapular landmarks -> scapular_frame_geometry FAIL
        collinear = CaseAnnotationBundle(
            research_case_id="CASE_DEG",
            annotator_code="R1",
            annotation_session_id="S1",
            side=AnatomicalSide.right,
            landmarks=(
                LandmarkAnnotation(
                    research_case_id="CASE_DEG",
                    annotation_id="d1",
                    annotator_code="R1",
                    landmark_type=LandmarkType.GLENOID_CENTER,
                    coordinates=(0.0, 0.0, 0.0),
                ),
                LandmarkAnnotation(
                    research_case_id="CASE_DEG",
                    annotation_id="d2",
                    annotator_code="R1",
                    landmark_type=LandmarkType.GLENOID_SUPERIOR,
                    coordinates=(10.0, 0.0, 0.0),
                ),
                LandmarkAnnotation(
                    research_case_id="CASE_DEG",
                    annotation_id="d3",
                    annotator_code="R1",
                    landmark_type=LandmarkType.GLENOID_INFERIOR,
                    coordinates=(-10.0, 0.0, 0.0),
                ),
                LandmarkAnnotation(
                    research_case_id="CASE_DEG",
                    annotation_id="d4",
                    annotator_code="R1",
                    landmark_type=LandmarkType.TRIGONUM_SCAPULAE,
                    coordinates=(95.0, 0.0, 0.0),
                ),
            ),
        )
        qc_deg = run_annotation_qc(collinear)
        deg_checks = {c.check_name: c for c in qc_deg.checks}
        self.assertEqual(deg_checks["scapular_frame_geometry"].status, QCStatus.FAIL)
        self.assertEqual(deg_checks["anatomical_geometry_plausibility"].status, QCStatus.NOT_ASSESSED)


if __name__ == "__main__":
    unittest.main()
