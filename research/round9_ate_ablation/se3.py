"""
Canonical SO(3) / SE(3) rigid-body operations for ShoulderTwin A/T/E research.

Authoritative conventions (aligned with backend/app/services/transforms.py and three@0.186.1):
- Coordinate system: DICOM patient LPS (+X = Left, +Y = Posterior, +Z = Superior).
- Length unit: physical millimetres ("mm").
- Angle unit: radians ("rad") internally; explicit *_deg helpers handle degree inputs.
- Euler convention: intrinsic "XYZ" (R_XYZ = R_x(rx) @ R_y(ry) @ R_z(rz)).
- Rigid point map: p_world = R @ p_local + t, inverse p_local = R^T @ (p_world - t).
- Tangent / Lie algebra ordering: [omega_rad (3), rho_mm (3)] in se(3).

No clinical API, FastAPI, database, or React dependencies. Pure Python float64 stdlib.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, List, Sequence, Tuple

COORDINATE_SYSTEM = "DICOM_LPS"
LENGTH_UNIT = "mm"
ANGLE_UNIT = "rad"
CANONICAL_EULER_ORDER = "XYZ"
SE3_TANGENT_ORDER = ("omega_x_rad", "omega_y_rad", "omega_z_rad", "rho_x_mm", "rho_y_mm", "rho_z_mm")

Vec3 = Tuple[float, float, float]
Mat3 = Tuple[Vec3, Vec3, Vec3]
Mat4 = Tuple[
    Tuple[float, float, float, float],
    Tuple[float, float, float, float],
    Tuple[float, float, float, float],
    Tuple[float, float, float, float],
]

_SMALL_ANGLE_RAD = 1e-4
_DEFAULT_ROT_TOL = 1e-9


class SE3ValidationError(ValueError):
    """Raised when an SO(3), SE(3), tangent-space, or covariance input is invalid."""


def _as_finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise SE3ValidationError(f"{name} must be a real number, not bool.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise SE3ValidationError(f"{name} must be a real number.") from exc
    if not math.isfinite(num):
        raise SE3ValidationError(f"{name} must be finite (got {value!r}).")
    return num


def _validate_positive_tol(tol: Any, name: str = "tol") -> float:
    val = _as_finite_float(tol, name)
    if val <= 0.0:
        raise SE3ValidationError(f"{name} must be strictly positive (got {val}).")
    return val


def _validate_nonnegative_tol(tol: Any, name: str = "tol") -> float:
    val = _as_finite_float(tol, name)
    if val < 0.0:
        raise SE3ValidationError(f"{name} must be non-negative (got {val}).")
    return val


def validate_vec3(vec: Sequence[Any], name: str = "vector") -> Vec3:
    """Validate and normalize a 3D finite real vector."""
    try:
        items = list(vec)
    except TypeError as exc:
        raise SE3ValidationError(f"{name} must be a 3-element sequence.") from exc
    if len(items) != 3:
        raise SE3ValidationError(f"{name} must contain exactly 3 elements (got {len(items)}).")
    return (
        _as_finite_float(items[0], f"{name}[0]"),
        _as_finite_float(items[1], f"{name}[1]"),
        _as_finite_float(items[2], f"{name}[2]"),
    )


def validate_vector_n(vec: Sequence[Any], dim: int, name: str = "vector") -> Tuple[float, ...]:
    """Validate and normalize a finite real vector of expected dimension."""
    try:
        items = list(vec)
    except TypeError as exc:
        raise SE3ValidationError(f"{name} must be a sequence of length {dim}.") from exc
    if len(items) != dim:
        raise SE3ValidationError(f"{name} must contain exactly {dim} elements (got {len(items)}).")
    return tuple(_as_finite_float(items[i], f"{name}[{i}]") for i in range(dim))


def vec_norm(v: Vec3) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def vec_dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def vec_cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def vec_sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def vec_add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def vec_scale(v: Vec3, s: float) -> Vec3:
    return (v[0] * s, v[1] * s, v[2] * s)


def normalize_vec3(v: Sequence[Any], name: str = "vector", min_norm: float = 1e-12) -> Vec3:
    min_n = _validate_nonnegative_tol(min_norm, "min_norm")
    vec = validate_vec3(v, name)
    n = vec_norm(vec)
    if n <= min_n:
        raise SE3ValidationError(f"{name} norm ({n:.3e}) is too small to normalize.")
    return (vec[0] / n, vec[1] / n, vec[2] / n)


def identity_so3() -> Mat3:
    return (
        (1.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
        (0.0, 0.0, 1.0),
    )


def mat3_mul(a: Mat3, b: Mat3) -> Mat3:
    return tuple(
        tuple(sum(a[r][k] * b[k][c] for k in range(3)) for c in range(3))
        for r in range(3)
    )  # type: ignore[return-value]


def mat3_transpose(m: Mat3) -> Mat3:
    return (
        (m[0][0], m[1][0], m[2][0]),
        (m[0][1], m[1][1], m[2][1]),
        (m[0][2], m[1][2], m[2][2]),
    )


def mat3_vec(m: Mat3, v: Vec3) -> Vec3:
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def mat3_det(m: Mat3) -> float:
    return (
        m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
        - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
        + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
    )


def validate_so3(rotation: Sequence[Sequence[Any]], tol: float = _DEFAULT_ROT_TOL, name: str = "rotation") -> Mat3:
    """Validate that a 3x3 matrix belongs to SO(3): finite, orthonormal columns, det = +1."""
    tol_val = _validate_positive_tol(tol, "tol")
    try:
        rows = [list(r) for r in rotation]
    except TypeError as exc:
        raise SE3ValidationError(f"{name} must be a 3x3 matrix.") from exc
    if len(rows) != 3 or any(len(r) != 3 for r in rows):
        raise SE3ValidationError(f"{name} must be a 3x3 matrix.")

    mat: Mat3 = tuple(
        tuple(_as_finite_float(rows[r][c], f"{name}[{r}][{c}]") for c in range(3))
        for r in range(3)
    )  # type: ignore[assignment]

    for i in range(3):
        for j in range(3):
            dot = sum(mat[k][i] * mat[k][j] for k in range(3))
            expected = 1.0 if i == j else 0.0
            if abs(dot - expected) > tol_val:
                raise SE3ValidationError(
                    f"{name} is not orthonormal at ({i},{j}): R^T R[{i}][{j}]={dot:.6e} (tol={tol_val:.1e})."
                )

    det = mat3_det(mat)
    if abs(det - 1.0) > tol_val:
        raise SE3ValidationError(
            f"{name} must be proper right-handed SO(3) with det=+1 (got det={det:.6e})."
        )
    return mat


def skew_symmetric(omega: Sequence[Any]) -> Mat3:
    """Return [omega]_x skew-symmetric 3x3 matrix in so(3)."""
    wx, wy, wz = validate_vec3(omega, "omega")
    return (
        (0.0, -wz, wy),
        (wz, 0.0, -wx),
        (-wy, wx, 0.0),
    )


def vee_so3(skew: Sequence[Sequence[Any]], tol: float = 1e-9) -> Vec3:
    """Extract omega from a 3x3 skew-symmetric matrix in so(3)."""
    tol_val = _validate_positive_tol(tol, "tol")
    try:
        rows = [list(r) for r in skew]
    except TypeError as exc:
        raise SE3ValidationError("skew matrix must be 3x3.") from exc
    if len(rows) != 3 or any(len(r) != 3 for r in rows):
        raise SE3ValidationError("skew matrix must be 3x3.")
    m = tuple(tuple(_as_finite_float(rows[r][c], f"skew[{r}][{c}]") for c in range(3)) for r in range(3))
    for i in range(3):
        if abs(m[i][i]) > tol_val:
            raise SE3ValidationError(f"skew diagonal entry ({i},{i})={m[i][i]:.3e} exceeds tolerance.")
        for j in range(i + 1, 3):
            if abs(m[i][j] + m[j][i]) > tol_val:
                raise SE3ValidationError(f"skew matrix is not anti-symmetric at ({i},{j}).")
    return (
        0.5 * (m[2][1] - m[1][2]),
        0.5 * (m[0][2] - m[2][0]),
        0.5 * (m[1][0] - m[0][1]),
    )


def exp_so3(omega_rad: Sequence[Any]) -> Mat3:
    """
    Rodrigues exponential map so(3) -> SO(3) for axis-angle vector omega in radians.
    Uses 7th-order Taylor expansion near theta = 0 for machine-precision smoothness.
    """
    wx, wy, wz = validate_vec3(omega_rad, "omega_rad")
    theta2 = wx * wx + wy * wy + wz * wz
    theta = math.sqrt(theta2)

    if theta < _SMALL_ANGLE_RAD:
        a = 1.0 - theta2 / 6.0 + (theta2 * theta2) / 120.0 - (theta2 * theta2 * theta2) / 5040.0
        b = 0.5 - theta2 / 24.0 + (theta2 * theta2) / 720.0 - (theta2 * theta2 * theta2) / 40320.0
    else:
        a = math.sin(theta) / theta
        b = (1.0 - math.cos(theta)) / theta2

    # I + a*[w]_x + b*[w]_x^2
    # [w]_x^2 has off-diagonals w_i*w_j and diagonals -(w_j^2 + w_k^2)
    xx, yy, zz = wx * wx, wy * wy, wz * wz
    xy, xz, yz = wx * wy, wx * wz, wy * wz
    return (
        (1.0 - b * (yy + zz), -a * wz + b * xy, a * wy + b * xz),
        (a * wz + b * xy, 1.0 - b * (xx + zz), -a * wx + b * yz),
        (-a * wy + b * xz, a * wx + b * yz, 1.0 - b * (xx + yy)),
    )


def _rotation_to_unit_quaternion_pos_w(r: Mat3) -> Tuple[float, float, float, float]:
    """
    Shepperd's method: extract unit quaternion (w, x, y, z) with w >= 0 from SO(3).
    Accurately handles both theta -> 0 and theta -> pi without sin(theta) division blow-up.
    """
    tr = r[0][0] + r[1][1] + r[2][2]
    candidates = (
        1.0 + tr,
        1.0 + 2.0 * r[0][0] - tr,
        1.0 + 2.0 * r[1][1] - tr,
        1.0 + 2.0 * r[2][2] - tr,
    )
    branch = max(range(4), key=lambda idx: candidates[idx])

    if branch == 0:
        s = 2.0 * math.sqrt(max(candidates[0], 0.0))
        w = 0.25 * s
        x = (r[2][1] - r[1][2]) / s
        y = (r[0][2] - r[2][0]) / s
        z = (r[1][0] - r[0][1]) / s
    elif branch == 1:
        s = 2.0 * math.sqrt(max(candidates[1], 0.0))
        w = (r[2][1] - r[1][2]) / s
        x = 0.25 * s
        y = (r[0][1] + r[1][0]) / s
        z = (r[0][2] + r[2][0]) / s
    elif branch == 2:
        s = 2.0 * math.sqrt(max(candidates[2], 0.0))
        w = (r[0][2] - r[2][0]) / s
        x = (r[0][1] + r[1][0]) / s
        y = 0.25 * s
        z = (r[1][2] + r[2][1]) / s
    else:
        s = 2.0 * math.sqrt(max(candidates[3], 0.0))
        w = (r[1][0] - r[0][1]) / s
        x = (r[0][2] + r[2][0]) / s
        y = (r[1][2] + r[2][1]) / s
        z = 0.25 * s

    qnorm = math.sqrt(w * w + x * x + y * y + z * z)
    w, x, y, z = w / qnorm, x / qnorm, y / qnorm, z / qnorm
    if w < 0.0:
        w, x, y, z = -w, -x, -y, -z
    return (w, x, y, z)


def log_so3(rotation: Sequence[Sequence[Any]], tol: float = _DEFAULT_ROT_TOL) -> Vec3:
    """
    Principal logarithm SO(3) -> so(3), returning omega_rad with ||omega|| in [0, pi].
    Near theta = 0 uses Taylor series of atan2(s, w)/s; near theta = pi uses Shepperd's
    largest-diagonal quaternion branch to preserve full precision without 1/sin(theta) cancellation.
    """
    r = validate_so3(rotation, tol=tol, name="rotation")
    w, x, y, z = _rotation_to_unit_quaternion_pos_w(r)
    v_norm = math.sqrt(x * x + y * y + z * z)

    if v_norm < 1e-6:
        # theta = 2 * atan2(v_norm, w); 2*atan2(s, w)/s = 2/w * (1 - s^2/(3*w^2) + s^4/(5*w^4))
        ratio2 = (v_norm * v_norm) / (w * w)
        scale = (2.0 / w) * (1.0 - ratio2 / 3.0 + (ratio2 * ratio2) / 5.0)
        return (x * scale, y * scale, z * scale)

    theta = 2.0 * math.atan2(v_norm, w)
    scale = theta / v_norm
    return (x * scale, y * scale, z * scale)


def euler_xyz_rad_to_so3(rotation_rad: Sequence[Any]) -> Mat3:
    """
    Intrinsic Euler 'XYZ' angles in radians to SO(3):
        R_XYZ = R_x(rx) @ R_y(ry) @ R_z(rz)
    """
    rx, ry, rz = validate_vec3(rotation_rad, "rotation_rad")
    a, b = math.cos(rx), math.sin(rx)
    c, d = math.cos(ry), math.sin(ry)
    e, f = math.cos(rz), math.sin(rz)
    return (
        (c * e, -c * f, d),
        (a * f + b * d * e, a * e - b * d * f, -b * c),
        (b * f - a * d * e, b * e + a * d * f, a * c),
    )


def euler_xyz_deg_to_so3(rotation_deg: Sequence[Any]) -> Mat3:
    """Convert intrinsic Euler 'XYZ' angles in degrees to SO(3)."""
    rx, ry, rz = validate_vec3(rotation_deg, "rotation_deg")
    return euler_xyz_rad_to_so3((math.radians(rx), math.radians(ry), math.radians(rz)))


def so3_to_euler_xyz_rad(rotation: Sequence[Sequence[Any]], tol: float = _DEFAULT_ROT_TOL) -> Vec3:
    """Extract intrinsic Euler 'XYZ' angles in radians from SO(3), handling gimbal lock."""
    r = validate_so3(rotation, tol=tol, name="rotation")
    d = max(-1.0, min(1.0, r[0][2]))
    ry = math.asin(d)
    if abs(d) < 1.0 - 1e-9:
        rx = math.atan2(-r[1][2], r[2][2])
        rz = math.atan2(-r[0][1], r[0][0])
    elif d > 0.0:
        # ry = +pi/2: r[1][0] = sin(rx + rz), r[1][1] = cos(rx + rz)
        rx = math.atan2(r[1][0], r[1][1])
        rz = 0.0
    else:
        # ry = -pi/2: r[1][0] = sin(rz - rx), r[1][1] = cos(rz - rx)
        rx = math.atan2(-r[1][0], r[1][1])
        rz = 0.0
    return (rx, ry, rz)


def geodesic_distance_so3(r1: Sequence[Sequence[Any]], r2: Sequence[Sequence[Any]], tol: float = _DEFAULT_ROT_TOL) -> float:
    """Geodesic angle in radians between two rotations in SO(3) in [0, pi]."""
    tol_val = _validate_positive_tol(tol, "tol")
    m1 = validate_so3(r1, tol=tol_val, name="r1")
    m2 = validate_so3(r2, tol=tol_val, name="r2")
    delta = mat3_mul(mat3_transpose(m1), m2)
    return vec_norm(log_so3(delta, tol=max(tol_val, 1e-7)))


@dataclass(frozen=True)
class SE3Transform:
    """
    Validated rigid-body transform in SE(3) with explicit coordinate and unit provenance.

    Point transformation convention: p_world = rotation @ p_local + translation.
    """

    rotation: Mat3
    translation: Vec3
    coordinate_system: str = COORDINATE_SYSTEM
    length_unit: str = LENGTH_UNIT
    unit_verified: bool = True

    def __post_init__(self) -> None:
        rot = validate_so3(self.rotation, name="rotation")
        trans = validate_vec3(self.translation, name="translation")
        if self.coordinate_system != COORDINATE_SYSTEM:
            raise SE3ValidationError(
                f"Unsupported coordinate_system '{self.coordinate_system}'; expected '{COORDINATE_SYSTEM}'."
            )
        if not isinstance(self.unit_verified, bool):
            raise SE3ValidationError("unit_verified must be a boolean.")
        if self.unit_verified and self.length_unit != LENGTH_UNIT:
            raise SE3ValidationError(
                f"Verified SE3Transform length_unit must be '{LENGTH_UNIT}', got '{self.length_unit}'."
            )
        if not self.unit_verified and self.length_unit not in {LENGTH_UNIT, "unknown"}:
            raise SE3ValidationError(
                f"length_unit must be '{LENGTH_UNIT}' or 'unknown', got '{self.length_unit}'."
            )
        object.__setattr__(self, "rotation", rot)
        object.__setattr__(self, "translation", trans)

    @classmethod
    def identity(cls, unit_verified: bool = True) -> "SE3Transform":
        return cls(
            rotation=identity_so3(),
            translation=(0.0, 0.0, 0.0),
            coordinate_system=COORDINATE_SYSTEM,
            length_unit=LENGTH_UNIT if unit_verified else "unknown",
            unit_verified=unit_verified,
        )

    @classmethod
    def from_euler_xyz_rad(
        cls,
        translation_mm: Sequence[Any],
        rotation_rad: Sequence[Any],
        *,
        unit_verified: bool = True,
        length_unit: str = LENGTH_UNIT,
    ) -> "SE3Transform":
        return cls(
            rotation=euler_xyz_rad_to_so3(rotation_rad),
            translation=validate_vec3(translation_mm, "translation_mm"),
            coordinate_system=COORDINATE_SYSTEM,
            length_unit=length_unit,
            unit_verified=unit_verified,
        )

    @classmethod
    def from_euler_xyz_deg(
        cls,
        translation_mm: Sequence[Any],
        rotation_deg: Sequence[Any],
        *,
        unit_verified: bool = True,
        length_unit: str = LENGTH_UNIT,
    ) -> "SE3Transform":
        return cls(
            rotation=euler_xyz_deg_to_so3(rotation_deg),
            translation=validate_vec3(translation_mm, "translation_mm"),
            coordinate_system=COORDINATE_SYSTEM,
            length_unit=length_unit,
            unit_verified=unit_verified,
        )

    def to_matrix4x4(self) -> Mat4:
        r = self.rotation
        t = self.translation
        return (
            (r[0][0], r[0][1], r[0][2], t[0]),
            (r[1][0], r[1][1], r[1][2], t[1]),
            (r[2][0], r[2][1], r[2][2], t[2]),
            (0.0, 0.0, 0.0, 1.0),
        )

    def require_verified_mm(self) -> None:
        if not self.unit_verified or self.length_unit != LENGTH_UNIT:
            raise SE3ValidationError(
                "Physical mm SE(3) operation requires unit_verified=True and length_unit='mm'."
            )

    def inverse(self) -> "SE3Transform":
        rt = mat3_transpose(self.rotation)
        inv_t = mat3_vec(rt, (-self.translation[0], -self.translation[1], -self.translation[2]))
        return SE3Transform(
            rotation=rt,
            translation=inv_t,
            coordinate_system=self.coordinate_system,
            length_unit=self.length_unit,
            unit_verified=self.unit_verified,
        )

    def compose(self, other: "SE3Transform") -> "SE3Transform":
        """Compose self @ other (apply other first, then self)."""
        if self.unit_verified != other.unit_verified or self.length_unit != other.length_unit:
            raise SE3ValidationError(
                "Cannot compose SE3Transform objects with mismatched unit_verified or length_unit."
            )
        return SE3Transform(
            rotation=mat3_mul(self.rotation, other.rotation),
            translation=vec_add(mat3_vec(self.rotation, other.translation), self.translation),
            coordinate_system=self.coordinate_system,
            length_unit=self.length_unit,
            unit_verified=self.unit_verified,
        )

    def transform_point(self, point: Sequence[Any]) -> Vec3:
        p = validate_vec3(point, "point")
        return vec_add(mat3_vec(self.rotation, p), self.translation)

    def inverse_transform_point(self, point_world: Sequence[Any]) -> Vec3:
        pw = validate_vec3(point_world, "point_world")
        return mat3_vec(mat3_transpose(self.rotation), vec_sub(pw, self.translation))

    def transform_direction(self, direction: Sequence[Any]) -> Vec3:
        d = validate_vec3(direction, "direction")
        return mat3_vec(self.rotation, d)


def compose_se3(t_ab: SE3Transform, t_bc: SE3Transform) -> SE3Transform:
    return t_ab.compose(t_bc)


def invert_se3(transform: SE3Transform) -> SE3Transform:
    return transform.inverse()


def _left_jacobian_so3(omega: Vec3) -> Mat3:
    wx, wy, wz = omega
    theta2 = wx * wx + wy * wy + wz * wz
    theta = math.sqrt(theta2)
    if theta < _SMALL_ANGLE_RAD:
        b = 0.5 - theta2 / 24.0 + (theta2 * theta2) / 720.0 - (theta2 * theta2 * theta2) / 40320.0
        c = 1.0 / 6.0 - theta2 / 120.0 + (theta2 * theta2) / 5040.0 - (theta2 * theta2 * theta2) / 362880.0
    else:
        b = (1.0 - math.cos(theta)) / theta2
        c = (theta - math.sin(theta)) / (theta2 * theta)

    xx, yy, zz = wx * wx, wy * wy, wz * wz
    xy, xz, yz = wx * wy, wx * wz, wy * wz
    return (
        (1.0 - c * (yy + zz), -b * wz + c * xy, b * wy + c * xz),
        (b * wz + c * xy, 1.0 - c * (xx + zz), -b * wx + c * yz),
        (-b * wy + c * xz, b * wx + c * yz, 1.0 - c * (xx + yy)),
    )


def _left_jacobian_inv_so3(omega: Vec3) -> Mat3:
    wx, wy, wz = omega
    theta2 = wx * wx + wy * wy + wz * wz
    theta = math.sqrt(theta2)
    if theta < _SMALL_ANGLE_RAD:
        d = 1.0 / 12.0 + theta2 / 720.0 + (theta2 * theta2) / 30240.0
    else:
        # (1 - (theta / 2) * cot(theta / 2)) / theta^2; cot = cos/sin avoids singularity at theta = pi.
        half = 0.5 * theta
        cot_half = math.cos(half) / math.sin(half)
        d = (1.0 - half * cot_half) / theta2

    xx, yy, zz = wx * wx, wy * wy, wz * wz
    xy, xz, yz = wx * wy, wx * wz, wy * wz
    return (
        (1.0 - d * (yy + zz), 0.5 * wz + d * xy, -0.5 * wy + d * xz),
        (-0.5 * wz + d * xy, 1.0 - d * (xx + zz), 0.5 * wx + d * yz),
        (0.5 * wy + d * xz, -0.5 * wx + d * yz, 1.0 - d * (xx + yy)),
    )


def exp_se3(twist_6: Sequence[Any], *, unit_verified: bool = True) -> SE3Transform:
    """
    Exponential map se(3) -> SE(3) for 6-vector [omega_rad (3), rho_mm (3)].
    Returns T such that R = exp(omega) and t = V(omega) @ rho.
    """
    vals = validate_vector_n(twist_6, 6, "twist_6")
    omega = (vals[0], vals[1], vals[2])
    rho = (vals[3], vals[4], vals[5])
    rot = exp_so3(omega)
    v_mat = _left_jacobian_so3(omega)
    trans = mat3_vec(v_mat, rho)
    return SE3Transform(
        rotation=rot,
        translation=trans,
        coordinate_system=COORDINATE_SYSTEM,
        length_unit=LENGTH_UNIT if unit_verified else "unknown",
        unit_verified=unit_verified,
    )


def log_se3(transform: SE3Transform) -> Tuple[float, float, float, float, float, float]:
    """
    Principal logarithm SE(3) -> se(3), returning (wx, wy, wz, rho_x, rho_y, rho_z)
    in (rad, rad, rad, mm, mm, mm).
    """
    omega = log_so3(transform.rotation)
    v_inv = _left_jacobian_inv_so3(omega)
    rho = mat3_vec(v_inv, transform.translation)
    return (omega[0], omega[1], omega[2], rho[0], rho[1], rho[2])


def se3_error(actual: SE3Transform, target: SE3Transform) -> Tuple[float, float]:
    """Return (rotation_geodesic_rad, translation_l2_mm) between two verified SE3Transforms."""
    actual.require_verified_mm()
    target.require_verified_mm()
    delta = target.inverse().compose(actual)
    rot_rad = vec_norm(log_so3(delta.rotation))
    trans_mm = vec_norm(vec_sub(actual.translation, target.translation))
    return (rot_rad, trans_mm)


def _jacobi_symmetric_eigen(
    matrix: Sequence[Sequence[Any]],
    dim: int,
    sym_tol: float = 1e-9,
) -> Tuple[Tuple[float, ...], Tuple[Tuple[float, ...], ...]]:
    """
    Validate symmetry and compute (sorted_eigenvalues, eigenvectors_as_columns) of a
    dim x dim symmetric matrix using classical Jacobi cyclic diagonalization.
    """
    if isinstance(dim, bool) or not isinstance(dim, int) or dim <= 0:
        raise SE3ValidationError("Matrix dimension must be a positive integer.")
    sym_tol_val = _validate_positive_tol(sym_tol, "sym_tol")
    try:
        rows = [list(r) for r in matrix]
    except TypeError as exc:
        raise SE3ValidationError(f"Expected {dim}x{dim} matrix.") from exc
    if len(rows) != dim or any(len(r) != dim for r in rows):
        raise SE3ValidationError(f"Expected {dim}x{dim} matrix.")

    a: List[List[float]] = [
        [_as_finite_float(rows[r][c], f"matrix[{r}][{c}]") for c in range(dim)]
        for r in range(dim)
    ]

    for i in range(dim):
        for j in range(i + 1, dim):
            scale = max(1.0, abs(a[i][j]), abs(a[j][i]))
            if abs(a[i][j] - a[j][i]) > sym_tol_val * scale:
                raise SE3ValidationError(
                    f"Matrix is not symmetric at ({i},{j}): {a[i][j]} vs {a[j][i]}."
                )
            avg = 0.5 * (a[i][j] + a[j][i])
            a[i][j] = avg
            a[j][i] = avg

    v: List[List[float]] = [[1.0 if r == c else 0.0 for c in range(dim)] for r in range(dim)]
    if dim == 1:
        return (a[0][0],), ((1.0,),)

    max_sweeps = 64
    for _ in range(max_sweeps):
        p, q = 0, 1
        max_off = 0.0
        for i in range(dim):
            for j in range(i + 1, dim):
                val = abs(a[i][j])
                if val > max_off:
                    max_off = val
                    p, q = i, j
        if max_off <= 1e-15:
            break

        app = a[p][p]
        aqq = a[q][q]
        apq = a[p][q]
        tau = (aqq - app) / (2.0 * apq)
        t = math.copysign(1.0 / (abs(tau) + math.sqrt(1.0 + tau * tau)), tau) if tau != 0.0 else 1.0
        c = 1.0 / math.sqrt(1.0 + t * t)
        s = t * c

        a[p][p] = app - t * apq
        a[q][q] = aqq + t * apq
        a[p][q] = 0.0
        a[q][p] = 0.0

        for k in range(dim):
            if k == p or k == q:
                continue
            akp = a[k][p]
            akq = a[k][q]
            a[k][p] = c * akp - s * akq
            a[p][k] = a[k][p]
            a[k][q] = s * akp + c * akq
            a[q][k] = a[k][q]

        for k in range(dim):
            vkp = v[k][p]
            vkq = v[k][q]
            v[k][p] = c * vkp - s * vkq
            v[k][q] = s * vkp + c * vkq

    pairs = sorted(((a[i][i], i) for i in range(dim)), key=lambda item: item[0])
    eigvals = tuple(p[0] for p in pairs)
    eigvecs = tuple(tuple(v[r][p[1]] for p in pairs) for r in range(dim))
    return eigvals, eigvecs


def symmetric_eigenvalues(matrix: Sequence[Sequence[Any]], dim: int, sym_tol: float = 1e-9) -> Tuple[float, ...]:
    """
    Validate symmetry and compute sorted real eigenvalues of a dim x dim symmetric matrix.
    """
    eigvals, _ = _jacobi_symmetric_eigen(matrix, dim=dim, sym_tol=sym_tol)
    return eigvals


def validate_covariance_matrix(
    covariance: Sequence[Sequence[Any]],
    dim: int,
    *,
    sym_tol: float = 1e-9,
    psd_tol: float = 1e-10,
    require_positive_definite: bool = False,
    name: str = "covariance",
) -> Tuple[Tuple[float, ...], ...]:
    """
    Validate a dim x dim covariance matrix:
    - finite real entries (no NaN, Inf, bool)
    - symmetric within sym_tol
    - positive semi-definite (min eigenvalue >= -psd_tol), or strictly positive definite (> psd_tol)
    Returns a symmetrized immutable tuple-of-tuples copy.
    """
    if not isinstance(require_positive_definite, bool):
        raise SE3ValidationError("require_positive_definite must be a boolean.")
    psd_tol_val = _validate_nonnegative_tol(psd_tol, "psd_tol")
    eigvals, _ = _jacobi_symmetric_eigen(covariance, dim=dim, sym_tol=sym_tol)
    min_eig = eigvals[0]
    if require_positive_definite:
        if min_eig <= psd_tol_val:
            raise SE3ValidationError(
                f"{name} must be strictly positive definite (min eigenvalue={min_eig:.3e} <= {psd_tol_val:.1e})."
            )
    else:
        if min_eig < -psd_tol_val:
            raise SE3ValidationError(
                f"{name} must be positive semi-definite (min eigenvalue={min_eig:.3e} < -{psd_tol_val:.1e})."
            )

    rows = [list(r) for r in covariance]
    mat = [[float(rows[r][c]) for c in range(dim)] for r in range(dim)]
    for i in range(dim):
        for j in range(i + 1, dim):
            avg = 0.5 * (mat[i][j] + mat[j][i])
            mat[i][j] = avg
            mat[j][i] = avg
    return tuple(tuple(row) for row in mat)


def symmetric_matrix_sqrt(
    covariance: Sequence[Sequence[Any]],
    dim: int,
    *,
    sym_tol: float = 1e-9,
    psd_tol: float = 1e-10,
    name: str = "covariance",
) -> Tuple[Tuple[float, ...], ...]:
    """
    Compute symmetric PSD matrix square root S = Q @ diag(sqrt(max(eig, 0))) @ Q^T
    such that S @ S^T == covariance. Supports rank-deficient and zero covariances.
    """
    validated = validate_covariance_matrix(
        covariance, dim=dim, sym_tol=sym_tol, psd_tol=psd_tol, name=name
    )
    eigvals, eigvecs = _jacobi_symmetric_eigen(validated, dim=dim, sym_tol=sym_tol)
    sqrt_eigs = [math.sqrt(max(val, 0.0)) for val in eigvals]
    out: List[Tuple[float, ...]] = []
    for r in range(dim):
        row = []
        for c in range(dim):
            val = sum(eigvecs[r][k] * sqrt_eigs[k] * eigvecs[c][k] for k in range(dim))
            row.append(val)
        out.append(tuple(row))
    return tuple(out)
