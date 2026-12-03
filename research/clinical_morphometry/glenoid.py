"""
Glenoid morphometry estimation in verified DICOM_LPS millimetres.

Implements:
- Glenoid center & TLS/PCA best-fit plane estimation (point cloud or triangle-area weighted)
- Explicit outward normal orientation (via ScapularFrame lateral axis or outward reference point;
  never guesses normal sign from arbitrary mesh axes)
- 3D plane-based glenoid version and inclination (reusing compute_glenoid_orientation)
- Friedman glenoid version (strictly gated on Trigonum Scapulae + anterior/posterior glenoid rim)
- Maurer beta angle (strictly gated on ScapularFrame + supraspinatus fossa medial/lateral landmarks)
- Surface fitting residuals, eigenvalue conditioning, and geometric quality indicators
"""

from __future__ import annotations

import math
from typing import Any, List, Optional, Sequence, Tuple

from research.round9_ate_ablation.geometry import (
    GeometryValidationError,
    ScapularFrame,
    compute_glenoid_orientation,
)
from research.round9_ate_ablation.se3 import (
    normalize_vec3,
    validate_vec3,
    vec_cross,
    vec_dot,
    vec_norm,
    vec_scale,
    vec_sub,
)

from .coordinate_frames import (
    AnatomicalLandmarkSet,
    as_positive_float,
    jacobi_symmetric_eigen,
    project_vector_onto_plane,
)
from .result_types import (
    GeometricQuality,
    GlenoidMorphometryResult,
    GlenoidPlaneResult,
    MeasurementStatus,
    MorphometryValidationError,
    ScalarMeasurementResult,
    Vec3,
)

_MIN_GLENOID_POINTS = 3
_MIN_SPAN_STD_MM = 0.5
_MAX_PLANARITY_AMBIGUITY_RATIO = 0.65
_MIN_OUTWARD_NORMAL_ALIGNMENT_COS = 1e-3


def _triangle_weighted_moments(
    points: Tuple[Vec3, ...],
    faces: Sequence[Sequence[int]],
) -> Optional[Tuple[Vec3, Tuple[Tuple[float, float, float], ...], float, Tuple[Tuple[float, Vec3, Vec3, Vec3], ...], int]]:
    """
    Compute exact area-weighted surface centroid and covariance matrix over mesh triangles.
    Returns (centroid, cov, total_area, active_tri_records, active_vertex_count) or None if degenerate.
    """
    total_area = 0.0
    weighted_sum = [0.0, 0.0, 0.0]
    tri_records: List[Tuple[float, Vec3, Vec3, Vec3, Vec3]] = []
    active_vertices: set[int] = set()

    n_pts = len(points)
    for f_idx, face in enumerate(faces):
        if len(face) != 3 or any(isinstance(i, bool) or not isinstance(i, int) for i in face):
            raise MorphometryValidationError(f"faces[{f_idx}] must contain 3 integer vertex indices.")
        ia, ib, ic = face
        if ia < 0 or ib < 0 or ic < 0 or ia >= n_pts or ib >= n_pts or ic >= n_pts:
            raise MorphometryValidationError(f"faces[{f_idx}] references out-of-range vertex index.")
        pa, pb, pc = points[ia], points[ib], points[ic]
        ab = vec_sub(pb, pa)
        ac = vec_sub(pc, pa)
        area = 0.5 * vec_norm(vec_cross(ab, ac))
        if area <= 1e-12:
            continue
        centroid_t = (
            (pa[0] + pb[0] + pc[0]) / 3.0,
            (pa[1] + pb[1] + pc[1]) / 3.0,
            (pa[2] + pb[2] + pc[2]) / 3.0,
        )
        total_area += area
        weighted_sum[0] += area * centroid_t[0]
        weighted_sum[1] += area * centroid_t[1]
        weighted_sum[2] += area * centroid_t[2]
        tri_records.append((area, centroid_t, pa, pb, pc))
        active_vertices.update((ia, ib, ic))

    if total_area <= 1e-12 or not tri_records:
        return None

    mean: Vec3 = (
        weighted_sum[0] / total_area,
        weighted_sum[1] / total_area,
        weighted_sum[2] / total_area,
    )
    cov = [[0.0, 0.0, 0.0] for _ in range(3)]
    for area, ct, pa, pb, pc in tri_records:
        dm = vec_sub(ct, mean)
        va = vec_sub(pa, ct)
        vb = vec_sub(pb, ct)
        vc = vec_sub(pc, ct)
        for r in range(3):
            for c in range(r, 3):
                intra = (va[r] * va[c] + vb[r] * vb[c] + vc[r] * vc[c]) / 12.0
                val = area * (intra + dm[r] * dm[c])
                cov[r][c] += val
                if r != c:
                    cov[c][r] += val

    cov_norm = tuple(tuple(cov[r][c] / total_area for c in range(3)) for r in range(3))
    active_tris = tuple((area, pa, pb, pc) for area, _, pa, pb, pc in tri_records)
    return mean, cov_norm, total_area, active_tris, len(active_vertices)


def _triangle_mean_abs_distance(da: float, db: float, dc: float) -> float:
    """Exact area-averaged |h| of a linear function with vertex heights (da, db, dc) on a triangle."""
    a, b, c = sorted((da, db, dc))
    if a >= 0.0 or c <= 0.0:
        return (abs(a) + abs(b) + abs(c)) / 3.0
    if b >= 0.0:
        f = (-a / (b - a)) * (-a / (c - a))
        neg_part = f * (abs(a) / 3.0)
        return (a + b + c) / 3.0 + 2.0 * neg_part
    f = (c / (c - a)) * (c / (c - b))
    pos_part = f * (c / 3.0)
    return 2.0 * pos_part - (a + b + c) / 3.0


def _point_cloud_moments(points: Tuple[Vec3, ...]) -> Tuple[Vec3, Tuple[Tuple[float, float, float], ...]]:
    n = float(len(points))
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    mz = sum(p[2] for p in points) / n
    mean: Vec3 = (mx, my, mz)
    cov = [[0.0, 0.0, 0.0] for _ in range(3)]
    for p in points:
        dx, dy, dz = p[0] - mx, p[1] - my, p[2] - mz
        dv = (dx, dy, dz)
        for r in range(3):
            for c in range(r, 3):
                cov[r][c] += dv[r] * dv[c]
    for r in range(3):
        for c in range(r + 1, 3):
            cov[c][r] = cov[r][c]
    cov_norm = tuple(tuple(cov[r][c] / n for c in range(3)) for r in range(3))
    return mean, cov_norm


def fit_glenoid_plane(
    glenoid_surface_points_lps_mm: Optional[Sequence[Sequence[Any]]] = None,
    *,
    faces: Optional[Sequence[Sequence[int]]] = None,
    scapular_frame: Optional[ScapularFrame] = None,
    outward_reference_point_lps_mm: Optional[Sequence[Any]] = None,
    landmark_glenoid_center_lps_mm: Optional[Sequence[Any]] = None,
    using_discrete_rim_landmarks_only: bool = False,
) -> GlenoidPlaneResult:
    """
    Estimate glenoid center and best-fit plane via total-least-squares PCA.

    Sign ambiguity resolution:
    - Never guesses sign from arbitrary eigenvector orientation or CT global axes.
    - Uses `scapular_frame.lateral_axis_lps` when available, or `outward_reference_point_lps_mm`
      (e.g., humeral head center). Without either, normal sign is NOT_COMPUTABLE.
    """
    if scapular_frame is not None and not isinstance(scapular_frame, ScapularFrame):
        raise MorphometryValidationError("scapular_frame must be a validated ScapularFrame or None.")
    if scapular_frame is not None:
        try:
            scapular_frame.verify_inverse_consistency(tol=1e-10)
        except GeometryValidationError as exc:
            raise MorphometryValidationError(str(exc)) from exc

    outward_ref: Optional[Vec3] = None
    if outward_reference_point_lps_mm is not None:
        outward_ref = validate_vec3(outward_reference_point_lps_mm, "outward_reference_point_lps_mm")

    lm_center: Optional[Vec3] = None
    if landmark_glenoid_center_lps_mm is not None:
        lm_center = validate_vec3(landmark_glenoid_center_lps_mm, "landmark_glenoid_center_lps_mm")

    if glenoid_surface_points_lps_mm is None:
        return GlenoidPlaneResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.UNAVAILABLE,
            point_count=0,
            centroid_lps_mm=None,
            outward_normal_lps=None,
            normal_orientation_source=None,
            eigenvalues_mm2=None,
            principal_spans_mm=None,
            planarity_ratio=None,
            rms_residual_mm=None,
            mean_abs_residual_mm=None,
            max_abs_residual_mm=None,
            signed_residual_bias_mm=None,
            area_weighted=False,
            missing_inputs=("glenoid_surface_points_lps_mm",),
            failure_reason="No glenoid surface or rim points were provided for plane fitting.",
        )

    pts = tuple(validate_vec3(p, f"glenoid_surface_points_lps_mm[{idx}]") for idx, p in enumerate(glenoid_surface_points_lps_mm))
    n_pts = len(pts)
    if n_pts < _MIN_GLENOID_POINTS:
        return GlenoidPlaneResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.DEGENERATE,
            point_count=n_pts,
            centroid_lps_mm=None,
            outward_normal_lps=None,
            normal_orientation_source=None,
            eigenvalues_mm2=None,
            principal_spans_mm=None,
            planarity_ratio=None,
            rms_residual_mm=None,
            mean_abs_residual_mm=None,
            max_abs_residual_mm=None,
            signed_residual_bias_mm=None,
            area_weighted=False,
            missing_inputs=("at_least_3_non_collinear_glenoid_points",),
            failure_reason=f"Glenoid plane fit requires >= {_MIN_GLENOID_POINTS} points (got {n_pts}).",
        )

    area_weighted = False
    active_tris: Optional[Tuple[Tuple[float, Vec3, Vec3, Vec3], ...]] = None
    total_tri_area = 0.0
    if faces is not None and len(faces) > 0:
        tri_result = _triangle_weighted_moments(pts, faces)
        if tri_result is None:
            return GlenoidPlaneResult(
                status=MeasurementStatus.NOT_COMPUTABLE,
                quality=GeometricQuality.DEGENERATE,
                point_count=n_pts,
                centroid_lps_mm=None,
                outward_normal_lps=None,
                normal_orientation_source=None,
                eigenvalues_mm2=None,
                principal_spans_mm=None,
                planarity_ratio=None,
                rms_residual_mm=None,
                mean_abs_residual_mm=None,
                max_abs_residual_mm=None,
                signed_residual_bias_mm=None,
                area_weighted=True,
                failure_reason="All glenoid mesh triangles have near-zero surface area.",
            )
        centroid, cov, total_tri_area, active_tris, n_pts = tri_result
        area_weighted = True
    else:
        centroid, cov = _point_cloud_moments(pts)

    eigvals, eigvecs = jacobi_symmetric_eigen(cov, dim=3)
    lam1 = max(0.0, eigvals[0])
    lam2 = max(0.0, eigvals[1])
    lam3 = max(0.0, eigvals[2])
    spans = (math.sqrt(lam1), math.sqrt(lam2), math.sqrt(lam3))

    if spans[2] < _MIN_SPAN_STD_MM or spans[1] < _MIN_SPAN_STD_MM or lam2 <= 1e-12:
        return GlenoidPlaneResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.DEGENERATE,
            point_count=n_pts,
            centroid_lps_mm=centroid,
            outward_normal_lps=None,
            normal_orientation_source=None,
            eigenvalues_mm2=(lam1, lam2, lam3),
            principal_spans_mm=spans,
            planarity_ratio=None,
            rms_residual_mm=None,
            mean_abs_residual_mm=None,
            max_abs_residual_mm=None,
            signed_residual_bias_mm=None,
            area_weighted=area_weighted,
            failure_reason=(
                "Glenoid points are collinear or collapsed in extent "
                f"(minor/major planar std={spans[1]:.3f}, {spans[2]:.3f} mm < {_MIN_SPAN_STD_MM} mm)."
            ),
        )

    planarity_ratio = lam1 / lam2
    if planarity_ratio > _MAX_PLANARITY_AMBIGUITY_RATIO:
        return GlenoidPlaneResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.DEGENERATE,
            point_count=n_pts,
            centroid_lps_mm=centroid,
            outward_normal_lps=None,
            normal_orientation_source=None,
            eigenvalues_mm2=(lam1, lam2, lam3),
            principal_spans_mm=spans,
            planarity_ratio=planarity_ratio,
            rms_residual_mm=None,
            mean_abs_residual_mm=None,
            max_abs_residual_mm=None,
            signed_residual_bias_mm=None,
            area_weighted=area_weighted,
            failure_reason=(
                f"Point cloud is non-planar / isotropic blob (lambda1/lambda2={planarity_ratio:.3f} > "
                f"{_MAX_PLANARITY_AMBIGUITY_RATIO}); plane normal orientation is ill-conditioned."
            ),
        )

    raw_normal = normalize_vec3((eigvecs[0][0], eigvecs[1][0], eigvecs[2][0]), name="plane_normal")

    # Resolve outward sign explicitly without ever assuming CT global axes.
    orientation_source: Optional[str] = None
    outward_normal: Optional[Vec3] = None

    if scapular_frame is not None:
        align = vec_dot(raw_normal, scapular_frame.lateral_axis_lps)
        if abs(align) <= _MIN_OUTWARD_NORMAL_ALIGNMENT_COS:
            return GlenoidPlaneResult(
                status=MeasurementStatus.NOT_COMPUTABLE,
                quality=GeometricQuality.DEGENERATE,
                point_count=n_pts,
                centroid_lps_mm=centroid,
                outward_normal_lps=None,
                normal_orientation_source=None,
                eigenvalues_mm2=(lam1, lam2, lam3),
                principal_spans_mm=spans,
                planarity_ratio=planarity_ratio,
                rms_residual_mm=None,
                mean_abs_residual_mm=None,
                max_abs_residual_mm=None,
                signed_residual_bias_mm=None,
                area_weighted=area_weighted,
                failure_reason=(
                    "Fitted glenoid plane normal is nearly orthogonal to scapular Friedman lateral axis; "
                    "surface patch does not represent a glenoid articular face."
                ),
            )
        outward_normal = raw_normal if align > 0.0 else vec_scale(raw_normal, -1.0)
        orientation_source = "scapular_frame_lateral_axis"
    elif outward_ref is not None:
        out_vec = vec_sub(outward_ref, centroid)
        if vec_norm(out_vec) <= 1e-6:
            return GlenoidPlaneResult(
                status=MeasurementStatus.NOT_COMPUTABLE,
                quality=GeometricQuality.DEGENERATE,
                point_count=n_pts,
                centroid_lps_mm=centroid,
                outward_normal_lps=None,
                normal_orientation_source=None,
                eigenvalues_mm2=(lam1, lam2, lam3),
                principal_spans_mm=spans,
                planarity_ratio=planarity_ratio,
                rms_residual_mm=None,
                mean_abs_residual_mm=None,
                max_abs_residual_mm=None,
                signed_residual_bias_mm=None,
                area_weighted=area_weighted,
                failure_reason="outward_reference_point_lps_mm coincides with fitted glenoid centroid.",
            )
        out_dir = normalize_vec3(out_vec, name="outward_ref_dir")
        align = vec_dot(raw_normal, out_dir)
        if abs(align) <= _MIN_OUTWARD_NORMAL_ALIGNMENT_COS:
            return GlenoidPlaneResult(
                status=MeasurementStatus.NOT_COMPUTABLE,
                quality=GeometricQuality.DEGENERATE,
                point_count=n_pts,
                centroid_lps_mm=centroid,
                outward_normal_lps=None,
                normal_orientation_source=None,
                eigenvalues_mm2=(lam1, lam2, lam3),
                principal_spans_mm=spans,
                planarity_ratio=planarity_ratio,
                rms_residual_mm=None,
                mean_abs_residual_mm=None,
                max_abs_residual_mm=None,
                signed_residual_bias_mm=None,
                area_weighted=area_weighted,
                failure_reason="Fitted glenoid plane normal is orthogonal to outward reference vector.",
            )
        outward_normal = raw_normal if align > 0.0 else vec_scale(raw_normal, -1.0)
        orientation_source = "outward_reference_point"
    else:
        return GlenoidPlaneResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.POOR,
            point_count=n_pts,
            centroid_lps_mm=centroid,
            outward_normal_lps=None,
            normal_orientation_source=None,
            eigenvalues_mm2=(lam1, lam2, lam3),
            principal_spans_mm=spans,
            planarity_ratio=planarity_ratio,
            rms_residual_mm=None,
            mean_abs_residual_mm=None,
            max_abs_residual_mm=None,
            signed_residual_bias_mm=None,
            area_weighted=area_weighted,
            missing_inputs=("scapular_frame or outward_reference_point_lps_mm",),
            failure_reason=(
                "PCA plane normal sign (+/-) cannot be determined without ScapularFrame "
                "or an explicit outward reference point."
            ),
        )

    if area_weighted and active_tris is not None and total_tri_area > 0.0:
        ms_sum = 0.0
        abs_sum = 0.0
        bias_sum = 0.0
        max_abs = 0.0
        for area, pa, pb, pc in active_tris:
            da = vec_dot(vec_sub(pa, centroid), outward_normal)
            db = vec_dot(vec_sub(pb, centroid), outward_normal)
            dc = vec_dot(vec_sub(pc, centroid), outward_normal)
            tri_ms = (da * da + db * db + dc * dc + da * db + db * dc + dc * da) / 6.0
            tri_abs = _triangle_mean_abs_distance(da, db, dc)
            tri_mean = (da + db + dc) / 3.0
            ms_sum += area * tri_ms
            abs_sum += area * tri_abs
            bias_sum += area * tri_mean
            max_abs = max(max_abs, abs(da), abs(db), abs(dc))
        rms = math.sqrt(max(0.0, ms_sum / total_tri_area))
        mean_abs = abs_sum / total_tri_area
        bias = bias_sum / total_tri_area
    else:
        signed_dists = [vec_dot(vec_sub(p, centroid), outward_normal) for p in pts]
        abs_dists = [abs(d) for d in signed_dists]
        rms = math.sqrt(sum(d * d for d in signed_dists) / n_pts)
        mean_abs = sum(abs_dists) / n_pts
        max_abs = max(abs_dists)
        bias = sum(signed_dists) / n_pts

    discrepancy = vec_norm(vec_sub(centroid, lm_center)) if lm_center is not None else None

    assumptions: List[str] = []
    if using_discrete_rim_landmarks_only:
        assumptions.append("Plane fitted through discrete glenoid rim landmarks rather than subchondral surface mesh.")
    elif not area_weighted:
        assumptions.append("Point-cloud centroid/PCA assumes approximately uniform sampling density over the glenoid ROI.")
    if orientation_source == "outward_reference_point":
        assumptions.append("Outward normal sign oriented toward explicit outward reference point without ScapularFrame.")

    if rms <= 2.0 and n_pts >= 10 and not using_discrete_rim_landmarks_only:
        quality = GeometricQuality.GOOD
    elif rms <= 4.0 and n_pts >= 4:
        quality = GeometricQuality.FAIR
    else:
        quality = GeometricQuality.POOR

    status = (
        MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS
        if (assumptions or quality == GeometricQuality.POOR)
        else MeasurementStatus.COMPUTED
    )

    return GlenoidPlaneResult(
        status=status,
        quality=quality,
        point_count=n_pts,
        centroid_lps_mm=centroid,
        outward_normal_lps=outward_normal,
        normal_orientation_source=orientation_source,
        eigenvalues_mm2=(lam1, lam2, lam3),
        principal_spans_mm=spans,
        planarity_ratio=planarity_ratio,
        rms_residual_mm=rms,
        mean_abs_residual_mm=mean_abs,
        max_abs_residual_mm=max_abs,
        signed_residual_bias_mm=bias,
        area_weighted=area_weighted,
        landmark_centroid_discrepancy_mm=discrepancy,
        assumptions=tuple(assumptions),
    )


def compute_friedman_version(
    landmarks: AnatomicalLandmarkSet,
    scapular_frame: Optional[ScapularFrame],
    *,
    min_ap_span_mm: float = 2.0,
) -> ScalarMeasurementResult:
    """
    Compute 3D glenoid-referenced Friedman axial version relative to the Friedman axis
    (Trigonum Scapulae -> Glenoid Center), projected onto the ScapularFrame axial plane
    orthogonal to the glenoid S-I axis.

    Formula:
      c = glenoid_anterior_mm - glenoid_posterior_mm
      Project c into scapular axial plane: (c_lat, c_ant).
      Outward axial normal to rim chord = (c_ant, -c_lat).
      version_deg = degrees(atan2(-c_lat, c_ant)).
      Positive = anteversion; Negative = retroversion.
    """
    if not isinstance(landmarks, AnatomicalLandmarkSet):
        raise MorphometryValidationError("landmarks must be an AnatomicalLandmarkSet instance.")
    if scapular_frame is not None:
        if not isinstance(scapular_frame, ScapularFrame):
            raise MorphometryValidationError("scapular_frame must be a validated ScapularFrame or None.")
        try:
            scapular_frame.verify_inverse_consistency(tol=1e-10)
        except GeometryValidationError as exc:
            raise MorphometryValidationError(str(exc)) from exc
    min_span = as_positive_float(min_ap_span_mm, "min_ap_span_mm")

    formula = "atan2(-c_lat, c_ant) where c = glenoid_anterior_mm - glenoid_posterior_mm in ScapularFrame"
    sign_conv = "Positive = anteversion (anteriorly tilted outward normal); Negative = retroversion"

    missing: List[str] = list(landmarks.missing_for_scapular_frame())
    if landmarks.glenoid_anterior_mm is None:
        missing.append("glenoid_anterior_mm")
    if landmarks.glenoid_posterior_mm is None:
        missing.append("glenoid_posterior_mm")

    if scapular_frame is None or missing:
        return ScalarMeasurementResult(
            name="friedman_version_deg",
            status=MeasurementStatus.NOT_COMPUTABLE,
            value=None,
            unit="deg",
            sign_convention=sign_conv,
            formula_summary=formula,
            missing_inputs=tuple(dict.fromkeys(missing)) or ("valid_scapular_frame",),
            notes=(
                "Friedman version requires Trigonum Scapulae, Glenoid center/S-I poles, "
                "and explicit Anterior/Posterior glenoid rim landmarks; never substitutes Scapular Spine."
            ),
        )

    rim_vec = vec_sub(landmarks.glenoid_anterior_mm, landmarks.glenoid_posterior_mm)
    rim_scap = scapular_frame.direction_to_scap(rim_vec)
    c_lat = rim_scap[0]
    c_ant = scapular_frame.anterior_sign * rim_scap[1]
    axial_len = math.hypot(c_lat, c_ant)
    if axial_len < min_span:
        return ScalarMeasurementResult(
            name="friedman_version_deg",
            status=MeasurementStatus.NOT_COMPUTABLE,
            value=None,
            unit="deg",
            sign_convention=sign_conv,
            formula_summary=formula,
            notes=(
                f"Anterior-posterior glenoid rim axial span ({axial_len:.3f} mm) is below "
                f"minimum threshold ({min_span:.2f} mm)."
            ),
        )
    if c_ant <= 0.0:
        return ScalarMeasurementResult(
            name="friedman_version_deg",
            status=MeasurementStatus.NOT_COMPUTABLE,
            value=None,
            unit="deg",
            sign_convention=sign_conv,
            formula_summary=formula,
            notes="glenoid_anterior_mm does not lie anterior to glenoid_posterior_mm in ScapularFrame.",
        )

    version_deg = math.degrees(math.atan2(-c_lat, c_ant))
    return ScalarMeasurementResult(
        name="friedman_version_deg",
        status=MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS,
        value=version_deg,
        unit="deg",
        sign_convention=sign_conv,
        formula_summary=formula,
        assumptions=(
            "Projected onto ScapularFrame axial plane orthogonal to glenoid S-I axis rather than a "
            "clinician-reformatted 2D mid-glenoid CT slice or inferior-angle scapular-body axial plane.",
        ),
    )


def compute_maurer_beta_angle(
    landmarks: AnatomicalLandmarkSet,
    scapular_frame: Optional[ScapularFrame],
) -> ScalarMeasurementResult:
    """
    Compute Maurer beta angle surrogate between the supraspinatus fossa floor line
    (lateral -> medial) and the glenoid superior-inferior line (inferior -> superior)
    projected onto the ScapularFrame coronal plane (X_scap, Z_scap).

    Status policy:
    - Marked EXPERIMENTAL because supraspinatus fossa floor landmarks are not yet part of
      ShoulderTwin's validated clinical annotation protocol, and projecting onto a
      glenoid-derived ScapularFrame (rather than a scapular-body coronal reformatted slice)
      requires independent clinical/anatomical validation.
    """
    if not isinstance(landmarks, AnatomicalLandmarkSet):
        raise MorphometryValidationError("landmarks must be an AnatomicalLandmarkSet instance.")
    if scapular_frame is not None:
        if not isinstance(scapular_frame, ScapularFrame):
            raise MorphometryValidationError("scapular_frame must be a validated ScapularFrame or None.")
        try:
            scapular_frame.verify_inverse_consistency(tol=1e-10)
        except GeometryValidationError as exc:
            raise MorphometryValidationError(str(exc)) from exc

    formula = "acos(dot(u_fossa_lat_to_med, v_glenoid_inf_to_sup)) in ScapularFrame coronal plane (X_scap, Z_scap)"
    sign_conv = "beta = 90 deg neutral; < 90 deg superior inclination; > 90 deg inferior inclination"

    missing: List[str] = list(landmarks.missing_for_scapular_frame())
    if landmarks.supraspinatus_fossa_medial_mm is None:
        missing.append("supraspinatus_fossa_medial_mm")
    if landmarks.supraspinatus_fossa_lateral_mm is None:
        missing.append("supraspinatus_fossa_lateral_mm")

    if scapular_frame is None or missing:
        return ScalarMeasurementResult(
            name="maurer_beta_deg",
            status=MeasurementStatus.NOT_COMPUTABLE,
            value=None,
            unit="deg",
            sign_convention=sign_conv,
            formula_summary=formula,
            missing_inputs=tuple(dict.fromkeys(missing)) or ("valid_scapular_frame",),
            notes=(
                "Maurer beta angle strictly requires ScapularFrame landmarks plus "
                "supraspinatus_fossa_medial_mm and supraspinatus_fossa_lateral_mm."
            ),
        )

    fossa_vec = vec_sub(
        landmarks.supraspinatus_fossa_medial_mm,  # type: ignore[arg-type]
        landmarks.supraspinatus_fossa_lateral_mm,  # type: ignore[arg-type]
    )
    fossa_len = vec_norm(fossa_vec)
    fossa_scap = scapular_frame.direction_to_scap(fossa_vec)
    u_2d = (fossa_scap[0], fossa_scap[2])
    nu = math.hypot(u_2d[0], u_2d[1])
    if nu < 2.0 or fossa_scap[0] >= 0.0 or (nu / fossa_len) < 0.5:
        return ScalarMeasurementResult(
            name="maurer_beta_deg",
            status=MeasurementStatus.NOT_COMPUTABLE,
            value=None,
            unit="deg",
            sign_convention=sign_conv,
            formula_summary=formula,
            notes=(
                "Supraspinatus fossa floor landmarks are degenerate, excessive out-of-coronal-plane "
                "displacement (> 60 deg), or medial landmark does not lie medial to lateral landmark."
            ),
        )

    si_vec = vec_sub(
        landmarks.glenoid_superior_mm,  # type: ignore[arg-type]
        landmarks.glenoid_inferior_mm,  # type: ignore[arg-type]
    )
    si_len = vec_norm(si_vec)
    si_scap = scapular_frame.direction_to_scap(si_vec)
    v_2d = (si_scap[0], si_scap[2])
    nv = math.hypot(v_2d[0], v_2d[1])
    if nv < 2.0 or (nv / si_len) < 0.5:
        return ScalarMeasurementResult(
            name="maurer_beta_deg",
            status=MeasurementStatus.NOT_COMPUTABLE,
            value=None,
            unit="deg",
            sign_convention=sign_conv,
            formula_summary=formula,
            notes=(
                "Glenoid superior-inferior span in scapular coronal plane is degenerate (< 2 mm) "
                "or tilted excessively out of coronal plane (> 60 deg)."
            ),
        )

    cos_beta = max(-1.0, min(1.0, (u_2d[0] * v_2d[0] + u_2d[1] * v_2d[1]) / (nu * nv)))
    beta_deg = math.degrees(math.acos(cos_beta))
    return ScalarMeasurementResult(
        name="maurer_beta_deg",
        status=MeasurementStatus.EXPERIMENTAL,
        value=beta_deg,
        unit="deg",
        sign_convention=sign_conv,
        formula_summary=formula,
        assumptions=(
            "Projected onto ScapularFrame coronal plane spanned by lateral (+X_scap) and superior (+Z_scap) axes.",
            "Supraspinatus fossa floor landmarks lack an automated/validated CT annotation protocol and this 3D surrogate requires independent anatomical validation against true AP radiographs / reformatted scapular-body CT.",
        ),
        notes="Experimental 3D research surrogate; not validated for clinical decision-making.",
    )


def analyze_glenoid_morphometry(
    landmarks: AnatomicalLandmarkSet,
    scapular_frame: Optional[ScapularFrame],
    *,
    glenoid_surface_points_lps_mm: Optional[Sequence[Sequence[Any]]] = None,
    glenoid_faces: Optional[Sequence[Sequence[int]]] = None,
    outward_reference_point_lps_mm: Optional[Sequence[Any]] = None,
) -> GlenoidMorphometryResult:
    """
    Compute full glenoid morphometry bundle: best-fit plane, 3D plane version & inclination,
    Friedman version, Maurer beta angle, and landmark S-I / A-P spans.
    """
    if not isinstance(landmarks, AnatomicalLandmarkSet):
        raise MorphometryValidationError("landmarks must be an AnatomicalLandmarkSet instance.")
    if scapular_frame is not None:
        if not isinstance(scapular_frame, ScapularFrame):
            raise MorphometryValidationError("scapular_frame must be a validated ScapularFrame or None.")
        try:
            scapular_frame.verify_inverse_consistency(tol=1e-10)
        except GeometryValidationError as exc:
            raise MorphometryValidationError(str(exc)) from exc

    rim_only = False
    surface_input = glenoid_surface_points_lps_mm
    faces_input = glenoid_faces

    if surface_input is None:
        rim_pts = [
            pt
            for pt in (
                landmarks.glenoid_superior_mm,
                landmarks.glenoid_inferior_mm,
                landmarks.glenoid_anterior_mm,
                landmarks.glenoid_posterior_mm,
            )
            if pt is not None
        ]
        # Never mix recessed glenoid_center_mm with rim poles; fit strictly from rim landmarks when >= 3 exist.
        if len(rim_pts) >= 3:
            surface_input = rim_pts
            faces_input = None
            rim_only = True

    outward_ref = (
        outward_reference_point_lps_mm
        if outward_reference_point_lps_mm is not None
        else landmarks.humeral_head_center_mm
    )
    plane = fit_glenoid_plane(
        surface_input,
        faces=faces_input,
        scapular_frame=scapular_frame,
        outward_reference_point_lps_mm=outward_ref,
        landmark_glenoid_center_lps_mm=landmarks.glenoid_center_mm,
        using_discrete_rim_landmarks_only=rim_only,
    )

    version_sign = "Positive = anteversion; Negative = retroversion (relative to Friedman +X_scap axis)"
    incl_sign = "Positive = superior inclination; Negative = inferior inclination (relative to ScapularFrame)"
    plane_formula = "compute_glenoid_orientation(ScapularFrame, glenoid_outward_normal_lps)"

    if plane.outward_normal_lps is not None and scapular_frame is not None:
        try:
            orient = compute_glenoid_orientation(scapular_frame, plane.outward_normal_lps)
            plane_version = ScalarMeasurementResult(
                name="plane_version_deg",
                status=plane.status,
                value=orient.version_deg,
                unit="deg",
                sign_convention=version_sign,
                formula_summary=plane_formula,
                assumptions=plane.assumptions,
            )
            plane_incl = ScalarMeasurementResult(
                name="plane_inclination_deg",
                status=plane.status,
                value=orient.inclination_deg,
                unit="deg",
                sign_convention=incl_sign,
                formula_summary=plane_formula,
                assumptions=plane.assumptions,
            )
        except GeometryValidationError as exc:
            plane_version = ScalarMeasurementResult(
                name="plane_version_deg",
                status=MeasurementStatus.NOT_COMPUTABLE,
                value=None,
                unit="deg",
                sign_convention=version_sign,
                formula_summary=plane_formula,
                notes=str(exc),
            )
            plane_incl = ScalarMeasurementResult(
                name="plane_inclination_deg",
                status=MeasurementStatus.NOT_COMPUTABLE,
                value=None,
                unit="deg",
                sign_convention=incl_sign,
                formula_summary=plane_formula,
                notes=str(exc),
            )
    else:
        missing_frame = list(landmarks.missing_for_scapular_frame())
        missing_items = list(plane.missing_inputs) + missing_frame
        if plane.failure_reason and not missing_items:
            missing_items.append("valid_glenoid_plane")
        dedup_missing = tuple(dict.fromkeys(missing_items))
        plane_version = ScalarMeasurementResult(
            name="plane_version_deg",
            status=MeasurementStatus.NOT_COMPUTABLE,
            value=None,
            unit="deg",
            sign_convention=version_sign,
            formula_summary=plane_formula,
            missing_inputs=dedup_missing,
            notes=plane.failure_reason or "Requires both verified ScapularFrame and glenoid plane normal.",
        )
        plane_incl = ScalarMeasurementResult(
            name="plane_inclination_deg",
            status=MeasurementStatus.NOT_COMPUTABLE,
            value=None,
            unit="deg",
            sign_convention=incl_sign,
            formula_summary=plane_formula,
            missing_inputs=dedup_missing,
            notes=plane.failure_reason or "Requires both verified ScapularFrame and glenoid plane normal.",
        )

    friedman = compute_friedman_version(landmarks, scapular_frame)
    maurer = compute_maurer_beta_angle(landmarks, scapular_frame)

    si_span = (
        vec_norm(vec_sub(landmarks.glenoid_superior_mm, landmarks.glenoid_inferior_mm))
        if landmarks.glenoid_superior_mm is not None and landmarks.glenoid_inferior_mm is not None
        else None
    )
    ap_span = (
        vec_norm(vec_sub(landmarks.glenoid_anterior_mm, landmarks.glenoid_posterior_mm))
        if landmarks.glenoid_anterior_mm is not None and landmarks.glenoid_posterior_mm is not None
        else None
    )

    return GlenoidMorphometryResult(
        plane=plane,
        plane_version_deg=plane_version,
        plane_inclination_deg=plane_incl,
        friedman_version_deg=friedman,
        maurer_beta_deg=maurer,
        glenoid_si_span_mm=si_span,
        glenoid_ap_span_mm=ap_span,
        assumptions=plane.assumptions,
    )
