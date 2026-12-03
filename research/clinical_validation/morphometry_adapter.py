"""
Research-only adapter bridging expert CT `CaseAnnotationBundle` records with
`research.clinical_morphometry` (`ClinicalMorphometryReport`, `AnatomicalLandmarkSet`,
and `ShoulderMorphometryBridge`).

Validates coordinate-system, unit, anatomical-definition, and MeasurementStatus compatibility.
Never promotes EXPERIMENTAL or ESTIMATED_WITH_ASSUMPTIONS measurements to clinically validated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from research.clinical_morphometry import (
    AnatomicalLandmarkSet,
    ClinicalMorphometryReport,
    MeasurementStatus,
    ShoulderMorphometryBridge,
)
from research.round9_ate_ablation.se3 import COORDINATE_SYSTEM, LENGTH_UNIT

from .annotation_schema import (
    AnnotationCompletenessStatus,
    AnnotationValidationError,
    CaseAnnotationBundle,
    LandmarkType,
    ROIType,
)

Vec3 = Tuple[float, float, float]


@dataclass(frozen=True)
class MorphometryCompatibilityResult:
    """Compatibility & status-preservation check between an expert bundle and an algorithmic report."""

    compatible: bool
    issues: Tuple[str, ...]
    preserved_statuses: Dict[str, str]
    experimental_measurements_present: Tuple[str, ...]
    missing_algorithmic_measurements: Tuple[str, ...]


@dataclass(frozen=True)
class ExpertReferenceGeometry:
    """
    Independent canonical (DICOM_LPS mm) reference measurements extracted from an
    expert `CaseAnnotationBundle` for paired validation against `ClinicalMorphometryReport`.
    """

    research_case_id: str
    annotator_code: str
    annotation_session_id: str
    is_synthetic: bool
    landmarks_lps_mm: Dict[str, Optional[Vec3]]
    landmark_set: AnatomicalLandmarkSet
    glenoid_center_lps_mm: Optional[Vec3]
    glenoid_plane_normal_lps: Optional[Vec3]
    glenoid_plane_rms_mm: Optional[float]
    glenoid_plane_mean_abs_mm: Optional[float]
    glenoid_plane_version_deg: Optional[float]
    glenoid_plane_inclination_deg: Optional[float]
    friedman_version_deg: Optional[float]
    maurer_beta_deg: Optional[float]
    humeral_head_center_lps_mm: Optional[Vec3]
    humeral_head_radius_mm: Optional[float]
    friedman_posterior_subluxation_pct: Optional[float]
    reference_method_notes: Tuple[str, ...]
    report: ClinicalMorphometryReport


def verify_report_compatibility(
    expert_bundle: CaseAnnotationBundle,
    algorithm_report: ClinicalMorphometryReport,
) -> MorphometryCompatibilityResult:
    """
    Validate coordinate system, unit, anatomical side, and MeasurementStatus contract
    between an expert `CaseAnnotationBundle` and an existing `ClinicalMorphometryReport`.
    """
    if not isinstance(expert_bundle, CaseAnnotationBundle):
        raise AnnotationValidationError("expert_bundle must be a CaseAnnotationBundle instance.")
    if not isinstance(algorithm_report, ClinicalMorphometryReport):
        raise AnnotationValidationError("algorithm_report must be a ClinicalMorphometryReport instance.")

    issues: List[str] = []
    if algorithm_report.canonical_coordinate_system != COORDINATE_SYSTEM:
        issues.append(
            f"Algorithm report canonical coordinate system '{algorithm_report.canonical_coordinate_system}' != '{COORDINATE_SYSTEM}'."
        )
    if algorithm_report.length_unit != LENGTH_UNIT:
        issues.append(f"Algorithm report length unit '{algorithm_report.length_unit}' != '{LENGTH_UNIT}'.")

    if expert_bundle.side is not None and algorithm_report.side is not None:
        if expert_bundle.side.value != algorithm_report.side:
            issues.append(
                f"Side mismatch: expert bundle '{expert_bundle.side.value}' vs algorithm '{algorithm_report.side}'."
            )

    for lm in expert_bundle.landmarks:
        if lm.status != AnnotationCompletenessStatus.MISSING and not lm.unit_verified:
            issues.append(f"Expert landmark '{lm.landmark_type.value}' has unit_verified=False.")
    for roi in expert_bundle.rois:
        if roi.status != AnnotationCompletenessStatus.MISSING and not roi.unit_verified:
            issues.append(f"Expert ROI '{roi.roi_type.value}' has unit_verified=False.")

    statuses: Dict[str, str] = {
        "glenoid.plane": algorithm_report.glenoid.plane.status.value,
        "glenoid.plane_version_deg": algorithm_report.glenoid.plane_version_deg.status.value,
        "glenoid.plane_inclination_deg": algorithm_report.glenoid.plane_inclination_deg.status.value,
        "glenoid.friedman_version_deg": algorithm_report.glenoid.friedman_version_deg.status.value,
        "glenoid.maurer_beta_deg": algorithm_report.glenoid.maurer_beta_deg.status.value,
        "humeral_head": algorithm_report.humeral_head.status.value,
        "humeral_subluxation": algorithm_report.humeral_subluxation.status.value,
        "walch.algorithmic": algorithm_report.walch.algorithmic_status.value,
    }
    if algorithm_report.implant_bridge is not None:
        statuses["implant_bridge"] = algorithm_report.implant_bridge.status.value

    experimental = tuple(name for name, st in statuses.items() if st == MeasurementStatus.EXPERIMENTAL.value)
    missing = tuple(name for name, st in statuses.items() if st == MeasurementStatus.NOT_COMPUTABLE.value)

    return MorphometryCompatibilityResult(
        compatible=(len(issues) == 0),
        issues=tuple(issues),
        preserved_statuses=statuses,
        experimental_measurements_present=experimental,
        missing_algorithmic_measurements=missing,
    )


def evaluate_bundle_with_clinical_morphometry(
    bundle: CaseAnnotationBundle,
    *,
    include_uncertain_landmarks: bool = False,
) -> ClinicalMorphometryReport:
    """
    Evaluate a `CaseAnnotationBundle` through `ShoulderMorphometryBridge.evaluate(...)`
    after verifying units and canonicalizing coordinates to DICOM_LPS mm.
    """
    if not isinstance(bundle, CaseAnnotationBundle):
        raise AnnotationValidationError("bundle must be a CaseAnnotationBundle instance.")

    for lm in bundle.landmarks:
        if lm.status != AnnotationCompletenessStatus.MISSING and not lm.unit_verified:
            raise AnnotationValidationError(
                f"Cannot evaluate morphometry: landmark '{lm.landmark_type.value}' has unit_verified=False."
            )

    lm_set = bundle.to_anatomical_landmark_set(include_uncertain=include_uncertain_landmarks)
    gl_roi = bundle.get_roi(ROIType.GLENOID_ARTICULAR_FACE_ROI)
    hum_roi = bundle.get_roi(ROIType.HUMERAL_ARTICULAR_SURFACE_ROI)

    gl_pts = None
    gl_faces = None
    if gl_roi is not None and gl_roi.status == AnnotationCompletenessStatus.PRESENT and gl_roi.points is not None:
        gl_pts = gl_roi.points_to_canonical_lps_mm()
        gl_faces = gl_roi.faces

    hum_pts = None
    if hum_roi is not None and hum_roi.status == AnnotationCompletenessStatus.PRESENT and hum_roi.points is not None:
        hum_pts = hum_roi.points_to_canonical_lps_mm()

    return ShoulderMorphometryBridge.evaluate(
        landmarks=lm_set,
        coordinate_system=COORDINATE_SYSTEM,
        coordinate_unit=LENGTH_UNIT,
        unit_verified=True,
        glenoid_surface_points=gl_pts,
        glenoid_faces=gl_faces,
        humeral_head_points=hum_pts,
    )


def extract_expert_reference_geometry(
    expert_bundle: CaseAnnotationBundle,
    *,
    include_uncertain_landmarks: bool = False,
) -> ExpertReferenceGeometry:
    """
    Build canonical reference measurements from an expert `CaseAnnotationBundle`.

    Priority for scalar & geometric references:
    1. Explicit `expert_bundle.reference_scalars` (independent clinician measurements) override
       derived scalar values when present for a specific metric key.
    2. Explicit landmark coordinates and annotated ROIs (`GLENOID_ARTICULAR_FACE_ROI`,
       `HUMERAL_ARTICULAR_SURFACE_ROI`, `GLENOID_NATIVE_JOINT_LINE_REF`) fill geometric references.
    Missing or un-annotated references remain `None` (never fabricated).
    """
    if not isinstance(expert_bundle, CaseAnnotationBundle):
        raise AnnotationValidationError("expert_bundle must be a CaseAnnotationBundle instance.")

    landmarks_map: Dict[str, Optional[Vec3]] = {lt.value: None for lt in LandmarkType}
    for lm in expert_bundle.landmarks:
        if lm.status == AnnotationCompletenessStatus.MISSING:
            continue
        if lm.status == AnnotationCompletenessStatus.UNCERTAIN and not include_uncertain_landmarks:
            continue
        pt = lm.to_canonical_lps_mm()
        landmarks_map[lm.landmark_type.value] = pt

    lm_set = expert_bundle.to_anatomical_landmark_set(include_uncertain=include_uncertain_landmarks)
    report = evaluate_bundle_with_clinical_morphometry(
        expert_bundle,
        include_uncertain_landmarks=include_uncertain_landmarks,
    )

    notes: List[str] = []
    ref_scalars = expert_bundle.reference_scalars or {}

    gl_center = report.glenoid.plane.centroid_lps_mm or landmarks_map.get(LandmarkType.GLENOID_CENTER.value)
    gl_normal = report.glenoid.plane.outward_normal_lps
    joint_line_roi = expert_bundle.get_roi(ROIType.GLENOID_NATIVE_JOINT_LINE_REF)
    if (
        joint_line_roi is not None
        and joint_line_roi.status == AnnotationCompletenessStatus.PRESENT
        and joint_line_roi.plane_normal is not None
    ):
        from research.clinical_morphometry import direction_to_canonical_lps

        gl_normal = direction_to_canonical_lps(
            joint_line_roi.plane_normal,
            coordinate_system=joint_line_roi.coordinate_system,
            name="native_joint_line_normal",
        )
        notes.append("Glenoid reference normal sourced from annotated GLENOID_NATIVE_JOINT_LINE_REF plane.")

    plane_v = (
        ref_scalars["plane_version_deg"]
        if "plane_version_deg" in ref_scalars
        else report.glenoid.plane_version_deg.value
    )
    plane_i = (
        ref_scalars["plane_inclination_deg"]
        if "plane_inclination_deg" in ref_scalars
        else report.glenoid.plane_inclination_deg.value
    )
    friedman_v = (
        ref_scalars["friedman_version_deg"]
        if "friedman_version_deg" in ref_scalars
        else report.glenoid.friedman_version_deg.value
    )
    maurer_b = (
        ref_scalars["maurer_beta_deg"]
        if "maurer_beta_deg" in ref_scalars
        else report.glenoid.maurer_beta_deg.value
    )
    hum_center = report.humeral_head.center_lps_mm or landmarks_map.get(LandmarkType.HUMERAL_HEAD_CENTER.value)
    hum_radius = (
        ref_scalars["humeral_head_radius_mm"]
        if "humeral_head_radius_mm" in ref_scalars
        else report.humeral_head.radius_mm
    )
    sublux_pct = (
        ref_scalars["friedman_posterior_subluxation_pct"]
        if "friedman_posterior_subluxation_pct" in ref_scalars
        else report.humeral_subluxation.friedman_posterior_subluxation_pct
    )

    if ref_scalars:
        notes.append(f"Explicit reference_scalars overrides applied for keys: {sorted(ref_scalars.keys())}.")

    return ExpertReferenceGeometry(
        research_case_id=expert_bundle.research_case_id,
        annotator_code=expert_bundle.annotator_code,
        annotation_session_id=expert_bundle.annotation_session_id,
        is_synthetic=expert_bundle.is_synthetic,
        landmarks_lps_mm=landmarks_map,
        landmark_set=lm_set,
        glenoid_center_lps_mm=gl_center,
        glenoid_plane_normal_lps=gl_normal,
        glenoid_plane_rms_mm=report.glenoid.plane.rms_residual_mm,
        glenoid_plane_mean_abs_mm=report.glenoid.plane.mean_abs_residual_mm,
        glenoid_plane_version_deg=plane_v,
        glenoid_plane_inclination_deg=plane_i,
        friedman_version_deg=friedman_v,
        maurer_beta_deg=maurer_b,
        humeral_head_center_lps_mm=hum_center,
        humeral_head_radius_mm=hum_radius,
        friedman_posterior_subluxation_pct=sublux_pct,
        reference_method_notes=tuple(notes),
        report=report,
    )
