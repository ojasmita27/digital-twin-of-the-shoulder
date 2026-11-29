"""
Canonical SE(3) Rigid Transform and Three.js Intrinsic Euler XYZ Helpers.

Defines the single authoritative rigid-body transformation convention used across
ShoulderTwin backend geometry calculations, implant planning, and future research
modules:

    p_world = R_XYZ @ p_local + t

where:
    - R_XYZ = R_x(rx) @ R_y(ry) @ R_z(rz) matches Three.js intrinsic Euler 'XYZ'
      (equivalent to extrinsic 'ZYX'), with angles (rx, ry, rz) in degrees.
    - R in SO(3): 3x3 orthonormal matrix with det(R) = +1.
    - t = [tx, ty, tz] in raw mesh coordinates (physical millimetres when
      unitVerified=True and coordinateUnit='mm'; raw unit metadata is preserved
      without silent conversion when unverified).
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Sequence, Tuple

CANONICAL_EULER_ORDER = "XYZ"


def euler_xyz_to_matrix(rotation_deg: Sequence[float]) -> List[List[float]]:
    """
    Convert intrinsic Euler 'XYZ' angles in degrees to a 3x3 rotation matrix:
        R_XYZ = R_x(rx) @ R_y(ry) @ R_z(rz)
    Matches THREE.Matrix4.makeRotationFromEuler(new THREE.Euler(rx, ry, rz, 'XYZ')).
    """
    if len(rotation_deg) != 3:
        raise ValueError("rotationDeg must contain exactly three angles.")
    rx, ry, rz = (math.radians(float(v)) for v in rotation_deg)
    if not (math.isfinite(rx) and math.isfinite(ry) and math.isfinite(rz)):
        raise ValueError("rotationDeg values must be finite.")

    a, b = math.cos(rx), math.sin(rx)
    c, d = math.cos(ry), math.sin(ry)
    e, f = math.cos(rz), math.sin(rz)

    return [
        [c * e, -c * f, d],
        [a * f + b * d * e, a * e - b * d * f, -b * c],
        [b * f - a * d * e, b * e + a * d * f, a * c],
    ]


def validate_rotation_matrix(rotation: Sequence[Sequence[float]], tol: float = 1e-6) -> List[List[float]]:
    """Validate that a 3x3 matrix belongs to SO(3): orthonormal columns and det(R) = +1."""
    if len(rotation) != 3 or any(len(row) != 3 for row in rotation):
        raise ValueError("rotationMatrix must be a 3x3 matrix.")
    mat = [[float(rotation[r][c]) for c in range(3)] for r in range(3)]
    if any(not math.isfinite(v) for row in mat for v in row):
        raise ValueError("rotationMatrix values must be finite.")

    # Check R^T @ R == I
    for i in range(3):
        for j in range(3):
            dot = sum(mat[k][i] * mat[k][j] for k in range(3))
            expected = 1.0 if i == j else 0.0
            if abs(dot - expected) > tol:
                raise ValueError("rotationMatrix must be orthonormal.")

    # Check det(R) == +1
    det = (
        mat[0][0] * (mat[1][1] * mat[2][2] - mat[1][2] * mat[2][1])
        - mat[0][1] * (mat[1][0] * mat[2][2] - mat[1][2] * mat[2][0])
        + mat[0][2] * (mat[1][0] * mat[2][1] - mat[1][1] * mat[2][0])
    )
    if abs(det - 1.0) > tol:
        raise ValueError("rotationMatrix must be proper right-handed (det = +1).")

    return mat


def compose_se3_from_transform(transform: Dict[str, Any]) -> Tuple[List[List[float]], List[float]]:
    """
    Resolve (R, t) in SE(3) from an implantTransform payload or legacy saved dict.
    - Reads explicit 'rotationMatrix' if provided and valid SO(3).
    - Otherwise converts 'rotationDeg' using canonical Three.js intrinsic 'XYZ'.
    - Missing rotation/translation defaults to identity/zero for legacy defensive safety.
    """
    raw_translation = transform.get("translation", [0.0, 0.0, 0.0])
    if len(raw_translation) != 3:
        raise ValueError("translation must contain three coordinates.")
    translation = [float(v) for v in raw_translation]
    if not all(math.isfinite(v) for v in translation):
        raise ValueError("translation values must be finite.")

    euler_order = transform.get("eulerOrder")
    if euler_order is not None and euler_order != CANONICAL_EULER_ORDER:
        raise ValueError(f"Unsupported eulerOrder '{euler_order}'; canonical convention is '{CANONICAL_EULER_ORDER}'.")

    if transform.get("rotationMatrix") is not None:
        rotation = validate_rotation_matrix(transform["rotationMatrix"])
    else:
        raw_rotation = transform.get("rotationDeg", [0.0, 0.0, 0.0])
        rotation = euler_xyz_to_matrix(raw_rotation)

    return rotation, translation


def transform_point_se3(
    point: Sequence[float],
    rotation: Sequence[Sequence[float]],
    translation: Sequence[float],
) -> List[float]:
    """Apply canonical SE(3) local-to-world transform: p_world = R @ p_local + t."""
    if len(point) != 3:
        raise ValueError("point must contain three coordinates.")
    px, py, pz = (float(v) for v in point)
    return [
        rotation[0][0] * px + rotation[0][1] * py + rotation[0][2] * pz + float(translation[0]),
        rotation[1][0] * px + rotation[1][1] * py + rotation[1][2] * pz + float(translation[1]),
        rotation[2][0] * px + rotation[2][1] * py + rotation[2][2] * pz + float(translation[2]),
    ]


def inverse_transform_point_se3(
    point_world: Sequence[float],
    rotation: Sequence[Sequence[float]],
    translation: Sequence[float],
) -> List[float]:
    """Apply exact inverse SE(3) world-to-local transform: p_local = R^T @ (p_world - t)."""
    if len(point_world) != 3:
        raise ValueError("point_world must contain three coordinates.")
    dx = float(point_world[0]) - float(translation[0])
    dy = float(point_world[1]) - float(translation[1])
    dz = float(point_world[2]) - float(translation[2])
    return [
        rotation[0][0] * dx + rotation[1][0] * dy + rotation[2][0] * dz,
        rotation[0][1] * dx + rotation[1][1] * dy + rotation[2][1] * dz,
        rotation[0][2] * dx + rotation[1][2] * dy + rotation[2][2] * dz,
    ]


def transform_local_point_xyz(point: Sequence[float], transform: Dict[str, Any]) -> List[float]:
    """Transform a point from implant-local coordinates into world/patient coordinates."""
    rotation, translation = compose_se3_from_transform(transform)
    return transform_point_se3(point, rotation, translation)
