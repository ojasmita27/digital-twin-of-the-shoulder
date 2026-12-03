"""
Patient-specific scapular anatomical frame, synthetic glenoid vault primitives,
finite solid cylinder sampling, and peg/screw clearance evaluation for
ShoulderTwin A/T/E research.

Explicit physical conventions:
- Coordinate system: DICOM patient LPS (+X = Left, +Y = Posterior, +Z = Superior).
- Length unit: physical millimetres ("mm"), fail-closed unless unit_verified=True.
- Angle unit: radians ("rad") internally; degree helpers/fields are explicitly suffixed *_deg.
- Scapular local frame origin: glenoid_center_mm.
  - +X_scap: lateral (Trigonum Scapulae -> Glenoid Center, Friedman axis).
  - +Z_scap: superior (Gram-Schmidt orthogonalized Glenoid Inferior -> Glenoid Superior).
  - +Y_scap: cross(+Z_scap, +X_scap), guaranteeing right-handed SO(3) (det = +1) on both sides.
    - On right scapula: +Y_scap aligns with anatomical Anterior (anterior_sign = +1.0).
    - On left scapula:  +Y_scap aligns with anatomical Posterior (anterior_sign = -1.0).
  - Negative X_scap corresponds to axial depth d = -x_scap into the glenoid vault.

Finite solid sampling explicitly provides a discrete lower/upper envelope
approximation over the sampled points; it does NOT certify continuous
swept-volume containment between sample points.

No clinical API, FastAPI, database, or React dependencies. Pure Python float64 stdlib.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Any, List, Optional, Sequence, Tuple

from .se3 import (
    ANGLE_UNIT,
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    Mat3,
    SE3Transform,
    SE3ValidationError,
    Vec3,
    mat3_det,
    mat3_mul,
    mat3_transpose,
    normalize_vec3,
    validate_covariance_matrix,
    validate_so3,
    validate_vec3,
    vec_add,
    vec_cross,
    vec_dot,
    vec_norm,
    vec_scale,
    vec_sub,
)

DEFAULT_MIN_SIN_ANGLE = math.sin(math.radians(5.0))


class GeometryValidationError(ValueError):
    """Raised when anatomical landmarks, frames, units, covariances, or primitives are invalid."""


class AnatomicalSide(str, Enum):
    left = "left"
    right = "right"


class HardwareKind(str, Enum):
    peg = "peg"
    screw = "screw"


class RadialClearanceStatus(str, Enum):
    evaluated = "evaluated"
    not_applicable_all_exempt = "not_applicable_all_exempt"


def _finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise GeometryValidationError(f"{name} must be a real number, not bool.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise GeometryValidationError(f"{name} must be a real number.") from exc
    if not math.isfinite(num):
        raise GeometryValidationError(f"{name} must be finite (got {value!r}).")
    return num


def _positive_float(value: Any, name: str) -> float:
    num = _finite_float(value, name)
    if num <= 0.0:
        raise GeometryValidationError(f"{name} must be strictly positive (got {num}).")
    return num


def _nonnegative_float(value: Any, name: str) -> float:
    num = _finite_float(value, name)
    if num < 0.0:
        raise GeometryValidationError(f"{name} must be non-negative (got {num}).")
    return num


def _validate_point_mm(point: Sequence[Any], name: str) -> Vec3:
    try:
        return validate_vec3(point, name=name)
    except SE3ValidationError as exc:
        raise GeometryValidationError(str(exc)) from exc


def _sin_angle_between(u: Vec3, v: Vec3, min_length_mm: float, name_u: str, name_v: str) -> float:
    nu = vec_norm(u)
    nv = vec_norm(v)
    if nu <= min_length_mm:
        raise GeometryValidationError(f"{name_u} vector length ({nu:.3e} mm) is degenerate.")
    if nv <= min_length_mm:
        raise GeometryValidationError(f"{name_v} vector length ({nv:.3e} mm) is degenerate.")
    cross_norm = vec_norm(vec_cross(u, v))
    # Scale-independent sine of angle between u and v in [0, 1]
    return min(1.0, max(0.0, cross_norm / (nu * nv)))


@dataclass(frozen=True)
class ScapularLandmarks:
    """
    Verified patient-specific scapular landmarks in DICOM patient LPS millimetres.

    Requires Trigonum Scapulae explicitly (never substitutes posterior scapular spine extrema).
    """

    side: AnatomicalSide
    glenoid_center_mm: Vec3
    glenoid_superior_mm: Vec3
    glenoid_inferior_mm: Vec3
    trigonum_scapulae_mm: Vec3
    inferior_angle_mm: Optional[Vec3] = None
    coordinate_system: str = COORDINATE_SYSTEM
    coordinate_unit: str = LENGTH_UNIT
    unit_verified: bool = True
    min_sin_angle: float = DEFAULT_MIN_SIN_ANGLE
    min_segment_length_mm: float = 1e-6

    def __post_init__(self) -> None:
        if not isinstance(self.side, AnatomicalSide):
            try:
                side_enum = AnatomicalSide(self.side)
            except ValueError as exc:
                raise GeometryValidationError(f"side must be 'left' or 'right' (got {self.side!r}).") from exc
            object.__setattr__(self, "side", side_enum)

        if self.coordinate_system != COORDINATE_SYSTEM:
            raise GeometryValidationError(
                f"coordinate_system must be '{COORDINATE_SYSTEM}', got '{self.coordinate_system}'."
            )
        if not isinstance(self.unit_verified, bool):
            raise GeometryValidationError("unit_verified must be a boolean.")
        if not self.unit_verified or self.coordinate_unit != LENGTH_UNIT:
            raise GeometryValidationError(
                "ScapularLandmarks requires unit_verified=True and coordinate_unit='mm' (fail-closed)."
            )

        min_sin = _finite_float(self.min_sin_angle, "min_sin_angle")
        if not (0.0 < min_sin <= 1.0):
            raise GeometryValidationError(f"min_sin_angle must be in (0, 1], got {min_sin}.")
        min_len = _positive_float(self.min_segment_length_mm, "min_segment_length_mm")

        gc = _validate_point_mm(self.glenoid_center_mm, "glenoid_center_mm")
        gs = _validate_point_mm(self.glenoid_superior_mm, "glenoid_superior_mm")
        gi = _validate_point_mm(self.glenoid_inferior_mm, "glenoid_inferior_mm")
        ts = _validate_point_mm(self.trigonum_scapulae_mm, "trigonum_scapulae_mm")
        ia = _validate_point_mm(self.inferior_angle_mm, "inferior_angle_mm") if self.inferior_angle_mm is not None else None

        friedman_vec = vec_sub(gc, ts)
        si_vec = vec_sub(gs, gi)
        sin_theta = _sin_angle_between(
            friedman_vec,
            si_vec,
            min_len,
            "glenoid_center - trigonum_scapulae",
            "glenoid_superior - glenoid_inferior",
        )
        if sin_theta < min_sin:
            angle_deg = math.degrees(math.asin(sin_theta))
            min_deg = math.degrees(math.asin(min_sin))
            raise GeometryValidationError(
                "Scapular landmarks are collinear or ill-conditioned: "
                f"angle between Friedman axis and glenoid S-I axis is {angle_deg:.3f} deg "
                f"(sin={sin_theta:.4f} < min_sin={min_sin:.4f}, {min_deg:.2f} deg)."
            )

        if ia is not None:
            plane_vec = vec_sub(ts, ia)
            sin_plane = _sin_angle_between(
                friedman_vec,
                plane_vec,
                min_len,
                "glenoid_center - trigonum_scapulae",
                "trigonum_scapulae - inferior_angle",
            )
            if sin_plane < min_sin:
                raise GeometryValidationError(
                    "Scapular plane landmarks (glenoid_center, trigonum_scapulae, inferior_angle) "
                    f"are collinear or ill-conditioned (sin={sin_plane:.4f} < {min_sin:.4f})."
                )
            if vec_dot(si_vec, plane_vec) <= 0.0:
                raise GeometryValidationError(
                    "inferior_angle_mm is anatomically inconsistent with glenoid S-I orientation "
                    "(dot(glenoid_superior - glenoid_inferior, trigonum_scapulae - inferior_angle) <= 0)."
                )

        object.__setattr__(self, "glenoid_center_mm", gc)
        object.__setattr__(self, "glenoid_superior_mm", gs)
        object.__setattr__(self, "glenoid_inferior_mm", gi)
        object.__setattr__(self, "trigonum_scapulae_mm", ts)
        object.__setattr__(self, "inferior_angle_mm", ia)
        object.__setattr__(self, "min_sin_angle", min_sin)
        object.__setattr__(self, "min_segment_length_mm", min_len)


@dataclass(frozen=True)
class LandmarkCovarianceSpec:
    """
    Validated spatial landmark and/or SE(3) tangent covariance matrices.
    - Point covariances: 3x3 symmetric PSD in mm^2.
    - SE(3) tangent covariance: 6x6 symmetric PSD in [omega_rad (3), rho_mm (3)].
    """

    glenoid_center_cov_mm2: Optional[Tuple[Tuple[float, ...], ...]] = None
    trigonum_scapulae_cov_mm2: Optional[Tuple[Tuple[float, ...], ...]] = None
    glenoid_poles_cov_mm2: Optional[Tuple[Tuple[float, ...], ...]] = None
    se3_tangent_cov: Optional[Tuple[Tuple[float, ...], ...]] = None

    def __post_init__(self) -> None:
        try:
            if self.glenoid_center_cov_mm2 is not None:
                object.__setattr__(
                    self,
                    "glenoid_center_cov_mm2",
                    validate_covariance_matrix(self.glenoid_center_cov_mm2, 3, name="glenoid_center_cov_mm2"),
                )
            if self.trigonum_scapulae_cov_mm2 is not None:
                object.__setattr__(
                    self,
                    "trigonum_scapulae_cov_mm2",
                    validate_covariance_matrix(self.trigonum_scapulae_cov_mm2, 3, name="trigonum_scapulae_cov_mm2"),
                )
            if self.glenoid_poles_cov_mm2 is not None:
                object.__setattr__(
                    self,
                    "glenoid_poles_cov_mm2",
                    validate_covariance_matrix(self.glenoid_poles_cov_mm2, 3, name="glenoid_poles_cov_mm2"),
                )
            if self.se3_tangent_cov is not None:
                object.__setattr__(
                    self,
                    "se3_tangent_cov",
                    validate_covariance_matrix(self.se3_tangent_cov, 6, name="se3_tangent_cov"),
                )
        except SE3ValidationError as exc:
            raise GeometryValidationError(str(exc)) from exc


@dataclass(frozen=True)
class ScapularFrame:
    """
    Deterministic, right-handed SO(3)/SE(3) glenoid-centered scapular frame in LPS mm.

    Columns of R_lps_from_scap:
    - col 0 (+X_scap): lateral axis (Trigonum Scapulae -> Glenoid Center)
    - col 1 (+Y_scap): cross(+Z_scap, +X_scap); Anterior on right, Posterior on left
    - col 2 (+Z_scap): superior axis (orthogonalized Glenoid Inferior -> Superior)
    """

    side: AnatomicalSide
    origin_lps_mm: Vec3
    lateral_axis_lps: Vec3
    superior_axis_lps: Vec3
    frame_y_axis_lps: Vec3
    anterior_axis_lps: Vec3
    anterior_sign: float
    t_lps_from_scap: SE3Transform
    t_scap_from_lps: SE3Transform
    sin_landmark_angle: float

    def __post_init__(self) -> None:
        if not isinstance(self.side, AnatomicalSide):
            try:
                side_enum = AnatomicalSide(self.side)
            except ValueError as exc:
                raise GeometryValidationError(f"side must be 'left' or 'right' (got {self.side!r}).") from exc
            object.__setattr__(self, "side", side_enum)

        origin = _validate_point_mm(self.origin_lps_mm, "origin_lps_mm")
        e_lat = _validate_point_mm(self.lateral_axis_lps, "lateral_axis_lps")
        e_sup = _validate_point_mm(self.superior_axis_lps, "superior_axis_lps")
        e_y = _validate_point_mm(self.frame_y_axis_lps, "frame_y_axis_lps")
        e_ant = _validate_point_mm(self.anterior_axis_lps, "anterior_axis_lps")

        axis_tol = 1e-9
        for ax_name, ax in (
            ("lateral_axis_lps", e_lat),
            ("superior_axis_lps", e_sup),
            ("frame_y_axis_lps", e_y),
            ("anterior_axis_lps", e_ant),
        ):
            norm = vec_norm(ax)
            if abs(norm - 1.0) > axis_tol:
                raise GeometryValidationError(f"{ax_name} must be a unit vector (got norm={norm:.6e}).")

        for pair_name, a, b in (
            ("lateral vs frame_y", e_lat, e_y),
            ("lateral vs superior", e_lat, e_sup),
            ("frame_y vs superior", e_y, e_sup),
        ):
            dot = vec_dot(a, b)
            if abs(dot) > axis_tol:
                raise GeometryValidationError(f"Frame axes ({pair_name}) are not orthogonal (dot={dot:.6e}).")

        cross_z = vec_cross(e_lat, e_y)
        if vec_norm(vec_sub(cross_z, e_sup)) > axis_tol:
            raise GeometryValidationError(
                "ScapularFrame axes must be right-handed: cross(lateral, frame_y) must equal superior."
            )

        if isinstance(self.anterior_sign, bool):
            raise GeometryValidationError("anterior_sign must be +1.0 or -1.0, not bool.")
        ant_sign = _finite_float(self.anterior_sign, "anterior_sign")
        expected_sign = 1.0 if self.side == AnatomicalSide.right else -1.0
        if ant_sign != expected_sign:
            raise GeometryValidationError(
                f"anterior_sign ({ant_sign}) conflicts with anatomical side '{self.side.value}' "
                f"(expected {expected_sign})."
            )

        if vec_norm(vec_sub(e_ant, vec_scale(e_y, ant_sign))) > axis_tol:
            raise GeometryValidationError("anterior_axis_lps does not match anterior_sign * frame_y_axis_lps.")

        if not isinstance(self.t_lps_from_scap, SE3Transform) or not isinstance(self.t_scap_from_lps, SE3Transform):
            raise GeometryValidationError("t_lps_from_scap and t_scap_from_lps must be SE3Transform instances.")
        try:
            self.t_lps_from_scap.require_verified_mm()
            self.t_scap_from_lps.require_verified_mm()
        except SE3ValidationError as exc:
            raise GeometryValidationError(str(exc)) from exc

        if vec_norm(vec_sub(self.t_lps_from_scap.translation, origin)) > 1e-10:
            raise GeometryValidationError("t_lps_from_scap.translation must match origin_lps_mm.")

        r = self.t_lps_from_scap.rotation
        for row in range(3):
            if (
                abs(r[row][0] - e_lat[row]) > 1e-10
                or abs(r[row][1] - e_y[row]) > 1e-10
                or abs(r[row][2] - e_sup[row]) > 1e-10
            ):
                raise GeometryValidationError(
                    "t_lps_from_scap.rotation columns must match [lateral_axis, frame_y_axis, superior_axis]."
                )

        sin_angle = _finite_float(self.sin_landmark_angle, "sin_landmark_angle")
        if not (0.0 < sin_angle <= 1.0):
            raise GeometryValidationError(f"sin_landmark_angle must be in (0, 1], got {sin_angle}.")

        object.__setattr__(self, "origin_lps_mm", origin)
        object.__setattr__(self, "lateral_axis_lps", e_lat)
        object.__setattr__(self, "superior_axis_lps", e_sup)
        object.__setattr__(self, "frame_y_axis_lps", e_y)
        object.__setattr__(self, "anterior_axis_lps", e_ant)
        object.__setattr__(self, "anterior_sign", ant_sign)
        object.__setattr__(self, "sin_landmark_angle", sin_angle)

        self.verify_inverse_consistency(tol=1e-10)

    @classmethod
    def from_landmarks(cls, landmarks: ScapularLandmarks) -> "ScapularFrame":
        if not isinstance(landmarks, ScapularLandmarks):
            raise GeometryValidationError("landmarks must be a ScapularLandmarks instance.")

        friedman = vec_sub(landmarks.glenoid_center_mm, landmarks.trigonum_scapulae_mm)
        si_raw = vec_sub(landmarks.glenoid_superior_mm, landmarks.glenoid_inferior_mm)
        sin_angle = _sin_angle_between(
            friedman,
            si_raw,
            landmarks.min_segment_length_mm,
            "friedman",
            "glenoid_si",
        )

        try:
            e_lat = normalize_vec3(friedman, name="lateral_axis")
            si_perp = vec_sub(si_raw, vec_scale(e_lat, vec_dot(si_raw, e_lat)))
            e_sup = normalize_vec3(si_perp, name="superior_axis")
            e_y = normalize_vec3(vec_cross(e_sup, e_lat), name="frame_y_axis")
        except SE3ValidationError as exc:
            raise GeometryValidationError(f"Failed to construct orthogonal scapular frame: {exc}") from exc

        # Columns are [e_lat, e_y, e_sup] -> row r is (e_lat[r], e_y[r], e_sup[r])
        rot_lps_from_scap: Mat3 = (
            (e_lat[0], e_y[0], e_sup[0]),
            (e_lat[1], e_y[1], e_sup[1]),
            (e_lat[2], e_y[2], e_sup[2]),
        )
        try:
            validate_so3(rot_lps_from_scap, tol=1e-10, name="scapular_frame_rotation")
        except SE3ValidationError as exc:
            raise GeometryValidationError(str(exc)) from exc

        t_lps_from_scap = SE3Transform(
            rotation=rot_lps_from_scap,
            translation=landmarks.glenoid_center_mm,
            coordinate_system=COORDINATE_SYSTEM,
            length_unit=LENGTH_UNIT,
            unit_verified=True,
        )
        t_scap_from_lps = t_lps_from_scap.inverse()

        anterior_sign = 1.0 if landmarks.side == AnatomicalSide.right else -1.0
        anterior_axis = vec_scale(e_y, anterior_sign)

        frame = cls(
            side=landmarks.side,
            origin_lps_mm=landmarks.glenoid_center_mm,
            lateral_axis_lps=e_lat,
            superior_axis_lps=e_sup,
            frame_y_axis_lps=e_y,
            anterior_axis_lps=anterior_axis,
            anterior_sign=anterior_sign,
            t_lps_from_scap=t_lps_from_scap,
            t_scap_from_lps=t_scap_from_lps,
            sin_landmark_angle=sin_angle,
        )
        frame.verify_inverse_consistency()
        return frame

    def verify_inverse_consistency(self, tol: float = 1e-12) -> None:
        """Verify T_lps_from_scap @ T_scap_from_lps == I and right-handed det = +1."""
        tol_val = _positive_float(tol, "tol")
        det = mat3_det(self.t_lps_from_scap.rotation)
        if abs(det - 1.0) > tol_val:
            raise GeometryValidationError(f"ScapularFrame determinant must be +1 (got {det}).")
        roundtrip = self.t_lps_from_scap.compose(self.t_scap_from_lps)
        for r in range(3):
            if abs(roundtrip.translation[r]) > tol_val:
                raise GeometryValidationError(
                    f"ScapularFrame inverse translation residual exceeds {tol_val}: {roundtrip.translation}."
                )
            for c in range(3):
                expected = 1.0 if r == c else 0.0
                if abs(roundtrip.rotation[r][c] - expected) > tol_val:
                    raise GeometryValidationError(
                        f"ScapularFrame inverse rotation residual at ({r},{c}) exceeds {tol_val}."
                    )
        rt_r = mat3_mul(mat3_transpose(self.t_lps_from_scap.rotation), self.t_lps_from_scap.rotation)
        for r in range(3):
            for c in range(3):
                expected = 1.0 if r == c else 0.0
                if abs(rt_r[r][c] - expected) > tol_val:
                    raise GeometryValidationError("ScapularFrame orthogonality residual exceeded tolerance.")

    def point_to_scap(self, point_lps_mm: Sequence[Any]) -> Vec3:
        return self.t_scap_from_lps.transform_point(point_lps_mm)

    def point_to_lps(self, point_scap_mm: Sequence[Any]) -> Vec3:
        return self.t_lps_from_scap.transform_point(point_scap_mm)

    def direction_to_scap(self, direction_lps: Sequence[Any]) -> Vec3:
        return self.t_scap_from_lps.transform_direction(direction_lps)

    def direction_to_lps(self, direction_scap: Sequence[Any]) -> Vec3:
        return self.t_lps_from_scap.transform_direction(direction_scap)

    def transform_to_scap(self, t_lps_from_implant: SE3Transform) -> SE3Transform:
        """Convert an implant local-to-LPS transform into scapular local frame."""
        t_lps_from_implant.require_verified_mm()
        return self.t_scap_from_lps.compose(t_lps_from_implant)


@dataclass(frozen=True)
class GlenoidOrientationMetrics:
    """Glenoid version and inclination relative to Friedman scapular frame."""

    version_rad: float
    inclination_rad: float
    version_deg: float
    inclination_deg: float
    angle_unit: str = ANGLE_UNIT


def compute_glenoid_orientation(
    frame: ScapularFrame,
    glenoid_outward_normal_lps: Sequence[Any],
) -> GlenoidOrientationMetrics:
    """
    Compute glenoid version and inclination relative to the Friedman scapular frame:
    - version > 0: anteversion (tilted anteriorly); version < 0: retroversion (tilted posteriorly).
    - inclination > 0: superior inclination; inclination < 0: inferior inclination.
    """
    if not isinstance(frame, ScapularFrame):
        raise GeometryValidationError("frame must be a validated ScapularFrame instance.")
    frame.verify_inverse_consistency(tol=1e-10)
    try:
        normal_lps = normalize_vec3(glenoid_outward_normal_lps, name="glenoid_outward_normal_lps")
    except SE3ValidationError as exc:
        raise GeometryValidationError(str(exc)) from exc
    n_scap = frame.direction_to_scap(normal_lps)
    n_lat = n_scap[0]
    if n_lat <= 1e-6:
        raise GeometryValidationError(
            "glenoid_outward_normal_lps must point laterally (dot with lateral axis > 1e-6)."
        )
    n_ant = frame.anterior_sign * n_scap[1]
    n_sup = n_scap[2]

    version_rad = math.atan2(n_ant, n_lat)
    inclination_rad = math.atan2(n_sup, n_lat)
    return GlenoidOrientationMetrics(
        version_rad=version_rad,
        inclination_rad=inclination_rad,
        version_deg=math.degrees(version_rad),
        inclination_deg=math.degrees(inclination_rad),
    )


def _signed_distance_to_ellipse_mm(y: float, z: float, a: float, b: float) -> float:
    """
    Exact signed Euclidean distance (mm) from 2D point (y, z) to axis-aligned ellipse
    (y / a)^2 + (z / b)^2 = 1.
    Returns: > 0 inside ellipse, 0 on boundary, < 0 outside ellipse.
    """
    u = abs(y)
    v = abs(z)
    rho = math.hypot(u / a, v / b)
    if abs(rho - 1.0) <= 1e-14:
        return 0.0

    # Orient so ea >= eb > 0
    if a >= b:
        eu, ev, ea, eb = u, v, a, b
    else:
        eu, ev, ea, eb = v, u, b, a

    if ev <= 1e-13 * eb:
        if eu >= ea:
            return ea - eu  # <= 0
        ea2_eb2 = ea * ea - eb * eb
        if ea2_eb2 <= 1e-15 or eu >= ea2_eb2 / ea:
            return math.hypot(ea - eu, ev) if ev == 0.0 else ea - eu
        x0 = (ea * ea * eu) / ea2_eb2
        y0 = eb * math.sqrt(max(0.0, 1.0 - (x0 / ea) ** 2))
        return math.hypot(eu - x0, ev - y0)

    if eu <= 1e-13 * ea:
        # Closest point on ellipse when eu == 0 and ea >= eb is (0, eb)
        return eb - ev

    # General strictly positive (eu, ev) quadrant.
    # Re-parameterize by s = t + eb^2 > 0 so denominators s and s + (ea^2 - eb^2)
    # never suffer float64 cancellation near t = -eb^2.
    ea2 = ea * ea
    eb2 = eb * eb
    diff2 = ea2 - eb2  # >= 0 because ea >= eb
    au = ea * eu
    bv = eb * ev

    def _g(s: float) -> float:
        return (au / (s + diff2)) ** 2 + (bv / s) ** 2 - 1.0

    if rho < 1.0:
        # Inside: g(eb^2) < 0, root in (0, eb^2).
        # Choosing s_lo <= 0.5*bv guarantees (bv / s_lo)^2 >= 4 -> g(s_lo) >= 3 > 0.
        s_lo = min(0.5 * eb2, 0.5 * bv)
        s_hi = eb2
    else:
        # Outside: g(eb^2) > 0, root in (eb^2, inf).
        s_lo = eb2
        span = max(au, bv, 1.0)
        s_hi = eb2 + span
        while _g(s_hi) > 0.0:
            span *= 2.0
            s_hi = eb2 + span

    for _ in range(80):
        mid = 0.5 * (s_lo + s_hi)
        if mid == s_lo or mid == s_hi:
            break
        if _g(mid) > 0.0:
            s_lo = mid
        else:
            s_hi = mid

    s_star = 0.5 * (s_lo + s_hi)
    x0 = (ea2 * eu) / (s_star + diff2)
    y0 = (eb2 * ev) / s_star
    dist = math.hypot(eu - x0, ev - y0)
    return dist if rho < 1.0 else -dist


@dataclass(frozen=True)
class SyntheticGlenoidVault:
    """
    Patient-specific analytical synthetic glenoid vault primitive in scapular local mm.

    Defined for medial depth d = -x_scap in [0, vault_depth_mm]:
    - At depth d, the cross-section is an axis-aligned ellipse centered at
      (anterior(d), superior(d)) with linearly tapering semi-axes:
        r_ap(d) = entry_radius_ap_mm * (1 - taper_ap * (d / vault_depth_mm))
        r_si(d) = entry_radius_si_mm * (1 - taper_si * (d / vault_depth_mm))
    - For cross-section radial evaluation beyond [0, vault_depth_mm], depth is clamped
      to [0, vault_depth_mm] so radii remain strictly positive while depth clearance
      independently reports axial perforation (d > vault_depth_mm) or proud protrusion (d < 0).

    Explicit limitation: analytical surrogate geometry for controlled A/T/E ablation;
    not patient CT bone segmentation.
    """

    vault_depth_mm: float
    entry_radius_ap_mm: float
    entry_radius_si_mm: float
    taper_ap: float = 0.35
    taper_si: float = 0.30
    center_anterior_mm: float = 0.0
    center_superior_mm: float = 0.0
    center_anterior_slope: float = 0.0
    center_superior_slope: float = 0.0
    coordinate_unit: str = LENGTH_UNIT
    unit_verified: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.unit_verified, bool) or not self.unit_verified or self.coordinate_unit != LENGTH_UNIT:
            raise GeometryValidationError(
                "SyntheticGlenoidVault requires unit_verified=True and coordinate_unit='mm'."
            )
        depth = _positive_float(self.vault_depth_mm, "vault_depth_mm")
        rap = _positive_float(self.entry_radius_ap_mm, "entry_radius_ap_mm")
        rsi = _positive_float(self.entry_radius_si_mm, "entry_radius_si_mm")
        tap = _finite_float(self.taper_ap, "taper_ap")
        tsi = _finite_float(self.taper_si, "taper_si")
        if not (0.0 <= tap < 0.99):
            raise GeometryValidationError(f"taper_ap must lie in [0.0, 0.99), got {tap}.")
        if not (0.0 <= tsi < 0.99):
            raise GeometryValidationError(f"taper_si must lie in [0.0, 0.99), got {tsi}.")
        c_ant = _finite_float(self.center_anterior_mm, "center_anterior_mm")
        c_sup = _finite_float(self.center_superior_mm, "center_superior_mm")
        s_ant = _finite_float(self.center_anterior_slope, "center_anterior_slope")
        s_sup = _finite_float(self.center_superior_slope, "center_superior_slope")

        object.__setattr__(self, "vault_depth_mm", depth)
        object.__setattr__(self, "entry_radius_ap_mm", rap)
        object.__setattr__(self, "entry_radius_si_mm", rsi)
        object.__setattr__(self, "taper_ap", tap)
        object.__setattr__(self, "taper_si", tsi)
        object.__setattr__(self, "center_anterior_mm", c_ant)
        object.__setattr__(self, "center_superior_mm", c_sup)
        object.__setattr__(self, "center_anterior_slope", s_ant)
        object.__setattr__(self, "center_superior_slope", s_sup)

    def cross_section_at_depth(
        self,
        depth_mm: float,
        anterior_sign: float,
    ) -> Tuple[float, float, float, float]:
        """Return (center_y_scap_mm, center_z_scap_mm, radius_ap_mm, radius_si_mm) at depth d."""
        if isinstance(anterior_sign, bool) or anterior_sign not in (-1.0, 1.0):
            raise GeometryValidationError(f"anterior_sign must be +1.0 or -1.0 (got {anterior_sign!r}).")
        d_clamped = min(max(_finite_float(depth_mm, "depth_mm"), 0.0), self.vault_depth_mm)
        frac = d_clamped / self.vault_depth_mm
        c_ant = self.center_anterior_mm + self.center_anterior_slope * d_clamped
        c_sup = self.center_superior_mm + self.center_superior_slope * d_clamped
        cy_scap = float(anterior_sign) * c_ant
        cz_scap = c_sup
        r_ap = self.entry_radius_ap_mm * (1.0 - self.taper_ap * frac)
        r_si = self.entry_radius_si_mm * (1.0 - self.taper_si * frac)
        return (cy_scap, cz_scap, r_ap, r_si)

    def point_depth_mm(self, point_scap_mm: Sequence[Any]) -> float:
        p = _validate_point_mm(point_scap_mm, "point_scap_mm")
        return -p[0]

    def depth_clearance_mm(self, point_scap_mm: Sequence[Any]) -> float:
        """Far-cortex depth margin (vault_depth_mm - depth_mm); negative means medial perforation."""
        return self.vault_depth_mm - self.point_depth_mm(point_scap_mm)

    def radial_clearance_mm(self, point_scap_mm: Sequence[Any], anterior_sign: float) -> float:
        """Signed Euclidean radial clearance (mm) to elliptical cortical wall at point depth."""
        if isinstance(anterior_sign, bool) or anterior_sign not in (-1.0, 1.0):
            raise GeometryValidationError(f"anterior_sign must be +1.0 or -1.0 (got {anterior_sign!r}).")
        p = _validate_point_mm(point_scap_mm, "point_scap_mm")
        d = -p[0]
        cy, cz, r_ap, r_si = self.cross_section_at_depth(d, anterior_sign)
        return _signed_distance_to_ellipse_mm(p[1] - cy, p[2] - cz, r_ap, r_si)


@dataclass(frozen=True)
class CylindricalHardwareSpec:
    """
    Cylindrical implant peg or screw specification in implant-local millimetres.

    Invariants:
    - length_mm > 0, radius_mm > 0
    - axis_local is normalized (||axis_local|| == 1)
    - tip_point_local_mm == entry_point_local_mm + length_mm * axis_local
    - entry_exemption_depth_mm >= 0 for screws; MUST be 0.0 for pegs (no peg cortex exemption).
    """

    component_id: str
    kind: HardwareKind
    entry_point_local_mm: Vec3
    axis_local: Vec3
    length_mm: float
    radius_mm: float
    entry_exemption_depth_mm: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.component_id, str) or not self.component_id.strip():
            raise GeometryValidationError("component_id must be a non-empty string.")
        if not isinstance(self.kind, HardwareKind):
            try:
                kind_enum = HardwareKind(self.kind)
            except ValueError as exc:
                raise GeometryValidationError(f"kind must be 'peg' or 'screw' (got {self.kind!r}).") from exc
            object.__setattr__(self, "kind", kind_enum)

        entry = _validate_point_mm(self.entry_point_local_mm, "entry_point_local_mm")
        try:
            axis = normalize_vec3(self.axis_local, name="axis_local")
        except SE3ValidationError as exc:
            raise GeometryValidationError(str(exc)) from exc
        length = _positive_float(self.length_mm, "length_mm")
        radius = _positive_float(self.radius_mm, "radius_mm")
        exemption = _nonnegative_float(self.entry_exemption_depth_mm, "entry_exemption_depth_mm")

        if self.kind == HardwareKind.peg and exemption > 0.0:
            raise GeometryValidationError(
                "Radial entry-cortex exemption is valid only for screws; peg must have entry_exemption_depth_mm == 0.0."
            )

        object.__setattr__(self, "entry_point_local_mm", entry)
        object.__setattr__(self, "axis_local", axis)
        object.__setattr__(self, "length_mm", length)
        object.__setattr__(self, "radius_mm", radius)
        object.__setattr__(self, "entry_exemption_depth_mm", exemption)

    @property
    def tip_point_local_mm(self) -> Vec3:
        return vec_add(self.entry_point_local_mm, vec_scale(self.axis_local, self.length_mm))

    @classmethod
    def from_endpoints(
        cls,
        component_id: str,
        kind: HardwareKind | str,
        entry_point_local_mm: Sequence[Any],
        tip_point_local_mm: Sequence[Any],
        radius_mm: float,
        entry_exemption_depth_mm: float = 0.0,
    ) -> "CylindricalHardwareSpec":
        entry = _validate_point_mm(entry_point_local_mm, "entry_point_local_mm")
        tip = _validate_point_mm(tip_point_local_mm, "tip_point_local_mm")
        delta = vec_sub(tip, entry)
        length = vec_norm(delta)
        if length <= 1e-9:
            raise GeometryValidationError("Hardware entry and tip endpoints must be distinct (length > 1e-9 mm).")
        axis = vec_scale(delta, 1.0 / length)
        return cls(
            component_id=component_id,
            kind=kind if isinstance(kind, HardwareKind) else HardwareKind(kind),
            entry_point_local_mm=entry,
            axis_local=axis,
            length_mm=length,
            radius_mm=radius_mm,
            entry_exemption_depth_mm=entry_exemption_depth_mm,
        )


@dataclass(frozen=True)
class SamplingLimitations:
    """Explicit discretization bounds and non-certification notice for finite solid sampling."""

    n_axial: int
    n_angular: int
    radial_fractions: Tuple[float, ...]
    total_points: int
    axial_step_mm: float
    angular_chord_mm: float
    angular_sagitta_mm: float
    is_continuous_containment_proof: bool = False
    approximation_notice: str = (
        "Finite solid point sampling gives a discrete lower/upper envelope approximation over "
        "sampled cylinder points only; it does not certify continuous swept-volume containment "
        "between axial stations or circumferential chords."
    )


@dataclass(frozen=True)
class SolidSamplingConfig:
    """Configuration for finite solid sampling of cylindrical pegs and screws."""

    n_axial: int = 11
    n_angular: int = 16
    radial_fractions: Tuple[float, ...] = (0.0, 0.5, 1.0)

    def __post_init__(self) -> None:
        if isinstance(self.n_axial, bool) or not isinstance(self.n_axial, int) or self.n_axial < 2:
            raise GeometryValidationError(f"n_axial must be an integer >= 2 (got {self.n_axial!r}).")
        if isinstance(self.n_angular, bool) or not isinstance(self.n_angular, int) or self.n_angular < 4:
            raise GeometryValidationError(f"n_angular must be an integer >= 4 (got {self.n_angular!r}).")

        try:
            fracs = tuple(_finite_float(f, "radial_fraction") for f in self.radial_fractions)
        except TypeError as exc:
            raise GeometryValidationError("radial_fractions must be a sequence of floats in [0, 1].") from exc
        if not fracs:
            raise GeometryValidationError("radial_fractions cannot be empty.")
        if any(f < 0.0 or f > 1.0 for f in fracs):
            raise GeometryValidationError(f"radial_fractions entries must lie in [0, 1], got {fracs}.")
        if 1.0 not in fracs:
            raise GeometryValidationError("radial_fractions must include 1.0 to sample the outer cortical surface.")
        object.__setattr__(self, "radial_fractions", fracs)

    def discretization_bounds(self, spec: CylindricalHardwareSpec, total_points: int) -> SamplingLimitations:
        axial_step = spec.length_mm / (self.n_axial - 1)
        half_step = math.pi / self.n_angular
        angular_chord = 2.0 * spec.radius_mm * math.sin(half_step)
        angular_sagitta = spec.radius_mm * (1.0 - math.cos(half_step))
        return SamplingLimitations(
            n_axial=self.n_axial,
            n_angular=self.n_angular,
            radial_fractions=self.radial_fractions,
            total_points=total_points,
            axial_step_mm=axial_step,
            angular_chord_mm=angular_chord,
            angular_sagitta_mm=angular_sagitta,
        )


def _orthonormal_perp_basis(axis: Vec3) -> Tuple[Vec3, Vec3]:
    """Construct two deterministic unit vectors perpendicular to unit vector axis."""
    ref: Vec3 = (1.0, 0.0, 0.0) if abs(axis[0]) < 0.8 else (0.0, 1.0, 0.0)
    u = normalize_vec3(vec_cross(axis, ref), name="perp_u")
    v = normalize_vec3(vec_cross(axis, u), name="perp_v")
    return u, v


def sample_cylinder_solid_local(
    spec: CylindricalHardwareSpec,
    config: Optional[SolidSamplingConfig] = None,
) -> Tuple[Tuple[Vec3, ...], SamplingLimitations]:
    """
    Generate deterministic finite solid sample points (mm) for a peg or screw in implant-local frame.
    Always includes axial station s = 0 (entry cap) and s = length_mm (tip cap), and deduplicates
    centerline r_frac = 0.0 to a single centerline point per axial station.
    """
    if not isinstance(spec, CylindricalHardwareSpec):
        raise GeometryValidationError("spec must be a CylindricalHardwareSpec instance.")
    if config is not None and not isinstance(config, SolidSamplingConfig):
        raise GeometryValidationError("config must be a SolidSamplingConfig instance or None.")
    cfg = config if config is not None else SolidSamplingConfig()
    u_dir, v_dir = _orthonormal_perp_basis(spec.axis_local)

    points: List[Vec3] = []
    angles = [2.0 * math.pi * k / cfg.n_angular for k in range(cfg.n_angular)]
    trig = [(math.cos(a), math.sin(a)) for a in angles]

    for i in range(cfg.n_axial):
        s = spec.length_mm * (i / (cfg.n_axial - 1))
        center = vec_add(spec.entry_point_local_mm, vec_scale(spec.axis_local, s))
        for r_frac in cfg.radial_fractions:
            if r_frac == 0.0:
                points.append(center)
            else:
                r = spec.radius_mm * r_frac
                for ca, sa in trig:
                    offset = vec_add(vec_scale(u_dir, r * ca), vec_scale(v_dir, r * sa))
                    points.append(vec_add(center, offset))

    limitations = cfg.discretization_bounds(spec, total_points=len(points))
    return tuple(points), limitations


@dataclass(frozen=True)
class HardwareClearanceResult:
    """
    Peg or screw containment & clearance evaluation against a SyntheticGlenoidVault.

    - Depth checks apply unconditionally to EVERY sampled point (never exempted).
    - Radial checks apply to all peg points, and to screw points with depth > entry_exemption_depth_mm.
    - When all screw points fall inside the radial entry-cortex exemption zone, radial_status is
      'not_applicable_all_exempt' and min_radial_clearance_mm is None (N/A-safe, never 0.0 or inf).
    """

    component_id: str
    kind: HardwareKind
    total_sampled_points: int
    evaluated_radial_points: int
    exempt_radial_points: int
    radial_status: RadialClearanceStatus
    min_radial_clearance_mm: Optional[float]
    radial_contained: Optional[bool]
    min_depth_clearance_mm: float
    min_entry_axial_mm: float
    max_entry_axial_mm: float
    depth_contained: bool
    overall_contained: bool
    sampled_entry_center_scap_mm: Vec3
    sampled_tip_center_scap_mm: Vec3
    sampled_centerline_length_mm: float
    limitations: SamplingLimitations


def evaluate_hardware_clearance(
    spec: CylindricalHardwareSpec,
    t_scap_from_implant: SE3Transform,
    vault: SyntheticGlenoidVault,
    frame: ScapularFrame,
    sampling_config: Optional[SolidSamplingConfig] = None,
) -> HardwareClearanceResult:
    """
    Transform a peg or screw into the scapular local frame and evaluate finite solid clearance
    against a SyntheticGlenoidVault. Validates all inputs at the evaluator boundary.
    """
    if not isinstance(spec, CylindricalHardwareSpec):
        raise GeometryValidationError("spec must be a CylindricalHardwareSpec instance.")
    if not isinstance(t_scap_from_implant, SE3Transform):
        raise GeometryValidationError("t_scap_from_implant must be an SE3Transform instance.")
    try:
        t_scap_from_implant.require_verified_mm()
    except SE3ValidationError as exc:
        raise GeometryValidationError(str(exc)) from exc
    if not isinstance(vault, SyntheticGlenoidVault):
        raise GeometryValidationError("vault must be a SyntheticGlenoidVault instance.")
    if not vault.unit_verified or vault.coordinate_unit != LENGTH_UNIT:
        raise GeometryValidationError("vault must have verified mm coordinates.")
    if not isinstance(frame, ScapularFrame):
        raise GeometryValidationError("frame must be a validated ScapularFrame instance.")
    frame.verify_inverse_consistency(tol=1e-10)
    if sampling_config is not None and not isinstance(sampling_config, SolidSamplingConfig):
        raise GeometryValidationError("sampling_config must be a SolidSamplingConfig instance or None.")

    local_points, limitations = sample_cylinder_solid_local(spec, config=sampling_config)

    entry_scap = t_scap_from_implant.transform_point(spec.entry_point_local_mm)
    tip_scap = t_scap_from_implant.transform_point(spec.tip_point_local_mm)
    centerline_len = vec_norm(vec_sub(tip_scap, entry_scap))

    min_depth_clearance = math.inf
    min_entry_axial = math.inf
    max_entry_axial = -math.inf

    radial_values: List[float] = []
    exempt_count = 0

    for p_local in local_points:
        p_scap = t_scap_from_implant.transform_point(p_local)
        d = vault.point_depth_mm(p_scap)
        depth_margin = vault.depth_clearance_mm(p_scap)

        # Depth applies unconditionally to EVERY point (pegs and screws alike, including entry zone).
        if depth_margin < min_depth_clearance:
            min_depth_clearance = depth_margin
        if d < min_entry_axial:
            min_entry_axial = d
        if d > max_entry_axial:
            max_entry_axial = d

        # Radial-only entry cortex exemption (allowed only for screws; peg exemption == 0.0).
        if spec.kind == HardwareKind.screw and d <= spec.entry_exemption_depth_mm:
            exempt_count += 1
        else:
            radial_values.append(vault.radial_clearance_mm(p_scap, frame.anterior_sign))

    depth_contained = (min_depth_clearance >= 0.0) and (min_entry_axial >= 0.0)

    if not radial_values:
        radial_status = RadialClearanceStatus.not_applicable_all_exempt
        min_radial: Optional[float] = None
        radial_contained: Optional[bool] = None
        overall_contained = depth_contained
    else:
        radial_status = RadialClearanceStatus.evaluated
        min_radial = min(radial_values)
        radial_contained = min_radial >= 0.0
        overall_contained = depth_contained and radial_contained

    return HardwareClearanceResult(
        component_id=spec.component_id,
        kind=spec.kind,
        total_sampled_points=len(local_points),
        evaluated_radial_points=len(radial_values),
        exempt_radial_points=exempt_count,
        radial_status=radial_status,
        min_radial_clearance_mm=min_radial,
        radial_contained=radial_contained,
        min_depth_clearance_mm=min_depth_clearance,
        min_entry_axial_mm=min_entry_axial,
        max_entry_axial_mm=max_entry_axial,
        depth_contained=depth_contained,
        overall_contained=overall_contained,
        sampled_entry_center_scap_mm=entry_scap,
        sampled_tip_center_scap_mm=tip_scap,
        sampled_centerline_length_mm=centerline_len,
        limitations=limitations,
    )
