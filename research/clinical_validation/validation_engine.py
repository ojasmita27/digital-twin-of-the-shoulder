"""
Morphometry & inter-/intra-rater reliability validation engine for ShoulderTwin CT studies.

Pure Python 3.11 stdlib float64 implementation. Implements:
- Landmark Euclidean error statistics (mean, median, SD, 95th percentile, max)
- Circular angular error statistics (wrap-safe signed bias, MAE, median, p95, max, RMSE)
- Glenoid plane & humeral sphere geometry validation
- Subluxation index & direction agreement validation
- Intra-rater & inter-rater reliability: Bland-Altman LoA and balanced two-way ICC(2,1)/ICC(3,1)
  with strict refusal when sample counts or variance assumptions are violated.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from research.clinical_morphometry import (
    ClinicalMorphometryReport,
    MeasurementStatus,
    as_finite_float,
    serialize_dataclass,
)
from research.round9_ate_ablation.se3 import normalize_vec3, vec_dot, vec_norm, vec_sub

from .annotation_schema import AnnotationValidationError, LandmarkType
from .morphometry_adapter import ExpertReferenceGeometry, verify_report_compatibility

Vec3 = Tuple[float, float, float]

_MIN_PAIRED_RELIABILITY_SAMPLES = 5


@dataclass(frozen=True)
class ScalarErrorSummary:
    """Distribution statistics for a set of errors/differences with explicit missing tracking."""

    n_total: int
    n_valid: int
    n_missing: int
    missing_rate: float
    mean_abs: Optional[float]
    median_abs: Optional[float]
    std_abs: Optional[float]
    percentile_95_abs: Optional[float]
    max_abs: Optional[float]
    min_abs: Optional[float]
    rmse: Optional[float]
    signed_mean: Optional[float]
    signed_std: Optional[float]
    notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)


def _linear_percentile(sorted_vals: Sequence[float], q: float) -> float:
    """Deterministic Type-7 (R/NumPy default) linear interpolation percentile on sorted values."""
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _median(sorted_vals: Sequence[float]) -> float:
    n = len(sorted_vals)
    mid = n // 2
    if n % 2 == 1:
        return sorted_vals[mid]
    return 0.5 * (sorted_vals[mid - 1] + sorted_vals[mid])


def _sample_std(vals: Sequence[float], mean_val: float) -> Optional[float]:
    n = len(vals)
    if n < 2:
        return None
    var = sum((x - mean_val) ** 2 for x in vals) / float(n - 1)
    return math.sqrt(max(0.0, var))


def summarize_paired_differences(
    signed_diffs: Sequence[Optional[float]],
    *,
    insufficient_note: Optional[str] = None,
) -> ScalarErrorSummary:
    """Summarize paired signed differences (algo - ref), safely handling None/missing entries."""
    n_total = len(signed_diffs)
    valid = [float(d) for d in signed_diffs if d is not None]
    n_valid = len(valid)
    n_missing = n_total - n_valid
    missing_rate = (n_missing / float(n_total)) if n_total > 0 else 0.0

    if n_valid == 0:
        return ScalarErrorSummary(
            n_total=n_total,
            n_valid=0,
            n_missing=n_missing,
            missing_rate=missing_rate,
            mean_abs=None,
            median_abs=None,
            std_abs=None,
            percentile_95_abs=None,
            max_abs=None,
            min_abs=None,
            rmse=None,
            signed_mean=None,
            signed_std=None,
            notes=insufficient_note or "No valid paired observations available.",
        )

    abs_vals = sorted(abs(v) for v in valid)
    mean_abs = sum(abs_vals) / float(n_valid)
    med_abs = _median(abs_vals)
    std_abs = _sample_std(abs_vals, mean_abs)
    p95_abs = _linear_percentile(abs_vals, 0.95)
    max_abs = abs_vals[-1]
    min_abs = abs_vals[0]
    rmse = math.sqrt(sum(v * v for v in valid) / float(n_valid))
    signed_mean = sum(valid) / float(n_valid)
    signed_std = _sample_std(valid, signed_mean)

    note = insufficient_note
    if n_valid < 2 and note is None:
        note = "Sample standard deviation is None because n_valid < 2."

    return ScalarErrorSummary(
        n_total=n_total,
        n_valid=n_valid,
        n_missing=n_missing,
        missing_rate=missing_rate,
        mean_abs=mean_abs,
        median_abs=med_abs,
        std_abs=std_abs,
        percentile_95_abs=p95_abs,
        max_abs=max_abs,
        min_abs=min_abs,
        rmse=rmse,
        signed_mean=signed_mean,
        signed_std=signed_std,
        notes=note,
    )


def summarize_nonnegative_errors(errors: Sequence[Optional[float]]) -> ScalarErrorSummary:
    """Summarize strictly non-negative errors (e.g., 3D Euclidean distances, vector normal angles)."""
    summary = summarize_paired_differences(errors)
    return ScalarErrorSummary(
        n_total=summary.n_total,
        n_valid=summary.n_valid,
        n_missing=summary.n_missing,
        missing_rate=summary.missing_rate,
        mean_abs=summary.mean_abs,
        median_abs=summary.median_abs,
        std_abs=summary.std_abs,
        percentile_95_abs=summary.percentile_95_abs,
        max_abs=summary.max_abs,
        min_abs=summary.min_abs,
        rmse=summary.rmse,
        signed_mean=None,
        signed_std=None,
        notes=summary.notes,
    )


def circular_signed_difference_deg(angle_a_deg: float, angle_b_deg: float, *, period_deg: float = 360.0) -> float:
    """
    Shortest wrapped signed difference (angle_a - angle_b) in (-period/2, +period/2].
    """
    if period_deg <= 0.0:
        raise AnnotationValidationError("period_deg must be > 0.")
    a = as_finite_float(angle_a_deg, "angle_a_deg")
    b = as_finite_float(angle_b_deg, "angle_b_deg")
    half = 0.5 * period_deg
    diff = ((a - b + half) % period_deg) - half
    if diff <= -half:
        diff += period_deg
    return diff


@dataclass(frozen=True)
class AngleValidationResult:
    """Circular angular validation statistics comparing algorithmic vs. reference angles."""

    metric_name: str
    period_deg: float
    status_counts: Dict[str, int]
    error_summary: ScalarErrorSummary
    circular_mean_bias_deg: Optional[float]
    notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)


def validate_circular_angles(
    metric_name: str,
    algo_angles_deg: Sequence[Optional[float]],
    ref_angles_deg: Sequence[Optional[float]],
    *,
    algo_statuses: Optional[Sequence[MeasurementStatus]] = None,
    period_deg: float = 360.0,
) -> AngleValidationResult:
    """Validate circular angle pairs using shortest-arc differences and circular bias."""
    if len(algo_angles_deg) != len(ref_angles_deg):
        raise AnnotationValidationError("algo_angles_deg and ref_angles_deg must have equal length.")
    if algo_statuses is not None and len(algo_statuses) != len(algo_angles_deg):
        raise AnnotationValidationError("algo_statuses length must match algo_angles_deg.")

    status_counts: Dict[str, int] = {s.value: 0 for s in MeasurementStatus}
    if algo_statuses is not None:
        for st in algo_statuses:
            status_counts[st.value] = status_counts.get(st.value, 0) + 1

    signed_diffs: List[Optional[float]] = []
    valid_rads: List[float] = []
    for a, b in zip(algo_angles_deg, ref_angles_deg):
        if a is None or b is None:
            signed_diffs.append(None)
        else:
            d = circular_signed_difference_deg(a, b, period_deg=period_deg)
            signed_diffs.append(d)
            valid_rads.append(d * (2.0 * math.pi / period_deg))

    summary = summarize_paired_differences(signed_diffs)
    circ_mean_bias: Optional[float] = None
    if valid_rads:
        mean_sin = sum(math.sin(r) for r in valid_rads) / float(len(valid_rads))
        mean_cos = sum(math.cos(r) for r in valid_rads) / float(len(valid_rads))
        if math.hypot(mean_sin, mean_cos) > 1e-12:
            circ_mean_bias = math.atan2(mean_sin, mean_cos) * (period_deg / (2.0 * math.pi))
        else:
            circ_mean_bias = 0.0

    note: Optional[str] = None
    if MeasurementStatus.EXPERIMENTAL.value in status_counts and status_counts[MeasurementStatus.EXPERIMENTAL.value] > 0:
        note = "Contains EXPERIMENTAL measurements whose clinical interpretation remains unvalidated."

    return AngleValidationResult(
        metric_name=metric_name,
        period_deg=period_deg,
        status_counts=status_counts,
        error_summary=summary,
        circular_mean_bias_deg=circ_mean_bias,
        notes=note,
    )


@dataclass(frozen=True)
class LandmarkValidationResult:
    """Per-landmark-type and pooled Euclidean 3D localization accuracy in canonical mm."""

    per_landmark: Dict[str, ScalarErrorSummary]
    pooled: ScalarErrorSummary

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)


def validate_landmarks(
    algo_landmarks_by_case: Sequence[Mapping[str, Optional[Vec3]]],
    ref_landmarks_by_case: Sequence[Mapping[str, Optional[Vec3]]],
    *,
    landmark_types: Optional[Sequence[str]] = None,
) -> LandmarkValidationResult:
    """Compare algorithmic vs. reference 3D landmarks in canonical DICOM_LPS mm."""
    if len(algo_landmarks_by_case) != len(ref_landmarks_by_case):
        raise AnnotationValidationError("algo_landmarks_by_case and ref_landmarks_by_case must match in length.")

    keys = (
        tuple(landmark_types)
        if landmark_types is not None
        else tuple(lt.value for lt in LandmarkType)
    )
    per_landmark: Dict[str, ScalarErrorSummary] = {}
    pooled_errs: List[Optional[float]] = []

    for key in keys:
        errs: List[Optional[float]] = []
        for algo_map, ref_map in zip(algo_landmarks_by_case, ref_landmarks_by_case):
            pa = algo_map.get(key)
            pr = ref_map.get(key)
            if pa is None or pr is None:
                errs.append(None)
                pooled_errs.append(None)
            else:
                d = vec_norm(vec_sub(pa, pr))
                errs.append(d)
                pooled_errs.append(d)
        per_landmark[key] = summarize_nonnegative_errors(errs)

    return LandmarkValidationResult(
        per_landmark=per_landmark,
        pooled=summarize_nonnegative_errors(pooled_errs),
    )


@dataclass(frozen=True)
class GeometryValidationResult:
    """Glenoid plane & humeral head sphere geometric agreement metrics."""

    glenoid_center_error_mm: ScalarErrorSummary
    glenoid_normal_angular_error_deg: ScalarErrorSummary
    glenoid_plane_rms_diff_mm: ScalarErrorSummary
    humeral_sphere_center_error_mm: ScalarErrorSummary
    humeral_sphere_radius_error_mm: ScalarErrorSummary

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)


def validate_geometry(
    algo_reports: Sequence[ClinicalMorphometryReport],
    ref_geometries: Sequence[ExpertReferenceGeometry],
) -> GeometryValidationResult:
    """Validate 3D glenoid plane center/normal/residuals and humeral sphere center/radius."""
    if len(algo_reports) != len(ref_geometries):
        raise AnnotationValidationError("algo_reports and ref_geometries must have equal length.")

    center_errs: List[Optional[float]] = []
    normal_errs: List[Optional[float]] = []
    rms_diffs: List[Optional[float]] = []
    hum_center_errs: List[Optional[float]] = []
    hum_radius_diffs: List[Optional[float]] = []

    for rep, ref in zip(algo_reports, ref_geometries):
        # Glenoid center
        ac = rep.glenoid.plane.centroid_lps_mm
        rc = ref.glenoid_center_lps_mm
        center_errs.append(vec_norm(vec_sub(ac, rc)) if (ac is not None and rc is not None) else None)

        # Plane outward normal angular error (unsigned 3D angle between unit normals in [0, 180] deg)
        an = rep.glenoid.plane.outward_normal_lps
        rn = ref.glenoid_plane_normal_lps
        if an is not None and rn is not None:
            uan = normalize_vec3(an, name="algo_normal")
            urn = normalize_vec3(rn, name="ref_normal")
            cos_t = max(-1.0, min(1.0, vec_dot(uan, urn)))
            normal_errs.append(math.degrees(math.acos(cos_t)))
        else:
            normal_errs.append(None)

        # Plane fitting RMS residual difference
        arms = rep.glenoid.plane.rms_residual_mm
        rrms = ref.glenoid_plane_rms_mm
        rms_diffs.append((arms - rrms) if (arms is not None and rrms is not None) else None)

        # Humeral sphere center & radius
        ahc = rep.humeral_head.center_lps_mm
        rhc = ref.humeral_head_center_lps_mm
        hum_center_errs.append(vec_norm(vec_sub(ahc, rhc)) if (ahc is not None and rhc is not None) else None)

        ahr = rep.humeral_head.radius_mm
        rhr = ref.humeral_head_radius_mm
        hum_radius_diffs.append((ahr - rhr) if (ahr is not None and rhr is not None) else None)

    return GeometryValidationResult(
        glenoid_center_error_mm=summarize_nonnegative_errors(center_errs),
        glenoid_normal_angular_error_deg=summarize_nonnegative_errors(normal_errs),
        glenoid_plane_rms_diff_mm=summarize_paired_differences(rms_diffs),
        humeral_sphere_center_error_mm=summarize_nonnegative_errors(hum_center_errs),
        humeral_sphere_radius_error_mm=summarize_paired_differences(hum_radius_diffs),
    )


def _subluxation_direction(pct: float, neutral_tol_pct: float) -> str:
    if pct > 50.0 + neutral_tol_pct:
        return "posterior"
    if pct < 50.0 - neutral_tol_pct:
        return "anterior"
    return "centered"


@dataclass(frozen=True)
class SubluxationValidationResult:
    """Validation of scapulohumeral Friedman posterior subluxation index and direction."""

    index_difference_pct: ScalarErrorSummary
    direction_agreement_count: int
    direction_evaluated_count: int
    direction_agreement_rate: Optional[float]
    neutral_band_half_width_pct: float
    missing_reasons: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)


def validate_subluxation(
    algo_reports: Sequence[ClinicalMorphometryReport],
    ref_geometries: Sequence[ExpertReferenceGeometry],
    *,
    neutral_band_half_width_pct: float = 2.0,
) -> SubluxationValidationResult:
    """Compare algorithmic vs. reference subluxation index and categorical direction."""
    if len(algo_reports) != len(ref_geometries):
        raise AnnotationValidationError("algo_reports and ref_geometries must have equal length.")
    if neutral_band_half_width_pct < 0.0:
        raise AnnotationValidationError("neutral_band_half_width_pct must be >= 0.")

    diffs: List[Optional[float]] = []
    agree_cnt = 0
    eval_cnt = 0
    missing_reasons: List[str] = []

    for rep, ref in zip(algo_reports, ref_geometries):
        apct = rep.humeral_subluxation.friedman_posterior_subluxation_pct
        rpct = ref.friedman_posterior_subluxation_pct
        if apct is None or rpct is None:
            diffs.append(None)
            reason = (
                f"{ref.research_case_id}: algo={rep.humeral_subluxation.status.value} "
                f"({rep.humeral_subluxation.failure_reason or 'ok'}), ref_present={rpct is not None}"
            )
            missing_reasons.append(reason)
        else:
            diffs.append(apct - rpct)
            eval_cnt += 1
            if _subluxation_direction(apct, neutral_band_half_width_pct) == _subluxation_direction(
                rpct, neutral_band_half_width_pct
            ):
                agree_cnt += 1

    agree_rate = (agree_cnt / float(eval_cnt)) if eval_cnt > 0 else None
    return SubluxationValidationResult(
        index_difference_pct=summarize_paired_differences(diffs),
        direction_agreement_count=agree_cnt,
        direction_evaluated_count=eval_cnt,
        direction_agreement_rate=agree_rate,
        neutral_band_half_width_pct=neutral_band_half_width_pct,
        missing_reasons=tuple(missing_reasons),
    )


@dataclass(frozen=True)
class BlandAltmanResult:
    """Paired Bland-Altman agreement analysis (rater A - rater B)."""

    computable: bool
    n_paired: int
    n_excluded_missing: int
    mean_bias: Optional[float]
    sd_diff: Optional[float]
    loa_lower: Optional[float]
    loa_upper: Optional[float]
    loa_width: Optional[float]
    minimum_required_pairs: int
    reason_not_computable: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)


def compute_bland_altman(
    values_a: Sequence[Optional[float]],
    values_b: Sequence[Optional[float]],
    *,
    min_pairs: int = _MIN_PAIRED_RELIABILITY_SAMPLES,
) -> BlandAltmanResult:
    """
    Compute paired Bland-Altman bias and 95% Limits of Agreement (bias +/- 1.96 * SD_diff).
    Refuses to fabricate statistics when fewer than `min_pairs` complete pairs exist.
    """
    if len(values_a) != len(values_b):
        raise AnnotationValidationError("values_a and values_b must have equal length.")
    if min_pairs < 2:
        raise AnnotationValidationError("min_pairs must be >= 2.")

    diffs: List[float] = []
    excluded = 0
    for a, b in zip(values_a, values_b):
        if a is None or b is None:
            excluded += 1
        else:
            diffs.append(as_finite_float(a, "value_a") - as_finite_float(b, "value_b"))

    n_paired = len(diffs)
    if n_paired < min_pairs:
        return BlandAltmanResult(
            computable=False,
            n_paired=n_paired,
            n_excluded_missing=excluded,
            mean_bias=None,
            sd_diff=None,
            loa_lower=None,
            loa_upper=None,
            loa_width=None,
            minimum_required_pairs=min_pairs,
            reason_not_computable=(
                f"Insufficient complete paired observations ({n_paired} < {min_pairs}) for Bland-Altman LoA."
            ),
        )

    bias = sum(diffs) / float(n_paired)
    sd = _sample_std(diffs, bias)
    assert sd is not None
    loa_lo = bias - 1.96 * sd
    loa_hi = bias + 1.96 * sd
    return BlandAltmanResult(
        computable=True,
        n_paired=n_paired,
        n_excluded_missing=excluded,
        mean_bias=bias,
        sd_diff=sd,
        loa_lower=loa_lo,
        loa_upper=loa_hi,
        loa_width=loa_hi - loa_lo,
        minimum_required_pairs=min_pairs,
    )


@dataclass(frozen=True)
class ICCResult:
    """Two-way single-measurement ICC(2,1) absolute agreement & ICC(3,1) consistency result."""

    computable: bool
    n_subjects: int
    k_raters: int
    icc_2_1_absolute_agreement: Optional[float]
    icc_3_1_consistency: Optional[float]
    ms_subjects: Optional[float]
    ms_raters: Optional[float]
    ms_error: Optional[float]
    minimum_required_subjects: int
    assumptions_note: str
    reason_not_computable: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)


def compute_icc_two_way(
    matrix_subjects_by_raters: Sequence[Sequence[Optional[float]]],
    *,
    min_subjects: int = _MIN_PAIRED_RELIABILITY_SAMPLES,
) -> ICCResult:
    """
    Compute balanced two-way single-measure ICC(2,1) and ICC(3,1) (Shrout & Fleiss 1979).

    Refuses to compute ICC when:
    - Number of complete subjects < min_subjects
    - Number of raters k < 2
    - Rows have uneven columns or incomplete cells after filtering incomplete subjects
    - Total or between-subject variance is degenerate (MS_subjects == 0 and MS_error == 0)
    """
    if min_subjects < 2:
        raise AnnotationValidationError("min_subjects must be >= 2.")
    assumptions_note = (
        f"Assumes balanced n >= {min_subjects} subjects x k >= 2 fixed/random rater columns with "
        "continuous interval measurements, additive variance, and non-zero between-subject variance."
    )
    if not matrix_subjects_by_raters:
        return ICCResult(
            computable=False,
            n_subjects=0,
            k_raters=0,
            icc_2_1_absolute_agreement=None,
            icc_3_1_consistency=None,
            ms_subjects=None,
            ms_raters=None,
            ms_error=None,
            minimum_required_subjects=min_subjects,
            assumptions_note=assumptions_note,
            reason_not_computable="Empty observation matrix.",
        )

    col_lengths = {len(row) for row in matrix_subjects_by_raters}
    if len(col_lengths) != 1:
        raise AnnotationValidationError("All rows in ICC observation matrix must have identical rater count.")
    k = next(iter(col_lengths))
    if k < 2:
        return ICCResult(
            computable=False,
            n_subjects=len(matrix_subjects_by_raters),
            k_raters=k,
            icc_2_1_absolute_agreement=None,
            icc_3_1_consistency=None,
            ms_subjects=None,
            ms_raters=None,
            ms_error=None,
            minimum_required_subjects=min_subjects,
            assumptions_note=assumptions_note,
            reason_not_computable=f"ICC requires at least 2 rater/session columns (got k={k}).",
        )

    complete_rows: List[Tuple[float, ...]] = []
    for r_idx, row in enumerate(matrix_subjects_by_raters):
        if any(cell is None for cell in row):
            continue
        complete_rows.append(tuple(as_finite_float(cell, f"icc[{r_idx}][{c}]") for c, cell in enumerate(row)))

    n = len(complete_rows)
    if n < min_subjects:
        return ICCResult(
            computable=False,
            n_subjects=n,
            k_raters=k,
            icc_2_1_absolute_agreement=None,
            icc_3_1_consistency=None,
            ms_subjects=None,
            ms_raters=None,
            ms_error=None,
            minimum_required_subjects=min_subjects,
            assumptions_note=assumptions_note,
            reason_not_computable=(
                f"Insufficient complete subjects ({n} < {min_subjects}) for reliable ICC estimation."
            ),
        )

    grand_mean = sum(val for row in complete_rows for val in row) / float(n * k)
    subj_means = [sum(row) / float(k) for row in complete_rows]
    rater_means = [sum(complete_rows[i][j] for i in range(n)) / float(n) for j in range(k)]

    ss_subjects = k * sum((sm - grand_mean) ** 2 for sm in subj_means)
    ss_raters = n * sum((rm - grand_mean) ** 2 for rm in rater_means)
    ss_total = sum((complete_rows[i][j] - grand_mean) ** 2 for i in range(n) for j in range(k))
    ss_error = max(0.0, ss_total - ss_subjects - ss_raters)

    if ss_subjects <= 1e-12:
        return ICCResult(
            computable=False,
            n_subjects=n,
            k_raters=k,
            icc_2_1_absolute_agreement=None,
            icc_3_1_consistency=None,
            ms_subjects=0.0,
            ms_raters=ss_raters / float(k - 1),
            ms_error=ss_error / float((n - 1) * (k - 1)),
            minimum_required_subjects=min_subjects,
            assumptions_note=assumptions_note,
            reason_not_computable="Zero between-subject variance (all subjects have identical mean); ICC is undefined.",
        )

    ms_r = ss_subjects / float(n - 1)
    ms_c = ss_raters / float(k - 1)
    ms_e = ss_error / float((n - 1) * (k - 1))

    denom_3_1 = ms_r + (k - 1) * ms_e
    denom_2_1 = ms_r + (k - 1) * ms_e + (float(k) / float(n)) * (ms_c - ms_e)

    icc_3_1 = ((ms_r - ms_e) / denom_3_1) if abs(denom_3_1) > 1e-15 else None
    icc_2_1 = ((ms_r - ms_e) / denom_2_1) if abs(denom_2_1) > 1e-15 else None

    return ICCResult(
        computable=(icc_2_1 is not None and icc_3_1 is not None),
        n_subjects=n,
        k_raters=k,
        icc_2_1_absolute_agreement=icc_2_1,
        icc_3_1_consistency=icc_3_1,
        ms_subjects=ms_r,
        ms_raters=ms_c,
        ms_error=ms_e,
        minimum_required_subjects=min_subjects,
        assumptions_note=assumptions_note,
    )


@dataclass(frozen=True)
class ReliabilityAssessment:
    """Complete intra-rater or inter-rater reliability assessment for one scalar metric."""

    comparison_kind: str  # "intra_rater" or "inter_rater"
    metric_name: str
    rater_or_session_labels: Tuple[str, ...]
    n_cases_total: int
    n_complete_cases: int
    n_missing_cases: int
    bland_altman: Optional[BlandAltmanResult]
    icc: ICCResult

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)


def evaluate_rater_reliability(
    *,
    comparison_kind: str,
    metric_name: str,
    rater_or_session_labels: Sequence[str],
    observations_matrix: Sequence[Sequence[Optional[float]]],
    min_samples: int = _MIN_PAIRED_RELIABILITY_SAMPLES,
) -> ReliabilityAssessment:
    """
    Evaluate intra-rater or inter-rater reliability (Bland-Altman for k=2 + two-way ICC).
    """
    if comparison_kind not in {"intra_rater", "inter_rater"}:
        raise AnnotationValidationError("comparison_kind must be 'intra_rater' or 'inter_rater'.")
    labels = tuple(rater_or_session_labels)
    if len(labels) < 2:
        raise AnnotationValidationError("At least 2 rater or session labels are required.")

    n_total = len(observations_matrix)
    complete_cnt = sum(1 for row in observations_matrix if len(row) == len(labels) and all(v is not None for v in row))
    n_missing = n_total - complete_cnt

    bland: Optional[BlandAltmanResult] = None
    if len(labels) == 2 and observations_matrix:
        col_a = [row[0] for row in observations_matrix]
        col_b = [row[1] for row in observations_matrix]
        bland = compute_bland_altman(col_a, col_b, min_pairs=min_samples)

    icc = compute_icc_two_way(observations_matrix, min_subjects=min_samples)

    return ReliabilityAssessment(
        comparison_kind=comparison_kind,
        metric_name=metric_name,
        rater_or_session_labels=labels,
        n_cases_total=n_total,
        n_complete_cases=complete_cnt,
        n_missing_cases=n_missing,
        bland_altman=bland,
        icc=icc,
    )


@dataclass(frozen=True)
class MorphometryStudyValidation:
    """Complete cross-case validation summary comparing algorithmic vs. expert reference runs."""

    num_cases: int
    compatible_case_count: int
    compatibility_issues: Tuple[str, ...]
    landmark_validation: LandmarkValidationResult
    geometry_validation: GeometryValidationResult
    plane_version_validation: AngleValidationResult
    plane_inclination_validation: AngleValidationResult
    friedman_version_validation: AngleValidationResult
    maurer_beta_validation: AngleValidationResult
    subluxation_validation: SubluxationValidationResult

    def to_dict(self) -> Dict[str, Any]:
        return serialize_dataclass(self)


def validate_morphometry_study(
    algo_reports: Sequence[ClinicalMorphometryReport],
    ref_geometries: Sequence[ExpertReferenceGeometry],
    *,
    expert_bundles: Optional[Sequence[Any]] = None,
    algo_landmarks_by_case: Optional[Sequence[Mapping[str, Optional[Vec3]]]] = None,
) -> MorphometryStudyValidation:
    """
    Run full landmark, geometry, angle, subluxation, and status-preservation validation
    across paired cases.
    """
    if len(algo_reports) != len(ref_geometries):
        raise AnnotationValidationError("algo_reports and ref_geometries must have equal length.")
    if expert_bundles is not None and len(expert_bundles) != len(algo_reports):
        raise AnnotationValidationError("expert_bundles length must match algo_reports.")
    if algo_landmarks_by_case is not None and len(algo_landmarks_by_case) != len(algo_reports):
        raise AnnotationValidationError("algo_landmarks_by_case length must match algo_reports.")

    compat_cnt = 0
    compat_issues: List[str] = []
    if expert_bundles is not None:
        for idx, (eb, rep) in enumerate(zip(expert_bundles, algo_reports)):
            res = verify_report_compatibility(eb, rep)
            if res.compatible:
                compat_cnt += 1
            else:
                compat_issues.extend(f"case[{idx}]: {msg}" for msg in res.issues)
    else:
        compat_cnt = len(algo_reports)

    if algo_landmarks_by_case is not None:
        ref_lm_maps = [ref.landmarks_lps_mm for ref in ref_geometries]
        lm_val = validate_landmarks(algo_landmarks_by_case, ref_lm_maps)
    else:
        algo_center_maps: List[Dict[str, Optional[Vec3]]] = []
        ref_center_maps: List[Dict[str, Optional[Vec3]]] = []
        for rep, ref in zip(algo_reports, ref_geometries):
            algo_center_maps.append(
                {
                    LandmarkType.GLENOID_CENTER.value: rep.glenoid.plane.centroid_lps_mm,
                    LandmarkType.HUMERAL_HEAD_CENTER.value: rep.humeral_head.center_lps_mm,
                }
            )
            ref_center_maps.append(
                {
                    LandmarkType.GLENOID_CENTER.value: ref.landmarks_lps_mm.get(LandmarkType.GLENOID_CENTER.value)
                    or ref.glenoid_center_lps_mm,
                    LandmarkType.HUMERAL_HEAD_CENTER.value: ref.landmarks_lps_mm.get(
                        LandmarkType.HUMERAL_HEAD_CENTER.value
                    )
                    or ref.humeral_head_center_lps_mm,
                }
            )

        lm_val = validate_landmarks(
            algo_center_maps,
            ref_center_maps,
            landmark_types=(LandmarkType.GLENOID_CENTER.value, LandmarkType.HUMERAL_HEAD_CENTER.value),
        )
    geom_val = validate_geometry(algo_reports, ref_geometries)

    pv_val = validate_circular_angles(
        "plane_version_deg",
        [r.glenoid.plane_version_deg.value for r in algo_reports],
        [ref.glenoid_plane_version_deg for ref in ref_geometries],
        algo_statuses=[r.glenoid.plane_version_deg.status for r in algo_reports],
    )
    pi_val = validate_circular_angles(
        "plane_inclination_deg",
        [r.glenoid.plane_inclination_deg.value for r in algo_reports],
        [ref.glenoid_plane_inclination_deg for ref in ref_geometries],
        algo_statuses=[r.glenoid.plane_inclination_deg.status for r in algo_reports],
    )
    fv_val = validate_circular_angles(
        "friedman_version_deg",
        [r.glenoid.friedman_version_deg.value for r in algo_reports],
        [ref.friedman_version_deg for ref in ref_geometries],
        algo_statuses=[r.glenoid.friedman_version_deg.status for r in algo_reports],
    )
    mb_val = validate_circular_angles(
        "maurer_beta_deg",
        [r.glenoid.maurer_beta_deg.value for r in algo_reports],
        [ref.maurer_beta_deg for ref in ref_geometries],
        algo_statuses=[r.glenoid.maurer_beta_deg.status for r in algo_reports],
    )
    sub_val = validate_subluxation(algo_reports, ref_geometries)

    return MorphometryStudyValidation(
        num_cases=len(algo_reports),
        compatible_case_count=compat_cnt,
        compatibility_issues=tuple(compat_issues),
        landmark_validation=lm_val,
        geometry_validation=geom_val,
        plane_version_validation=pv_val,
        plane_inclination_validation=pi_val,
        friedman_version_validation=fv_val,
        maurer_beta_validation=mb_val,
        subluxation_validation=sub_val,
    )
