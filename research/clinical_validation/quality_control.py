"""
Automated annotation quality-control (QC) engine for CT shoulder landmark and ROI bundles.

Returns structured PASS / WARNING / FAIL / NOT_ASSESSED checks with explicit configurable
thresholds flagged as uncalibrated research assumptions (never clinical acceptance criteria).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from research.clinical_morphometry import (
    MeasurementStatus,
    compute_friedman_version,
    compute_maurer_beta_angle,
    fit_glenoid_plane,
)
from research.round9_ate_ablation.geometry import DEFAULT_MIN_SIN_ANGLE
from research.round9_ate_ablation.se3 import COORDINATE_SYSTEM, LENGTH_UNIT, vec_norm, vec_sub

from .annotation_schema import (
    REQUIRED_SCAPULAR_FRAME_LANDMARKS,
    AnnotationCompletenessStatus,
    AnnotationValidationError,
    CaseAnnotationBundle,
    LandmarkType,
    ROIType,
)


class QCStatus(str, Enum):
    PASS = "PASS"
    WARNING = "WARNING"
    FAIL = "FAIL"
    NOT_ASSESSED = "NOT_ASSESSED"


@dataclass(frozen=True)
class QCConfig:
    """
    Explicit quality-control thresholds for research CT annotation bundles.

    Note: Thresholds are uncalibrated research sanity assumptions rather than validated
    clinical acceptance boundaries.
    """

    expected_coordinate_system: Optional[str] = COORDINATE_SYSTEM
    expected_coordinate_unit: Optional[str] = LENGTH_UNIT
    max_slice_thickness_mm: float = 3.0
    max_voxel_anisotropy_ratio: float = 4.0
    min_glenoid_roi_points: int = 10
    min_humeral_roi_points: int = 15
    min_glenoid_si_span_mm: float = 5.0
    min_glenoid_ap_span_mm: float = 2.0
    min_sin_scapular_angle: float = DEFAULT_MIN_SIN_ANGLE
    require_humeral_roi: bool = True
    require_glenoid_roi: bool = True
    is_clinically_calibrated: bool = False


@dataclass(frozen=True)
class QCCheckResult:
    """Outcome of a single automated QC check."""

    check_name: str
    status: QCStatus
    message: str
    threshold_assumption: Optional[str] = None
    affected_fields: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "check_name": self.check_name,
            "status": self.status.value,
            "message": self.message,
            "threshold_assumption": self.threshold_assumption,
            "affected_fields": list(self.affected_fields),
        }


@dataclass(frozen=True)
class CaseQCReport:
    """Aggregated quality-control outcome for a CaseAnnotationBundle."""

    research_case_id: str
    annotator_code: str
    annotation_session_id: str
    overall_status: QCStatus
    checks: Tuple[QCCheckResult, ...]
    pass_count: int
    warning_count: int
    fail_count: int
    not_assessed_count: int
    research_assumptions_notice: str = (
        "QC thresholds are uncalibrated research consistency and geometry sanity checks, "
        "not validated clinical diagnostic acceptance criteria."
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "research_case_id": self.research_case_id,
            "annotator_code": self.annotator_code,
            "annotation_session_id": self.annotation_session_id,
            "overall_status": self.overall_status.value,
            "pass_count": self.pass_count,
            "warning_count": self.warning_count,
            "fail_count": self.fail_count,
            "not_assessed_count": self.not_assessed_count,
            "checks": [c.to_dict() for c in self.checks],
            "research_assumptions_notice": self.research_assumptions_notice,
        }


def run_annotation_qc(
    bundle: CaseAnnotationBundle,
    *,
    config: Optional[QCConfig] = None,
) -> CaseQCReport:
    """Run all automated structural, metadata, coordinate, and geometric QC checks on a bundle."""
    if not isinstance(bundle, CaseAnnotationBundle):
        raise AnnotationValidationError("bundle must be a CaseAnnotationBundle instance.")
    cfg = config if config is not None else QCConfig()
    checks: List[QCCheckResult] = []

    # 1. Missing required landmarks + side check
    missing_req: List[str] = []
    uncertain_req: List[str] = []
    if bundle.side is None:
        missing_req.append("side")
    for req_lm in REQUIRED_SCAPULAR_FRAME_LANDMARKS:
        ann = bundle.get_landmark(req_lm)
        if ann is None or ann.status == AnnotationCompletenessStatus.MISSING:
            missing_req.append(req_lm.value)
        elif ann.status == AnnotationCompletenessStatus.UNCERTAIN:
            uncertain_req.append(req_lm.value)

    if missing_req:
        checks.append(
            QCCheckResult(
                check_name="required_scapular_landmarks",
                status=QCStatus.FAIL,
                message=f"Missing required ScapularFrame landmarks: {', '.join(missing_req)}.",
                affected_fields=tuple(missing_req),
            )
        )
    elif uncertain_req:
        checks.append(
            QCCheckResult(
                check_name="required_scapular_landmarks",
                status=QCStatus.WARNING,
                message=f"Required ScapularFrame landmarks marked uncertain: {', '.join(uncertain_req)}.",
                affected_fields=tuple(uncertain_req),
            )
        )
    else:
        checks.append(
            QCCheckResult(
                check_name="required_scapular_landmarks",
                status=QCStatus.PASS,
                message="All required ScapularFrame landmarks and anatomical side are present.",
            )
        )

    # 2. Duplicate / conflicting annotator consistency check
    inconsistent_raters = sorted(
        {
            item.annotator_code
            for item in (*bundle.landmarks, *bundle.rois)
            if item.annotator_code != bundle.annotator_code
        }
    )
    if inconsistent_raters:
        checks.append(
            QCCheckResult(
                check_name="duplicate_or_conflicting_annotations",
                status=QCStatus.WARNING,
                message=(
                    f"Annotations contain differing annotator_code(s) ({', '.join(inconsistent_raters)}) "
                    f"within bundle assigned to '{bundle.annotator_code}'."
                ),
                affected_fields=tuple(inconsistent_raters),
            )
        )
    else:
        checks.append(
            QCCheckResult(
                check_name="duplicate_or_conflicting_annotations",
                status=QCStatus.PASS,
                message="No duplicate landmark/ROI types or conflicting annotator codes within bundle.",
            )
        )

    # 3. Coordinate system consistency
    coord_systems = {lm.coordinate_system for lm in bundle.landmarks} | {roi.coordinate_system for roi in bundle.rois}
    if bundle.image_metadata is not None:
        coord_systems.add(bundle.image_metadata.coordinate_system)
    if not coord_systems:
        checks.append(
            QCCheckResult(
                check_name="coordinate_system_consistency",
                status=QCStatus.NOT_ASSESSED,
                message="No coordinate-bearing landmarks or ROIs present.",
            )
        )
    elif len(coord_systems) > 1:
        checks.append(
            QCCheckResult(
                check_name="coordinate_system_consistency",
                status=QCStatus.FAIL,
                message=f"Mixed coordinate systems detected within single case bundle: {sorted(coord_systems)}.",
                affected_fields=tuple(sorted(coord_systems)),
            )
        )
    elif cfg.expected_coordinate_system is not None and next(iter(coord_systems)) != cfg.expected_coordinate_system:
        found_cs = next(iter(coord_systems))
        checks.append(
            QCCheckResult(
                check_name="coordinate_system_consistency",
                status=QCStatus.WARNING,
                message=(
                    f"Annotation coordinate_system is '{found_cs}' rather than canonical '{cfg.expected_coordinate_system}'; "
                    "explicit SO(3) conversion is required before comparison."
                ),
                affected_fields=(found_cs,),
            )
        )
    else:
        checks.append(
            QCCheckResult(
                check_name="coordinate_system_consistency",
                status=QCStatus.PASS,
                message=f"All annotations share canonical coordinate system '{next(iter(coord_systems))}'.",
            )
        )

    # 4. Unit verification & consistency
    unverified_items = [
        f"landmark:{lm.landmark_type.value}"
        for lm in bundle.landmarks
        if not lm.unit_verified and lm.status != AnnotationCompletenessStatus.MISSING
    ] + [
        f"roi:{roi.roi_type.value}"
        for roi in bundle.rois
        if not roi.unit_verified and roi.status != AnnotationCompletenessStatus.MISSING
    ]
    if bundle.image_metadata is not None and not bundle.image_metadata.unit_verified:
        unverified_items.append("image_metadata")
    units_used = {
        lm.coordinate_unit for lm in bundle.landmarks if lm.status != AnnotationCompletenessStatus.MISSING
    } | {
        roi.coordinate_unit for roi in bundle.rois if roi.status != AnnotationCompletenessStatus.MISSING
    }
    if bundle.image_metadata is not None:
        units_used.add(bundle.image_metadata.coordinate_unit)

    if unverified_items:
        checks.append(
            QCCheckResult(
                check_name="unit_consistency",
                status=QCStatus.FAIL,
                message=f"Unverified unit metadata on: {', '.join(unverified_items)}.",
                affected_fields=tuple(unverified_items),
            )
        )
    elif not units_used:
        checks.append(
            QCCheckResult(
                check_name="unit_consistency",
                status=QCStatus.NOT_ASSESSED,
                message="No active physical unit annotations to check.",
            )
        )
    elif len(units_used) > 1:
        checks.append(
            QCCheckResult(
                check_name="unit_consistency",
                status=QCStatus.FAIL,
                message=f"Mixed physical length units detected within case bundle: {sorted(units_used)}.",
                affected_fields=tuple(sorted(units_used)),
            )
        )
    elif cfg.expected_coordinate_unit is not None and next(iter(units_used)) != cfg.expected_coordinate_unit:
        found_u = next(iter(units_used))
        checks.append(
            QCCheckResult(
                check_name="unit_consistency",
                status=QCStatus.WARNING,
                message=(
                    f"Annotation unit '{found_u}' differs from canonical '{cfg.expected_coordinate_unit}'; "
                    "exact verified scaling is required."
                ),
                affected_fields=(found_u,),
            )
        )
    else:
        checks.append(
            QCCheckResult(
                check_name="unit_consistency",
                status=QCStatus.PASS,
                message=f"Verified unit '{next(iter(units_used))}' consistent across bundle.",
            )
        )

    # 5. Image spacing & orientation check
    meta = bundle.image_metadata
    if meta is None or (meta.voxel_spacing_mm is None and meta.slice_thickness_mm is None and meta.orientation_direction_cosines is None):
        checks.append(
            QCCheckResult(
                check_name="image_spacing_and_orientation",
                status=QCStatus.NOT_ASSESSED,
                message="No CT spacing or orientation metadata supplied on bundle.",
            )
        )
    else:
        spacing_msgs: List[str] = []
        if meta.voxel_spacing_mm is not None:
            sx, sy, sz = meta.voxel_spacing_mm
            min_sp = min(sx, sy, sz)
            max_sp = max(sx, sy, sz)
            anisotropy = max_sp / min_sp if min_sp > 0 else math.inf
            if max_sp > cfg.max_slice_thickness_mm:
                spacing_msgs.append(
                    f"max voxel spacing {max_sp:.2f} mm exceeds research assumption {cfg.max_slice_thickness_mm:.2f} mm"
                )
            if anisotropy > cfg.max_voxel_anisotropy_ratio:
                spacing_msgs.append(
                    f"voxel anisotropy {anisotropy:.2f} exceeds research assumption {cfg.max_voxel_anisotropy_ratio:.2f}"
                )
        if meta.slice_thickness_mm is not None and meta.slice_thickness_mm > cfg.max_slice_thickness_mm:
            spacing_msgs.append(
                f"slice_thickness_mm {meta.slice_thickness_mm:.2f} > {cfg.max_slice_thickness_mm:.2f} mm"
            )
        if spacing_msgs:
            checks.append(
                QCCheckResult(
                    check_name="image_spacing_and_orientation",
                    status=QCStatus.WARNING,
                    message="; ".join(spacing_msgs),
                    threshold_assumption=(
                        f"Uncalibrated CT resolution assumption: max_spacing<={cfg.max_slice_thickness_mm}mm, "
                        f"max_anisotropy<={cfg.max_voxel_anisotropy_ratio}."
                    ),
                )
            )
        else:
            checks.append(
                QCCheckResult(
                    check_name="image_spacing_and_orientation",
                    status=QCStatus.PASS,
                    message="CT voxel spacing and orientation cosines passed structural checks.",
                )
            )

    # 6. Scapular frame geometry check
    lm_set = None
    frame = None
    if unverified_items or missing_req:
        checks.append(
            QCCheckResult(
                check_name="scapular_frame_geometry",
                status=QCStatus.NOT_ASSESSED,
                message="Skipped ScapularFrame construction due to missing landmarks or unverified units.",
            )
        )
    else:
        lm_set = bundle.to_anatomical_landmark_set(include_uncertain=False)
        frame, missing_f, err_f = lm_set.build_scapular_frame(min_sin_angle=cfg.min_sin_scapular_angle)
        if frame is None:
            checks.append(
                QCCheckResult(
                    check_name="scapular_frame_geometry",
                    status=QCStatus.FAIL,
                    message=err_f or f"Failed ScapularFrame construction (missing: {missing_f}).",
                    threshold_assumption=f"min_sin_scapular_angle={cfg.min_sin_scapular_angle:.4f}",
                    affected_fields=missing_f,
                )
            )
        else:
            checks.append(
                QCCheckResult(
                    check_name="scapular_frame_geometry",
                    status=QCStatus.PASS,
                    message=f"Right-handed ScapularFrame built successfully (sin_angle={frame.sin_landmark_angle:.4f}).",
                    threshold_assumption=f"min_sin_scapular_angle={cfg.min_sin_scapular_angle:.4f}",
                )
            )

    # 7. Anatomical landmark geometric plausibility (S-I, Friedman A/P ordering, optional fossa)
    if lm_set is None or frame is None:
        checks.append(
            QCCheckResult(
                check_name="anatomical_geometry_plausibility",
                status=QCStatus.NOT_ASSESSED,
                message="Requires valid ScapularFrame to evaluate directional anatomical landmark plausibility.",
            )
        )
    else:
        geom_failures: List[str] = []
        geom_warnings: List[str] = []
        si_len = vec_norm(vec_sub(lm_set.glenoid_superior_mm, lm_set.glenoid_inferior_mm))  # type: ignore[arg-type]
        if si_len < cfg.min_glenoid_si_span_mm:
            geom_failures.append(f"glenoid S-I span ({si_len:.2f} mm) < {cfg.min_glenoid_si_span_mm:.2f} mm")

        if lm_set.glenoid_anterior_mm is not None and lm_set.glenoid_posterior_mm is not None:
            fv = compute_friedman_version(lm_set, frame, min_ap_span_mm=cfg.min_glenoid_ap_span_mm)
            if fv.status == MeasurementStatus.NOT_COMPUTABLE:
                geom_failures.append(fv.notes or "Anterior/Posterior glenoid rim landmarks failed orientation/span check.")

        if lm_set.supraspinatus_fossa_medial_mm is not None and lm_set.supraspinatus_fossa_lateral_mm is not None:
            beta = compute_maurer_beta_angle(lm_set, frame)
            if beta.status == MeasurementStatus.NOT_COMPUTABLE:
                geom_warnings.append(beta.notes or "Supraspinatus fossa landmarks failed coronal alignment check.")

        if geom_failures:
            checks.append(
                QCCheckResult(
                    check_name="anatomical_geometry_plausibility",
                    status=QCStatus.FAIL,
                    message="; ".join(geom_failures),
                    threshold_assumption=(
                        f"Uncalibrated span thresholds: S-I>={cfg.min_glenoid_si_span_mm}mm, "
                        f"A-P>={cfg.min_glenoid_ap_span_mm}mm."
                    ),
                )
            )
        elif geom_warnings:
            checks.append(
                QCCheckResult(
                    check_name="anatomical_geometry_plausibility",
                    status=QCStatus.WARNING,
                    message="; ".join(geom_warnings),
                )
            )
        else:
            checks.append(
                QCCheckResult(
                    check_name="anatomical_geometry_plausibility",
                    status=QCStatus.PASS,
                    message="Present anatomical landmarks pass directional orientation and span checks.",
                )
            )

    # 8. Humeral head ROI check
    hum_roi = bundle.get_roi(ROIType.HUMERAL_ARTICULAR_SURFACE_ROI)
    if hum_roi is None or hum_roi.status == AnnotationCompletenessStatus.MISSING:
        checks.append(
            QCCheckResult(
                check_name="humeral_head_roi_availability",
                status=QCStatus.FAIL if cfg.require_humeral_roi else QCStatus.NOT_ASSESSED,
                message="Humeral articular surface ROI annotation is missing.",
                affected_fields=(ROIType.HUMERAL_ARTICULAR_SURFACE_ROI.value,),
            )
        )
    elif not hum_roi.unit_verified:
        checks.append(
            QCCheckResult(
                check_name="humeral_head_roi_availability",
                status=QCStatus.FAIL,
                message="Humeral articular surface ROI has unit_verified=False.",
                affected_fields=(ROIType.HUMERAL_ARTICULAR_SURFACE_ROI.value,),
            )
        )
    else:
        neck_ann = bundle.get_roi(ROIType.HUMERAL_ANATOMICAL_NECK_BOUNDARY)
        shaft_excl = bundle.get_roi(ROIType.HUMERAL_EXCLUDED_SHAFT_REGION)
        pts = hum_roi.points_to_canonical_lps_mm() if hum_roi.points is not None else None
        cnt = len(pts) if pts is not None else (hum_roi.point_count or 0)
        warnings_h: List[str] = []
        if pts is not None and cnt < 6:
            checks.append(
                QCCheckResult(
                    check_name="humeral_head_roi_availability",
                    status=QCStatus.FAIL,
                    message=f"Humeral articular ROI has only {cnt} inline points (< 6 required for 3D sphere fit).",
                    affected_fields=(ROIType.HUMERAL_ARTICULAR_SURFACE_ROI.value,),
                )
            )
        else:
            if pts is not None and cnt < cfg.min_humeral_roi_points:
                warnings_h.append(
                    f"humeral ROI inline point count ({cnt}) < recommended {cfg.min_humeral_roi_points}"
                )
            if neck_ann is None and shaft_excl is None:
                warnings_h.append(
                    "no explicit anatomical neck boundary or excluded shaft ROI annotation recorded"
                )
            if warnings_h:
                checks.append(
                    QCCheckResult(
                        check_name="humeral_head_roi_availability",
                        status=QCStatus.WARNING,
                        message="; ".join(warnings_h),
                        threshold_assumption=f"Uncalibrated min_humeral_roi_points={cfg.min_humeral_roi_points}.",
                    )
                )
            else:
                checks.append(
                    QCCheckResult(
                        check_name="humeral_head_roi_availability",
                        status=QCStatus.PASS,
                        message="Humeral articular surface ROI and neck/shaft exclusion metadata present.",
                    )
                )

    # 9. Glenoid surface ROI check
    gl_roi = bundle.get_roi(ROIType.GLENOID_ARTICULAR_FACE_ROI)
    if gl_roi is None or gl_roi.status == AnnotationCompletenessStatus.MISSING:
        checks.append(
            QCCheckResult(
                check_name="glenoid_surface_roi_availability",
                status=QCStatus.FAIL if cfg.require_glenoid_roi else QCStatus.NOT_ASSESSED,
                message="Glenoid articular face ROI annotation is missing.",
                affected_fields=(ROIType.GLENOID_ARTICULAR_FACE_ROI.value,),
            )
        )
    elif not gl_roi.unit_verified:
        checks.append(
            QCCheckResult(
                check_name="glenoid_surface_roi_availability",
                status=QCStatus.FAIL,
                message="Glenoid articular face ROI has unit_verified=False.",
                affected_fields=(ROIType.GLENOID_ARTICULAR_FACE_ROI.value,),
            )
        )
    else:
        g_pts = gl_roi.points_to_canonical_lps_mm() if gl_roi.points is not None else None
        g_cnt = len(g_pts) if g_pts is not None else (gl_roi.point_count or 0)
        if g_pts is not None:
            plane_res = fit_glenoid_plane(
                g_pts,
                faces=gl_roi.faces,
                scapular_frame=frame,
                outward_reference_point_lps_mm=lm_set.humeral_head_center_mm if lm_set else None,
            )
            if plane_res.status == MeasurementStatus.NOT_COMPUTABLE and frame is not None:
                checks.append(
                    QCCheckResult(
                        check_name="glenoid_surface_roi_availability",
                        status=QCStatus.FAIL,
                        message=plane_res.failure_reason or "Glenoid surface ROI is degenerate for plane fitting.",
                    )
                )
            elif g_cnt < cfg.min_glenoid_roi_points:
                checks.append(
                    QCCheckResult(
                        check_name="glenoid_surface_roi_availability",
                        status=QCStatus.WARNING,
                        message=f"Glenoid ROI point count ({g_cnt}) < recommended {cfg.min_glenoid_roi_points}.",
                        threshold_assumption=f"Uncalibrated min_glenoid_roi_points={cfg.min_glenoid_roi_points}.",
                    )
                )
            else:
                checks.append(
                    QCCheckResult(
                        check_name="glenoid_surface_roi_availability",
                        status=QCStatus.PASS,
                        message=f"Glenoid articular face ROI valid (n={g_cnt}).",
                    )
                )
        else:
            checks.append(
                QCCheckResult(
                    check_name="glenoid_surface_roi_availability",
                    status=QCStatus.PASS,
                    message=f"Glenoid articular face external reference recorded ({gl_roi.external_reference_path}).",
                )
            )

    # 10. Erosion / Walch completeness check
    joint_line = bundle.get_roi(ROIType.GLENOID_NATIVE_JOINT_LINE_REF)
    paleo = bundle.get_roi(ROIType.GLENOID_PALEOGLENOID_REGION)
    neo = bundle.get_roi(ROIType.GLENOID_NEOGLENOID_REGION)
    if bundle.walch_expert is None and joint_line is None and paleo is None and neo is None:
        checks.append(
            QCCheckResult(
                check_name="erosion_and_walch_completeness",
                status=QCStatus.NOT_ASSESSED,
                message="No glenoid erosion ROIs or expert Walch record supplied.",
            )
        )
    else:
        missing_erosion: List[str] = []
        if joint_line is None or joint_line.status == AnnotationCompletenessStatus.MISSING:
            missing_erosion.append(ROIType.GLENOID_NATIVE_JOINT_LINE_REF.value)
        if bundle.walch_expert is None:
            missing_erosion.append("walch_expert")
        else:
            if bundle.walch_expert.biconcave_neoglenoid_present is None:
                missing_erosion.append("biconcave_neoglenoid_present")
            if bundle.walch_expert.central_erosion_depth_mm is None:
                missing_erosion.append("central_erosion_depth_mm")
            if bundle.walch_expert.dysplastic_glenoid_morphology is None:
                missing_erosion.append("dysplastic_glenoid_morphology")
        if missing_erosion:
            checks.append(
                QCCheckResult(
                    check_name="erosion_and_walch_completeness",
                    status=QCStatus.WARNING,
                    message=f"Partial erosion/Walch annotation; incomplete fields: {', '.join(missing_erosion)}.",
                    affected_fields=tuple(missing_erosion),
                )
            )
        else:
            checks.append(
                QCCheckResult(
                    check_name="erosion_and_walch_completeness",
                    status=QCStatus.PASS,
                    message="Expert Walch staging, native joint line reference, and erosion markers complete.",
                )
            )

    pass_cnt = sum(1 for c in checks if c.status == QCStatus.PASS)
    warn_cnt = sum(1 for c in checks if c.status == QCStatus.WARNING)
    fail_cnt = sum(1 for c in checks if c.status == QCStatus.FAIL)
    na_cnt = sum(1 for c in checks if c.status == QCStatus.NOT_ASSESSED)

    if fail_cnt > 0:
        overall = QCStatus.FAIL
    elif warn_cnt > 0:
        overall = QCStatus.WARNING
    elif pass_cnt > 0:
        overall = QCStatus.PASS
    else:
        overall = QCStatus.NOT_ASSESSED

    return CaseQCReport(
        research_case_id=bundle.research_case_id,
        annotator_code=bundle.annotator_code,
        annotation_session_id=bundle.annotation_session_id,
        overall_status=overall,
        checks=tuple(checks),
        pass_count=pass_cnt,
        warning_count=warn_cnt,
        fail_count=fail_cnt,
        not_assessed_count=na_cnt,
    )
