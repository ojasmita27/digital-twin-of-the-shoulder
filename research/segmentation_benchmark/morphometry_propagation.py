"""
Downstream anatomical morphometry error propagation engine.

Connects CT segmentation predictions (bone masks + LPS meshes + geometric ROIs) into
`research.clinical_morphometry.ShoulderMorphometryBridge` and compares outputs against
independent expert annotations (`research.clinical_validation.ExpertReferenceGeometry`).

Strict scientific rules:
- Never substitutes missing or uncertain expert truth with algorithm-generated values.
- Tracks every NOT_COMPUTABLE and failed measurement explicitly.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from research.clinical_morphometry import (
    ClinicalMorphometryReport,
    MeasurementStatus,
    MeshGeometry,
    MorphometryValidationError,
    ShoulderMorphometryBridge,
)
from research.clinical_validation import (
    AnnotationValidationError,
    CaseAnnotationBundle,
    ExpertReferenceGeometry,
    circular_signed_difference_deg,
    extract_expert_reference_geometry,
)
from research.ct_segmentation import (
    AnatomicalStructure,
    CTVolume,
    ExtractedMesh,
    InvalidMeshError,
    SegmentationPrediction,
    export_segmentation_to_morphometry_and_validation,
    extract_surface_mesh_lps,
)
from research.round9_ate_ablation.se3 import COORDINATE_SYSTEM, LENGTH_UNIT, vec_dot, vec_norm, vec_sub

from .benchmark_schema import BenchmarkCohortType, ExecutionStatus, serialize_benchmark_obj
from .comparison import CaseSegmentationComparison, _median

Vec3 = Tuple[float, float, float]


def _unit_angle_deg(u: Optional[Vec3], v: Optional[Vec3]) -> Optional[float]:
    if u is None or v is None:
        return None
    nu = vec_norm(u)
    nv = vec_norm(v)
    if nu <= 1e-12 or nv <= 1e-12:
        return None
    cos_a = max(-1.0, min(1.0, vec_dot(u, v) / (nu * nv)))
    return math.degrees(math.acos(cos_a))


def _pearson_r(xs: Sequence[float], ys: Sequence[float]) -> Tuple[Optional[float], Optional[str]]:
    n = len(xs)
    if n < 3 or n != len(ys):
        return None, f"Insufficient paired observations (n={n} < 3) for correlation."
    mx = sum(xs) / float(n)
    my = sum(ys) / float(n)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 1e-18 or syy <= 1e-18:
        return None, "Zero variance across cases; correlation undefined."
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy))), None


@dataclass(frozen=True)
class MorphometryPropagationCaseResult:
    """Downstream anatomical error metrics for one benchmark case and one segmentation method."""

    research_case_id: str
    cohort_type: BenchmarkCohortType
    method_key: str
    status: str  # EVALUATED | NOT_AVAILABLE_NO_EXPERT_REF | EXECUTION_UNAVAILABLE | MORPHOMETRY_FAILED
    scapula_mesh_generated: bool
    humerus_mesh_generated: bool
    glenoid_roi_points_count: int
    humeral_head_roi_points_count: int
    glenoid_center_error_mm: Optional[float]
    glenoid_plane_normal_error_deg: Optional[float]
    plane_version_diff_deg: Optional[float]
    plane_inclination_diff_deg: Optional[float]
    humeral_center_error_mm: Optional[float]
    humeral_radius_diff_mm: Optional[float]
    subluxation_diff_pct: Optional[float]
    per_measurement_status: Dict[str, str]
    not_computable_count: int
    failed_count: int
    predicted_report: Optional[ClinicalMorphometryReport] = None
    reference_geometry: Optional[ExpertReferenceGeometry] = None
    failure_reason: Optional[str] = None

    def to_summary_dict(self) -> Dict[str, Any]:
        return {
            "research_case_id": self.research_case_id,
            "cohort_type": self.cohort_type.value,
            "method_key": self.method_key,
            "status": self.status,
            "scapula_mesh_generated": self.scapula_mesh_generated,
            "humerus_mesh_generated": self.humerus_mesh_generated,
            "glenoid_roi_points_count": self.glenoid_roi_points_count,
            "humeral_head_roi_points_count": self.humeral_head_roi_points_count,
            "glenoid_center_error_mm": self.glenoid_center_error_mm,
            "glenoid_plane_normal_error_deg": self.glenoid_plane_normal_error_deg,
            "plane_version_diff_deg": self.plane_version_diff_deg,
            "plane_inclination_diff_deg": self.plane_inclination_diff_deg,
            "humeral_center_error_mm": self.humeral_center_error_mm,
            "humeral_radius_diff_mm": self.humeral_radius_diff_mm,
            "subluxation_diff_pct": self.subluxation_diff_pct,
            "per_measurement_status": dict(self.per_measurement_status),
            "not_computable_count": self.not_computable_count,
            "failed_count": self.failed_count,
            "failure_reason": self.failure_reason,
        }


@dataclass(frozen=True)
class PropagationMetricSummary:
    metric_name: str
    n_total: int
    n_evaluated: int
    n_not_computable_or_missing: int
    mean_abs: Optional[float]
    median_abs: Optional[float]
    max_abs: Optional[float]
    signed_mean: Optional[float]

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


@dataclass(frozen=True)
class ErrorPropagationCoupling:
    seg_metric_name: str
    morph_metric_name: str
    n_paired: int
    pearson_r: Optional[float]
    note: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


@dataclass(frozen=True)
class MorphometryPropagationAggregate:
    """Aggregate downstream anatomical error propagation summary for one method."""

    method_key: str
    cohort_type: BenchmarkCohortType
    n_cases_total: int
    n_cases_evaluated: int
    n_cases_no_expert_ref: int
    n_cases_failed_or_unavailable: int
    total_not_computable_measurements: int
    glenoid_center_error_mm: PropagationMetricSummary
    glenoid_plane_normal_error_deg: PropagationMetricSummary
    plane_version_diff_deg: PropagationMetricSummary
    plane_inclination_diff_deg: PropagationMetricSummary
    humeral_center_error_mm: PropagationMetricSummary
    humeral_radius_diff_mm: PropagationMetricSummary
    subluxation_diff_pct: PropagationMetricSummary
    couplings: Tuple[ErrorPropagationCoupling, ...]

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


def evaluate_case_morphometry_propagation(
    *,
    research_case_id: str,
    cohort_type: BenchmarkCohortType,
    method_key: str,
    execution_status: ExecutionStatus,
    volume: Optional[CTVolume],
    prediction: Optional[SegmentationPrediction],
    meshes_by_structure: Optional[Dict[AnatomicalStructure, ExtractedMesh]] = None,
    expert_bundle: Optional[CaseAnnotationBundle] = None,
    reference_geometry: Optional[ExpertReferenceGeometry] = None,
    failure_reason: Optional[str] = None,
) -> MorphometryPropagationCaseResult:
    """
    Propagate predicted segmentation meshes/ROIs through `ShoulderMorphometryBridge` and
    compare against independent expert annotations without substituting missing ground truth.
    """
    if execution_status != ExecutionStatus.EXECUTED or prediction is None or volume is None:
        return MorphometryPropagationCaseResult(
            research_case_id=research_case_id,
            cohort_type=cohort_type,
            method_key=method_key,
            status="EXECUTION_UNAVAILABLE",
            scapula_mesh_generated=False,
            humerus_mesh_generated=False,
            glenoid_roi_points_count=0,
            humeral_head_roi_points_count=0,
            glenoid_center_error_mm=None,
            glenoid_plane_normal_error_deg=None,
            plane_version_diff_deg=None,
            plane_inclination_diff_deg=None,
            humeral_center_error_mm=None,
            humeral_radius_diff_mm=None,
            subluxation_diff_pct=None,
            per_measurement_status={},
            not_computable_count=7,
            failed_count=1,
            failure_reason=failure_reason or f"Segmentation unavailable ({execution_status.value}).",
        )

    # Generate meshes if caller did not pre-extract them
    mesh_map: Dict[AnatomicalStructure, ExtractedMesh] = dict(meshes_by_structure or {})
    for struct in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS):
        if struct not in mesh_map:
            m = prediction.get_mask(struct)
            if m is not None and m.count_foreground() > 0:
                try:
                    mesh_map[struct] = extract_surface_mesh_lps(
                        m, volume, structure_name=struct.value, taubin_smoothing_iters=0, validate_quality=False
                    )
                except InvalidMeshError:
                    pass

    scap_mesh_ok = AnatomicalStructure.SCAPULA in mesh_map
    hum_mesh_ok = AnatomicalStructure.HUMERUS in mesh_map

    # Obtain independent expert reference strictly from expert_bundle or reference_geometry
    ref_geom: Optional[ExpertReferenceGeometry] = reference_geometry
    if ref_geom is None and expert_bundle is not None:
        try:
            ref_geom = extract_expert_reference_geometry(expert_bundle)
        except (AnnotationValidationError, MorphometryValidationError) as exc:
            return MorphometryPropagationCaseResult(
                research_case_id=research_case_id,
                cohort_type=cohort_type,
                method_key=method_key,
                status="NOT_AVAILABLE_NO_EXPERT_REF",
                scapula_mesh_generated=scap_mesh_ok,
                humerus_mesh_generated=hum_mesh_ok,
                glenoid_roi_points_count=0,
                humeral_head_roi_points_count=0,
                glenoid_center_error_mm=None,
                glenoid_plane_normal_error_deg=None,
                plane_version_diff_deg=None,
                plane_inclination_diff_deg=None,
                humeral_center_error_mm=None,
                humeral_radius_diff_mm=None,
                subluxation_diff_pct=None,
                per_measurement_status={},
                not_computable_count=7,
                failed_count=0,
                failure_reason=f"Expert reference annotation incomplete for frame construction: {exc}",
            )

    handoff = export_segmentation_to_morphometry_and_validation(
        prediction,
        volume,
        research_case_id=research_case_id,
        annotation_session_id=f"BENCH_{method_key[:20]}",
        meshes_by_structure=mesh_map,
        verified_landmarks=(ref_geom.landmark_set if ref_geom is not None else None),
        is_synthetic=(cohort_type == BenchmarkCohortType.SYNTHETIC_PHANTOM),
    )

    gl_cnt = len(handoff.glenoid_roi_points_lps_mm) if handoff.glenoid_roi_points_lps_mm else 0
    hh_cnt = len(handoff.humeral_head_roi_points_lps_mm) if handoff.humeral_head_roi_points_lps_mm else 0

    if ref_geom is None:
        return MorphometryPropagationCaseResult(
            research_case_id=research_case_id,
            cohort_type=cohort_type,
            method_key=method_key,
            status="NOT_AVAILABLE_NO_EXPERT_REF",
            scapula_mesh_generated=scap_mesh_ok,
            humerus_mesh_generated=hum_mesh_ok,
            glenoid_roi_points_count=gl_cnt,
            humeral_head_roi_points_count=hh_cnt,
            glenoid_center_error_mm=None,
            glenoid_plane_normal_error_deg=None,
            plane_version_diff_deg=None,
            plane_inclination_diff_deg=None,
            humeral_center_error_mm=None,
            humeral_radius_diff_mm=None,
            subluxation_diff_pct=None,
            per_measurement_status={
                "glenoid_center_error_mm": "NOT_AVAILABLE_NO_EXPERT_REF",
                "glenoid_plane_normal_error_deg": "NOT_AVAILABLE_NO_EXPERT_REF",
                "plane_version_diff_deg": "NOT_AVAILABLE_NO_EXPERT_REF",
                "plane_inclination_diff_deg": "NOT_AVAILABLE_NO_EXPERT_REF",
                "humeral_center_error_mm": "NOT_AVAILABLE_NO_EXPERT_REF",
                "humeral_radius_diff_mm": "NOT_AVAILABLE_NO_EXPERT_REF",
                "subluxation_diff_pct": "NOT_AVAILABLE_NO_EXPERT_REF",
            },
            not_computable_count=7,
            failed_count=0,
            failure_reason="Missing independent expert annotation bundle/reference geometry; landmarks never fabricated.",
        )

    pred_report = handoff.clinical_morphometry_report
    if pred_report is None:
        # Attempt direct ShoulderMorphometryBridge call explicitly if landmarks exist
        try:
            pred_report = ShoulderMorphometryBridge.evaluate(
                landmarks=ref_geom.landmark_set,
                coordinate_system=COORDINATE_SYSTEM,
                coordinate_unit=LENGTH_UNIT,
                unit_verified=True,
                glenoid_surface_points=handoff.glenoid_roi_points_lps_mm,
                humeral_head_points=handoff.humeral_head_roi_points_lps_mm,
            )
        except Exception as exc:
            return MorphometryPropagationCaseResult(
                research_case_id=research_case_id,
                cohort_type=cohort_type,
                method_key=method_key,
                status="MORPHOMETRY_FAILED",
                scapula_mesh_generated=scap_mesh_ok,
                humerus_mesh_generated=hum_mesh_ok,
                glenoid_roi_points_count=gl_cnt,
                humeral_head_roi_points_count=hh_cnt,
                glenoid_center_error_mm=None,
                glenoid_plane_normal_error_deg=None,
                plane_version_diff_deg=None,
                plane_inclination_diff_deg=None,
                humeral_center_error_mm=None,
                humeral_radius_diff_mm=None,
                subluxation_diff_pct=None,
                per_measurement_status={},
                not_computable_count=7,
                failed_count=1,
                reference_geometry=ref_geom,
                failure_reason=f"ShoulderMorphometryBridge evaluation failed: {exc}",
            )

    statuses: Dict[str, str] = {}

    def _pair_status(name: str, val_pred: Any, val_ref: Any, st_pred: Optional[MeasurementStatus] = None) -> bool:
        if st_pred == MeasurementStatus.NOT_COMPUTABLE or val_pred is None:
            statuses[name] = "NOT_COMPUTABLE_PRED"
            return False
        if val_ref is None:
            statuses[name] = "NOT_AVAILABLE_REF"
            return False
        statuses[name] = "EVALUATED"
        return True

    gc_err: Optional[float] = None
    if _pair_status(
        "glenoid_center_error_mm",
        pred_report.glenoid.plane.centroid_lps_mm,
        ref_geom.glenoid_center_lps_mm,
        pred_report.glenoid.plane.status,
    ):
        assert pred_report.glenoid.plane.centroid_lps_mm is not None and ref_geom.glenoid_center_lps_mm is not None
        gc_err = vec_norm(vec_sub(pred_report.glenoid.plane.centroid_lps_mm, ref_geom.glenoid_center_lps_mm))

    gn_err: Optional[float] = None
    if _pair_status(
        "glenoid_plane_normal_error_deg",
        pred_report.glenoid.plane.outward_normal_lps,
        ref_geom.glenoid_plane_normal_lps,
        pred_report.glenoid.plane.status,
    ):
        gn_err = _unit_angle_deg(
            pred_report.glenoid.plane.outward_normal_lps, ref_geom.glenoid_plane_normal_lps
        )

    pv_diff: Optional[float] = None
    if _pair_status(
        "plane_version_diff_deg",
        pred_report.glenoid.plane_version_deg.value,
        ref_geom.glenoid_plane_version_deg,
        pred_report.glenoid.plane_version_deg.status,
    ):
        pv_diff = circular_signed_difference_deg(
            float(pred_report.glenoid.plane_version_deg.value),
            float(ref_geom.glenoid_plane_version_deg),
        )

    pi_diff: Optional[float] = None
    if _pair_status(
        "plane_inclination_diff_deg",
        pred_report.glenoid.plane_inclination_deg.value,
        ref_geom.glenoid_plane_inclination_deg,
        pred_report.glenoid.plane_inclination_deg.status,
    ):
        pi_diff = circular_signed_difference_deg(
            float(pred_report.glenoid.plane_inclination_deg.value),
            float(ref_geom.glenoid_plane_inclination_deg),
        )

    hh_c_err: Optional[float] = None
    if _pair_status(
        "humeral_center_error_mm",
        pred_report.humeral_head.center_lps_mm,
        ref_geom.humeral_head_center_lps_mm,
        pred_report.humeral_head.status,
    ):
        assert pred_report.humeral_head.center_lps_mm is not None and ref_geom.humeral_head_center_lps_mm is not None
        hh_c_err = vec_norm(vec_sub(pred_report.humeral_head.center_lps_mm, ref_geom.humeral_head_center_lps_mm))

    hh_r_diff: Optional[float] = None
    if _pair_status(
        "humeral_radius_diff_mm",
        pred_report.humeral_head.radius_mm,
        ref_geom.humeral_head_radius_mm,
        pred_report.humeral_head.status,
    ):
        hh_r_diff = float(pred_report.humeral_head.radius_mm) - float(ref_geom.humeral_head_radius_mm)

    sub_diff: Optional[float] = None
    if _pair_status(
        "subluxation_diff_pct",
        pred_report.humeral_subluxation.friedman_posterior_subluxation_pct,
        ref_geom.friedman_posterior_subluxation_pct,
        pred_report.humeral_subluxation.status,
    ):
        sub_diff = float(pred_report.humeral_subluxation.friedman_posterior_subluxation_pct) - float(
            ref_geom.friedman_posterior_subluxation_pct
        )

    not_comp_cnt = sum(1 for st in statuses.values() if st != "EVALUATED")
    return MorphometryPropagationCaseResult(
        research_case_id=research_case_id,
        cohort_type=cohort_type,
        method_key=method_key,
        status="EVALUATED",
        scapula_mesh_generated=scap_mesh_ok,
        humerus_mesh_generated=hum_mesh_ok,
        glenoid_roi_points_count=gl_cnt,
        humeral_head_roi_points_count=hh_cnt,
        glenoid_center_error_mm=gc_err,
        glenoid_plane_normal_error_deg=gn_err,
        plane_version_diff_deg=pv_diff,
        plane_inclination_diff_deg=pi_diff,
        humeral_center_error_mm=hh_c_err,
        humeral_radius_diff_mm=hh_r_diff,
        subluxation_diff_pct=sub_diff,
        per_measurement_status=statuses,
        not_computable_count=not_comp_cnt,
        failed_count=0,
        predicted_report=pred_report,
        reference_geometry=ref_geom,
    )


def _summarize_prop_metric(name: str, values: Sequence[Optional[float]]) -> PropagationMetricSummary:
    n_total = len(values)
    valid = [float(v) for v in values if v is not None]
    n_eval = len(valid)
    n_miss = n_total - n_eval
    if n_eval == 0:
        return PropagationMetricSummary(
            metric_name=name,
            n_total=n_total,
            n_evaluated=0,
            n_not_computable_or_missing=n_miss,
            mean_abs=None,
            median_abs=None,
            max_abs=None,
            signed_mean=None,
        )
    abs_sorted = sorted(abs(v) for v in valid)
    return PropagationMetricSummary(
        metric_name=name,
        n_total=n_total,
        n_evaluated=n_eval,
        n_not_computable_or_missing=n_miss,
        mean_abs=sum(abs_sorted) / float(n_eval),
        median_abs=_median(abs_sorted),
        max_abs=abs_sorted[-1],
        signed_mean=sum(valid) / float(n_eval),
    )


def aggregate_morphometry_propagation(
    *,
    method_key: str,
    cohort_type: BenchmarkCohortType,
    prop_results: Sequence[MorphometryPropagationCaseResult],
    seg_comparisons: Optional[Sequence[CaseSegmentationComparison]] = None,
) -> MorphometryPropagationAggregate:
    """Aggregate downstream morphometry error distributions and seg-to-morphometry error coupling."""
    n_total = len(prop_results)
    n_eval = sum(1 for r in prop_results if r.status == "EVALUATED")
    n_no_ref = sum(1 for r in prop_results if r.status == "NOT_AVAILABLE_NO_EXPERT_REF")
    n_fail = sum(1 for r in prop_results if r.status in ("EXECUTION_UNAVAILABLE", "MORPHOMETRY_FAILED"))
    total_nc = sum(r.not_computable_count for r in prop_results)

    couplings: List[ErrorPropagationCoupling] = []
    if seg_comparisons is not None:
        seg_by_id = {c.research_case_id: c for c in seg_comparisons if c.method_key == method_key}
        pairs = [
            (
                "1 - scapula_dice",
                "glenoid_center_error_mm",
                lambda sc: (1.0 - sc.scapula.dice) if (sc.scapula and sc.scapula.dice is not None) else None,
                lambda mr: mr.glenoid_center_error_mm,
            ),
            (
                "scapula_hd95_mm",
                "glenoid_plane_normal_error_deg",
                lambda sc: sc.scapula.hd95_mm if sc.scapula else None,
                lambda mr: mr.glenoid_plane_normal_error_deg,
            ),
            (
                "1 - humerus_dice",
                "humeral_center_error_mm",
                lambda sc: (1.0 - sc.humerus.dice) if (sc.humerus and sc.humerus.dice is not None) else None,
                lambda mr: mr.humeral_center_error_mm,
            ),
            (
                "humerus_hd95_mm",
                "humeral_radius_diff_mm (abs)",
                lambda sc: sc.humerus.hd95_mm if sc.humerus else None,
                lambda mr: abs(mr.humeral_radius_diff_mm) if mr.humeral_radius_diff_mm is not None else None,
            ),
        ]
        for s_name, m_name, s_fn, m_fn in pairs:
            xs: List[float] = []
            ys: List[float] = []
            for mr in prop_results:
                sc = seg_by_id.get(mr.research_case_id)
                if sc is None:
                    continue
                sv = s_fn(sc)
                mv = m_fn(mr)
                if sv is not None and mv is not None:
                    xs.append(float(sv))
                    ys.append(float(mv))
            r_val, note = _pearson_r(xs, ys)
            couplings.append(
                ErrorPropagationCoupling(
                    seg_metric_name=s_name,
                    morph_metric_name=m_name,
                    n_paired=len(xs),
                    pearson_r=r_val,
                    note=note,
                )
            )

    return MorphometryPropagationAggregate(
        method_key=method_key,
        cohort_type=cohort_type,
        n_cases_total=n_total,
        n_cases_evaluated=n_eval,
        n_cases_no_expert_ref=n_no_ref,
        n_cases_failed_or_unavailable=n_fail,
        total_not_computable_measurements=total_nc,
        glenoid_center_error_mm=_summarize_prop_metric(
            "glenoid_center_error_mm", [r.glenoid_center_error_mm for r in prop_results]
        ),
        glenoid_plane_normal_error_deg=_summarize_prop_metric(
            "glenoid_plane_normal_error_deg", [r.glenoid_plane_normal_error_deg for r in prop_results]
        ),
        plane_version_diff_deg=_summarize_prop_metric(
            "plane_version_diff_deg", [r.plane_version_diff_deg for r in prop_results]
        ),
        plane_inclination_diff_deg=_summarize_prop_metric(
            "plane_inclination_diff_deg", [r.plane_inclination_diff_deg for r in prop_results]
        ),
        humeral_center_error_mm=_summarize_prop_metric(
            "humeral_center_error_mm", [r.humeral_center_error_mm for r in prop_results]
        ),
        humeral_radius_diff_mm=_summarize_prop_metric(
            "humeral_radius_diff_mm", [r.humeral_radius_diff_mm for r in prop_results]
        ),
        subluxation_diff_pct=_summarize_prop_metric(
            "subluxation_diff_pct", [r.subluxation_diff_pct for r in prop_results]
        ),
        couplings=tuple(couplings),
    )
