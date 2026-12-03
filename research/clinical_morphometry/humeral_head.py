"""
Humeral head sphere fitting, articular ROI extraction guard, and Friedman/scapular
humeral head subluxation estimation in verified DICOM_LPS millimetres.

Pure Python float64 stdlib + round9_ate_ablation SE(3)/ScapularFrame.
Does not fit an entire unsegmented humerus as if it were the articular sphere.
"""

from __future__ import annotations

import math
from typing import Any, List, Optional, Sequence, Tuple

from research.round9_ate_ablation.geometry import GeometryValidationError, ScapularFrame
from research.round9_ate_ablation.se3 import (
    normalize_vec3,
    validate_vec3,
    vec_add,
    vec_dot,
    vec_norm,
    vec_sub,
)

from .coordinate_frames import as_finite_float, as_positive_float, jacobi_symmetric_eigen
from .result_types import (
    GeometricQuality,
    HumeralHeadFitResult,
    HumeralSubluxationResult,
    MeasurementStatus,
    MorphometryValidationError,
    Vec3,
)

_MIN_SPHERE_POINTS = 6
_MAX_WHOLE_HUMERUS_ELONGATION = 2.6
_MIN_RADIUS_MM = 5.0
_MAX_RADIUS_MM = 60.0
_MAX_REL_RMS = 0.12
_MAX_REL_PEAK = 0.30


def _solve_symmetric_linear(
    mat: Sequence[Sequence[float]],
    rhs: Sequence[float],
    dim: int,
    rel_rank_tol: float = 1e-7,
) -> Optional[Tuple[Tuple[float, ...], Tuple[float, ...]]]:
    """
    Solve symmetric PSD system M @ x = rhs using Jacobi eigendecomposition.
    Returns (solution, eigenvalues) or None if matrix is numerically rank-deficient.
    """
    eigvals, eigvecs = jacobi_symmetric_eigen(mat, dim=dim)
    max_eig = max(abs(v) for v in eigvals)
    min_eig = eigvals[0]
    if max_eig <= 1e-15 or min_eig <= max(1e-12, rel_rank_tol * max_eig):
        return None

    sol = [0.0] * dim
    for k in range(dim):
        v_k = [eigvecs[r][k] for r in range(dim)]
        proj = sum(v_k[r] * rhs[r] for r in range(dim))
        coeff = proj / eigvals[k]
        for r in range(dim):
            sol[r] += coeff * v_k[r]
    return tuple(sol), eigvals


def _pca_elongation_and_bbox(points: Tuple[Vec3, ...]) -> Tuple[float, float, Vec3]:
    n = float(len(points))
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    mz = sum(p[2] for p in points) / n
    cov = [[0.0, 0.0, 0.0] for _ in range(3)]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    zs = [p[2] for p in points]
    max_bbox = max(max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs))
    for p in points:
        dv = (p[0] - mx, p[1] - my, p[2] - mz)
        for r in range(3):
            for c in range(r, 3):
                cov[r][c] += dv[r] * dv[c]
    for r in range(3):
        for c in range(r + 1, 3):
            cov[c][r] = cov[r][c]
    cov_norm = [[cov[r][c] / n for c in range(3)] for r in range(3)]
    eigvals, _ = jacobi_symmetric_eigen(cov_norm, dim=3)
    lam2 = max(eigvals[1], 1e-12)
    lam3 = max(eigvals[2], 0.0)
    elongation = math.sqrt(lam3 / lam2)
    return elongation, max_bbox, (mx, my, mz)


def extract_humeral_articular_roi(
    humerus_points_lps_mm: Sequence[Sequence[Any]],
    *,
    scapular_frame: Optional[ScapularFrame] = None,
    glenoid_center_lps_mm: Optional[Sequence[Any]] = None,
    glenoid_outward_normal_lps: Optional[Sequence[Any]] = None,
    humeral_head_center_hint_mm: Optional[Sequence[Any]] = None,
    max_distance_from_glenoid_mm: float = 65.0,
    max_radius_around_hint_mm: float = 35.0,
) -> Tuple[Tuple[Vec3, ...], Tuple[str, ...], Optional[str]]:
    """
    Extract a proximal glenoid-facing humeral articular candidate subset explicitly using
    verified anatomical geometry (never assumes global +X/+Y/+Z axis is proximal or medial).

    Returns (roi_points, assumptions, failure_reason_or_None).
    """
    pts = tuple(validate_vec3(p, f"humerus_points_lps_mm[{idx}]") for idx, p in enumerate(humerus_points_lps_mm))
    if not pts:
        return (), (), "Empty humerus point cloud."

    r_lim = as_positive_float(max_radius_around_hint_mm, "max_radius_around_hint_mm")
    d_lim = as_positive_float(max_distance_from_glenoid_mm, "max_distance_from_glenoid_mm")

    assumptions: List[str] = []
    if humeral_head_center_hint_mm is not None:
        hint = validate_vec3(humeral_head_center_hint_mm, "humeral_head_center_hint_mm")
        selected = tuple(p for p in pts if vec_norm(vec_sub(p, hint)) <= r_lim)
        assumptions.append(
            f"Articular ROI cropped heuristically within {r_lim:.1f} mm of humeral_head_center_hint_mm "
            "without cartilage margin segmentation."
        )
        return selected, tuple(assumptions), None

    g_center: Optional[Vec3] = None
    out_dir: Optional[Vec3] = None
    if scapular_frame is not None:
        if not isinstance(scapular_frame, ScapularFrame):
            raise MorphometryValidationError("scapular_frame must be a validated ScapularFrame or None.")
        try:
            scapular_frame.verify_inverse_consistency(tol=1e-10)
        except GeometryValidationError as exc:
            raise MorphometryValidationError(str(exc)) from exc
        g_center = scapular_frame.origin_lps_mm
        out_dir = scapular_frame.lateral_axis_lps
    if glenoid_center_lps_mm is not None:
        g_center = validate_vec3(glenoid_center_lps_mm, "glenoid_center_lps_mm")
    if glenoid_outward_normal_lps is not None:
        out_dir = normalize_vec3(glenoid_outward_normal_lps, name="glenoid_outward_normal_lps")

    if g_center is None or out_dir is None:
        return (), (), (
            "Heuristic articular ROI extraction requires ScapularFrame, (glenoid_center + outward normal), "
            "or humeral_head_center_hint_mm; global mesh axes are never assumed anatomical."
        )

    selected = tuple(
        p
        for p in pts
        if vec_norm(vec_sub(p, g_center)) <= d_lim and vec_dot(vec_sub(p, g_center), out_dir) >= -10.0
    )
    assumptions.append(
        f"Articular ROI cropped heuristically within {d_lim:.1f} mm lateral/adjacent to glenoid center "
        "along glenoid outward direction without anatomical neck segmentation."
    )
    return selected, tuple(assumptions), None


def fit_humeral_head_sphere(
    humeral_head_points_lps_mm: Optional[Sequence[Sequence[Any]]],
    *,
    region_is_preisolated: bool = True,
    extra_assumptions: Sequence[str] = (),
    min_points: int = _MIN_SPHERE_POINTS,
    enforce_anatomical_radius_bounds: bool = True,
) -> HumeralHeadFitResult:
    """
    Fit a 3D sphere (center c, radius R) to a humeral articular surface point cloud in LPS mm.

    Algorithm:
    1. Shift coordinates relative to point centroid p_bar to prevent float64 cancellation.
    2. Algebraic least-squares initialization solved via 4x4 Jacobi eigendecomposition;
       explicitly detects rank-deficient planar/collinear/coincident inputs.
    3. Damped Gauss-Newton / Levenberg-Marquardt nonlinear refinement minimizing exact
       Euclidean radial residuals sum((||p_i - c|| - R)^2).
    4. Rejects whole-humerus or non-spherical clouds via elongation & residual guards.
    """
    if not isinstance(region_is_preisolated, bool):
        raise MorphometryValidationError("region_is_preisolated must be a boolean.")
    if not isinstance(enforce_anatomical_radius_bounds, bool):
        raise MorphometryValidationError("enforce_anatomical_radius_bounds must be a boolean.")
    if isinstance(min_points, bool) or not isinstance(min_points, int) or min_points < 4:
        raise MorphometryValidationError("min_points must be an integer >= 4.")

    roi_method = "preisolated_articular_surface" if region_is_preisolated else "geometric_glenoid_facing_roi"

    if humeral_head_points_lps_mm is None:
        return HumeralHeadFitResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.UNAVAILABLE,
            point_count=0,
            roi_method=roi_method,
            center_lps_mm=None,
            radius_mm=None,
            diameter_mm=None,
            rms_residual_mm=None,
            mean_abs_residual_mm=None,
            max_abs_residual_mm=None,
            relative_rms_error=None,
            bbox_elongation_ratio=None,
            missing_inputs=("humeral_head_points_lps_mm",),
            failure_reason="No humeral articular surface points were provided.",
        )

    pts = tuple(validate_vec3(p, f"humeral_head_points_lps_mm[{idx}]") for idx, p in enumerate(humeral_head_points_lps_mm))
    n_pts = len(pts)
    if n_pts < min_points:
        return HumeralHeadFitResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.DEGENERATE,
            point_count=n_pts,
            roi_method=roi_method,
            center_lps_mm=None,
            radius_mm=None,
            diameter_mm=None,
            rms_residual_mm=None,
            mean_abs_residual_mm=None,
            max_abs_residual_mm=None,
            relative_rms_error=None,
            bbox_elongation_ratio=None,
            missing_inputs=(f"at_least_{min_points}_articular_points",),
            failure_reason=f"Sphere fit requires >= {min_points} points (got {n_pts}).",
        )

    elongation, max_bbox, p_bar = _pca_elongation_and_bbox(pts)
    shifted = [vec_sub(p, p_bar) for p in pts]

    # 1. Centered algebraic initialization: ||q||^2 = 2 q . c_rel + (R^2 - ||c_rel||^2)
    m_mat = [[0.0, 0.0, 0.0, 0.0] for _ in range(4)]
    rhs = [0.0, 0.0, 0.0, 0.0]
    for q in shifted:
        row = (2.0 * q[0], 2.0 * q[1], 2.0 * q[2], 1.0)
        b_val = q[0] * q[0] + q[1] * q[1] + q[2] * q[2]
        for r in range(4):
            rhs[r] += row[r] * b_val
            for c in range(r, 4):
                m_mat[r][c] += row[r] * row[c]
    for r in range(4):
        for c in range(r + 1, 4):
            m_mat[c][r] = m_mat[r][c]

    solved = _solve_symmetric_linear(m_mat, rhs, dim=4)
    if solved is None:
        return HumeralHeadFitResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.DEGENERATE,
            point_count=n_pts,
            roi_method=roi_method,
            center_lps_mm=None,
            radius_mm=None,
            diameter_mm=None,
            rms_residual_mm=None,
            mean_abs_residual_mm=None,
            max_abs_residual_mm=None,
            relative_rms_error=None,
            bbox_elongation_ratio=elongation,
            failure_reason=(
                "Humeral point cloud is coplanar, collinear, or coincident (algebraic 4x4 system is rank-deficient); "
                "3D sphere center and radius are unidentifiable."
            ),
        )

    theta, _ = solved
    cx, cy, cz, k_val = theta
    r2_init = cx * cx + cy * cy + cz * cz + k_val
    if r2_init <= 1e-12:
        return HumeralHeadFitResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.DEGENERATE,
            point_count=n_pts,
            roi_method=roi_method,
            center_lps_mm=None,
            radius_mm=None,
            diameter_mm=None,
            rms_residual_mm=None,
            mean_abs_residual_mm=None,
            max_abs_residual_mm=None,
            relative_rms_error=None,
            bbox_elongation_ratio=elongation,
            failure_reason="Algebraic sphere initialization yielded non-positive squared radius.",
        )

    radius = math.sqrt(r2_init)

    # 2. Damped Gauss-Newton (Levenberg-Marquardt) refinement minimizing sum((||q_i - c|| - R)^2)
    def _eval_sse(cx_v: float, cy_v: float, cz_v: float, rad_v: float) -> float:
        total = 0.0
        for q in shifted:
            d = math.sqrt((q[0] - cx_v) ** 2 + (q[1] - cy_v) ** 2 + (q[2] - cz_v) ** 2)
            err = d - rad_v
            total += err * err
        return total

    damping = 1e-6
    current_sse = _eval_sse(cx, cy, cz, radius)

    for _ in range(50):
        jtj = [[0.0, 0.0, 0.0, 0.0] for _ in range(4)]
        jte = [0.0, 0.0, 0.0, 0.0]
        for q in shifted:
            dx = q[0] - cx
            dy = q[1] - cy
            dz = q[2] - cz
            d = math.sqrt(dx * dx + dy * dy + dz * dz)
            if d <= 1e-12:
                continue
            err = d - radius
            j_row = (-dx / d, -dy / d, -dz / d, -1.0)
            for r in range(4):
                jte[r] += j_row[r] * err
                for c in range(r, 4):
                    jtj[r][c] += j_row[r] * j_row[c]
        for r in range(4):
            for c in range(r + 1, 4):
                jtj[c][r] = jtj[r][c]
            jtj[r][r] += damping

        lm_rhs = (-jte[0], -jte[1], -jte[2], -jte[3])
        step_solved = _solve_symmetric_linear(jtj, lm_rhs, dim=4, rel_rank_tol=1e-12)
        if step_solved is None:
            damping *= 10.0
            continue
        delta, _ = step_solved
        step_norm = math.sqrt(sum(v * v for v in delta))
        if step_norm <= 1e-11:
            break

        cand_cx = cx + delta[0]
        cand_cy = cy + delta[1]
        cand_cz = cz + delta[2]
        cand_r = radius + delta[3]
        if cand_r <= 1e-6:
            damping *= 10.0
            continue

        cand_sse = _eval_sse(cand_cx, cand_cy, cand_cz, cand_r)
        if cand_sse <= current_sse:
            cx, cy, cz, radius = cand_cx, cand_cy, cand_cz, cand_r
            current_sse = cand_sse
            damping = max(1e-12, damping * 0.25)
        else:
            damping *= 10.0
            if damping > 1e8:
                break

    center_lps = vec_add(p_bar, (cx, cy, cz))
    abs_res = [abs(vec_norm(vec_sub(p, center_lps)) - radius) for p in pts]
    rms = math.sqrt(sum(r * r for r in abs_res) / n_pts)
    mean_abs = sum(abs_res) / n_pts
    max_abs = max(abs_res)
    rel_rms = rms / radius if radius > 0.0 else math.inf

    # Whole-humerus / non-articular / poorly conditioned flat-patch morphology checks
    if max_bbox <= 1e-9 or radius > 5.0 * max_bbox:
        return HumeralHeadFitResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.DEGENERATE,
            point_count=n_pts,
            roi_method=roi_method,
            center_lps_mm=None,
            radius_mm=None,
            diameter_mm=None,
            rms_residual_mm=rms,
            mean_abs_residual_mm=mean_abs,
            max_abs_residual_mm=max_abs,
            relative_rms_error=rel_rms,
            bbox_elongation_ratio=elongation,
            failure_reason=(
                f"Fitted radius ({radius:.2f} mm) exceeds 5x cloud bounding box ({max_bbox:.2f} mm); "
                "surface curvature/subtended angle is too flat to stably identify sphere center and radius."
            ),
        )

    if elongation > _MAX_WHOLE_HUMERUS_ELONGATION and (max_bbox > 2.5 * radius or radius > 2.5 * max_bbox):
        return HumeralHeadFitResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.DEGENERATE,
            point_count=n_pts,
            roi_method=roi_method,
            center_lps_mm=None,
            radius_mm=None,
            diameter_mm=None,
            rms_residual_mm=rms,
            mean_abs_residual_mm=mean_abs,
            max_abs_residual_mm=max_abs,
            relative_rms_error=rel_rms,
            bbox_elongation_ratio=elongation,
            failure_reason=(
                f"Input cloud shows shaft-like elongation (PCA ratio={elongation:.2f}, max bbox={max_bbox:.1f} mm); "
                "refusing to fit whole humerus as an articular sphere."
            ),
        )

    if enforce_anatomical_radius_bounds and not (_MIN_RADIUS_MM <= radius <= _MAX_RADIUS_MM):
        return HumeralHeadFitResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.DEGENERATE,
            point_count=n_pts,
            roi_method=roi_method,
            center_lps_mm=None,
            radius_mm=None,
            diameter_mm=None,
            rms_residual_mm=rms,
            mean_abs_residual_mm=mean_abs,
            max_abs_residual_mm=max_abs,
            relative_rms_error=rel_rms,
            bbox_elongation_ratio=elongation,
            failure_reason=(
                f"Fitted radius ({radius:.2f} mm) falls outside valid human humeral head geometric bounds "
                f"[{_MIN_RADIUS_MM:.1f}, {_MAX_RADIUS_MM:.1f}] mm; check units or ROI selection."
            ),
        )

    if rel_rms > _MAX_REL_RMS or (max_abs / radius) > _MAX_REL_PEAK:
        return HumeralHeadFitResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            quality=GeometricQuality.DEGENERATE,
            point_count=n_pts,
            roi_method=roi_method,
            center_lps_mm=None,
            radius_mm=None,
            diameter_mm=None,
            rms_residual_mm=rms,
            mean_abs_residual_mm=mean_abs,
            max_abs_residual_mm=max_abs,
            relative_rms_error=rel_rms,
            bbox_elongation_ratio=elongation,
            failure_reason=(
                f"Sphere fit residuals exceed articular cap tolerances (RMS/R={rel_rms:.3f}, "
                f"max/R={max_abs / radius:.3f}); region likely includes non-articular bone."
            ),
        )

    assumptions: List[str] = list(extra_assumptions)
    if not region_is_preisolated:
        assumptions.append("Fitted to heuristically extracted proximal humeral ROI rather than segmented cartilage.")
    if n_pts < 15:
        assumptions.append(f"Sparse articular sample size (n={n_pts}); low point coverage increases center uncertainty.")

    if rms <= 1.5 and n_pts >= 15:
        quality = GeometricQuality.GOOD
    elif rms <= 2.5 and n_pts >= 8:
        quality = GeometricQuality.FAIR
    else:
        quality = GeometricQuality.POOR

    status = (
        MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS
        if (not region_is_preisolated or assumptions or quality == GeometricQuality.POOR)
        else MeasurementStatus.COMPUTED
    )

    return HumeralHeadFitResult(
        status=status,
        quality=quality,
        point_count=n_pts,
        roi_method=roi_method,
        center_lps_mm=center_lps,
        radius_mm=radius,
        diameter_mm=2.0 * radius,
        rms_residual_mm=rms,
        mean_abs_residual_mm=mean_abs,
        max_abs_residual_mm=max_abs,
        relative_rms_error=rel_rms,
        bbox_elongation_ratio=elongation,
        assumptions=tuple(assumptions),
    )


def compute_humeral_head_subluxation(
    humeral_head: HumeralHeadFitResult,
    scapular_frame: Optional[ScapularFrame],
) -> HumeralSubluxationResult:
    """
    Compute scapular-axis (Friedman) humeral head subluxation index and signed 3D offsets.

    Requires BOTH:
    1. Validated `ScapularFrame` (origin = glenoid_center_mm, +X_scap = lateral Friedman axis,
       +e_ant = anterior_sign * frame_y_axis_lps, +Z_scap = superior).
    2. Valid fitted `HumeralHeadFitResult` (`center_lps_mm` and `radius_mm > 0`).

    Formula & Sign Convention:
    - offset_scap = frame.point_to_scap(humeral_head.center_lps_mm)
    - anterior_offset_mm = frame.anterior_sign * offset_scap[1]
        (> 0 means humeral head center lies Anterior to Friedman axis;
         < 0 means Posterior to Friedman axis)
    - friedman_posterior_subluxation_pct = 50.0 * (1.0 - anterior_offset_mm / radius_mm)
        (50.0% = centered on Friedman axis;
         > 50.0% = posterior subluxation;
         < 50.0% = anterior subluxation)
    """
    if not isinstance(humeral_head, HumeralHeadFitResult):
        raise MorphometryValidationError("humeral_head must be a HumeralHeadFitResult instance.")

    sign_conv = (
        "50% = centered on Friedman axis; >50% = posterior subluxation (anterior_offset_mm < 0); "
        "<50% = anterior subluxation (anterior_offset_mm > 0)"
    )
    formula = "50.0 * (1.0 - anterior_offset_mm / humeral_head_radius_mm)"

    missing: List[str] = []
    if scapular_frame is None:
        missing.append("validated_scapular_frame")
    if humeral_head.center_lps_mm is None or humeral_head.radius_mm is None:
        missing.append("valid_humeral_head_sphere_fit")

    if missing:
        return HumeralSubluxationResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            friedman_posterior_subluxation_pct=None,
            offset_scap_mm=None,
            anterior_offset_mm=None,
            superior_offset_mm=None,
            lateral_offset_mm=None,
            normalized_offset_over_radius=None,
            extreme_translation_flag=None,
            sign_convention=sign_conv,
            formula_summary=formula,
            missing_inputs=tuple(missing),
            failure_reason=(
                "Humeral head subluxation requires both a validated ScapularFrame (including Trigonum Scapulae) "
                "and a valid humeral head sphere fit."
            ),
        )

    assert scapular_frame is not None
    if not isinstance(scapular_frame, ScapularFrame):
        raise MorphometryValidationError("scapular_frame must be a validated ScapularFrame instance.")
    try:
        scapular_frame.verify_inverse_consistency(tol=1e-10)
    except GeometryValidationError as exc:
        raise MorphometryValidationError(str(exc)) from exc

    c_scap = scapular_frame.point_to_scap(humeral_head.center_lps_mm)  # type: ignore[arg-type]
    radius = float(humeral_head.radius_mm)  # type: ignore[arg-type]
    lat_off = c_scap[0]
    ant_off = scapular_frame.anterior_sign * c_scap[1]
    sup_off = c_scap[2]
    norm_ratio = ant_off / radius
    post_pct = 50.0 * (1.0 - norm_ratio)
    extreme = abs(ant_off) > radius

    assumptions = list(humeral_head.assumptions)
    assumptions.append(
        "Scapulohumeral Friedman-line posterior subluxation evaluated along 3D ScapularFrame anterior axis "
        "(orthogonal to glenoid S-I axis) rather than a 2D mid-glenoid CT slice or glenoid-plane perpendicular."
    )
    if extreme:
        assumptions.append(
            "Humeral head center translation exceeds one head radius from Friedman axis (unclamped percentage reported)."
        )

    status = MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS

    return HumeralSubluxationResult(
        status=status,
        friedman_posterior_subluxation_pct=post_pct,
        offset_scap_mm=(lat_off, ant_off, sup_off),
        anterior_offset_mm=ant_off,
        superior_offset_mm=sup_off,
        lateral_offset_mm=lat_off,
        normalized_offset_over_radius=norm_ratio,
        extreme_translation_flag=extreme,
        sign_convention=sign_conv,
        formula_summary=formula,
        assumptions=tuple(assumptions),
    )
