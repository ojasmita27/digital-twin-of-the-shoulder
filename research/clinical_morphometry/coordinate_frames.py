"""
Coordinate systems, physical unit verification, RAS <-> DICOM LPS transforms,
landmark schema extraction, and deterministic SE(3) / linear algebra utilities
for the isolated ShoulderTwin clinical morphometry research package.

Authoritative conventions:
- Canonical anatomical frame: DICOM_LPS (+X = Left, +Y = Posterior, +Z = Superior) in mm.
- RAS (+X = Right, +Y = Anterior, +Z = Superior) converts to DICOM_LPS via diag(-1, -1, +1),
  which is a proper right-handed rotation R_z(pi) in SO(3) (det = +1).
- Reuses validated SE(3) primitives and ScapularLandmarks / ScapularFrame from
  research.round9_ate_ablation without duplicating SE(3) or ScapularFrame classes.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from research.round9_ate_ablation.geometry import (
    DEFAULT_MIN_SIN_ANGLE,
    AnatomicalSide,
    GeometryValidationError,
    ScapularFrame,
    ScapularLandmarks,
)
from research.round9_ate_ablation.se3 import (
    CANONICAL_EULER_ORDER,
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    SE3Transform,
    SE3ValidationError,
    euler_xyz_deg_to_so3,
    normalize_vec3,
    validate_so3,
    validate_vec3,
    vec_add,
    vec_cross,
    vec_dot,
    vec_norm,
    vec_scale,
    vec_sub,
)

from .result_types import CoordinateFrameName, MorphometryValidationError, Vec3

SUPPORTED_LENGTH_TO_MM: Dict[str, float] = {
    "mm": 1.0,
    "cm": 10.0,
    "in": 25.4,
    "m": 1000.0,
}

_COORDINATE_SYSTEM_ALIASES: Dict[str, CoordinateFrameName] = {
    "DICOM_LPS": CoordinateFrameName.DICOM_LPS,
    "DICOM PATIENT LPS": CoordinateFrameName.DICOM_LPS,
    "LPS": CoordinateFrameName.DICOM_LPS,
    "RAS": CoordinateFrameName.RAS,
    "NIFTI_RAS": CoordinateFrameName.RAS,
}

# Canonical landmark names matching backend/app/services/dicom_service.py and research labels
_LANDMARK_ALIASES: Dict[str, Tuple[str, ...]] = {
    "glenoid_center": ("glenoid center", "glenoid_center", "glenoid_center_mm"),
    "glenoid_superior": ("glenoid superior point", "glenoid_superior", "glenoid_superior_mm", "glenoid_sup"),
    "glenoid_inferior": ("glenoid inferior point", "glenoid_inferior", "glenoid_inferior_mm", "glenoid_inf"),
    "trigonum_scapulae": ("trigonum scapulae", "trigonum_scapulae", "trigonum_scapulae_mm", "trigonum"),
    "inferior_angle": ("inferior angle", "inferior_angle", "inferior_angle_mm", "angulus_inferior"),
    "glenoid_anterior": ("glenoid anterior point", "glenoid anterior rim", "glenoid_anterior", "glenoid_anterior_mm"),
    "glenoid_posterior": ("glenoid posterior point", "glenoid posterior rim", "glenoid_posterior", "glenoid_posterior_mm"),
    "supraspinatus_fossa_medial": (
        "supraspinatus fossa medial",
        "supraspinatus_fossa_medial",
        "supraspinatus_fossa_medial_mm",
    ),
    "supraspinatus_fossa_lateral": (
        "supraspinatus fossa lateral",
        "supraspinatus_fossa_lateral",
        "supraspinatus_fossa_lateral_mm",
    ),
    "humeral_head_center": ("humeral head center", "humeral_head_center", "humeral_head_center_mm"),
    "humeral_shaft_axis": ("humeral shaft axis", "humeral_shaft_axis", "humeral_shaft_point_mm"),
    "acromion": ("acromion", "acromion_mm"),
    "coracoid": ("coracoid process", "coracoid", "coracoid_mm"),
    "scapular_spine": ("scapular spine", "scapular_spine", "scapular_spine_mm"),
}


def as_finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise MorphometryValidationError(f"{name} must be a real number, not bool.")
    try:
        val = float(value)
    except (TypeError, ValueError) as exc:
        raise MorphometryValidationError(f"{name} must be a real number.") from exc
    if not math.isfinite(val):
        raise MorphometryValidationError(f"{name} must be finite (got {value!r}).")
    return val


def as_positive_float(value: Any, name: str) -> float:
    val = as_finite_float(value, name)
    if val <= 0.0:
        raise MorphometryValidationError(f"{name} must be strictly positive (got {val}).")
    return val


def normalize_coordinate_system(coord_sys: str) -> CoordinateFrameName:
    if not isinstance(coord_sys, str) or not coord_sys.strip():
        raise MorphometryValidationError("coordinate_system must be a non-empty string.")
    key = coord_sys.strip().upper()
    if key not in _COORDINATE_SYSTEM_ALIASES:
        raise MorphometryValidationError(
            f"Unsupported coordinate_system '{coord_sys}'. Expected 'DICOM_LPS' or 'RAS'."
        )
    return _COORDINATE_SYSTEM_ALIASES[key]


def unit_scale_to_mm(coordinate_unit: str, *, unit_verified: bool = True) -> float:
    if not isinstance(unit_verified, bool):
        raise MorphometryValidationError("unit_verified must be a boolean.")
    if not unit_verified:
        raise MorphometryValidationError(
            "Fail-closed unit policy: quantitative morphometry requires unit_verified=True."
        )
    if not isinstance(coordinate_unit, str) or not coordinate_unit.strip():
        raise MorphometryValidationError("coordinate_unit must be a non-empty string.")
    key = coordinate_unit.strip().lower()
    if key not in SUPPORTED_LENGTH_TO_MM:
        raise MorphometryValidationError(
            f"Unsupported or unverified coordinate_unit '{coordinate_unit}'. "
            f"Supported units: {sorted(SUPPORTED_LENGTH_TO_MM)}."
        )
    return SUPPORTED_LENGTH_TO_MM[key]


def ras_point_to_lps(point_ras: Sequence[Any]) -> Vec3:
    """Convert a 3D point or direction vector from RAS (+R,+A,+S) to DICOM_LPS (+L,+P,+S)."""
    try:
        x, y, z = validate_vec3(point_ras, "point_ras")
    except SE3ValidationError as exc:
        raise MorphometryValidationError(str(exc)) from exc
    return (-x, -y, z)


def lps_point_to_ras(point_lps: Sequence[Any]) -> Vec3:
    """Convert a 3D point or direction vector from DICOM_LPS (+L,+P,+S) to RAS (+R,+A,+S)."""
    try:
        x, y, z = validate_vec3(point_lps, "point_lps")
    except SE3ValidationError as exc:
        raise MorphometryValidationError(str(exc)) from exc
    return (-x, -y, z)


def to_canonical_lps_mm(
    point: Sequence[Any],
    *,
    coordinate_system: str = COORDINATE_SYSTEM,
    coordinate_unit: str = LENGTH_UNIT,
    unit_verified: bool = True,
    name: str = "point",
) -> Vec3:
    """Validate and convert a 3D point into canonical DICOM_LPS millimetres."""
    frame_name = normalize_coordinate_system(coordinate_system)
    scale = unit_scale_to_mm(coordinate_unit, unit_verified=unit_verified)
    try:
        px, py, pz = validate_vec3(point, name)
    except SE3ValidationError as exc:
        raise MorphometryValidationError(str(exc)) from exc
    scaled = (px * scale, py * scale, pz * scale)
    if frame_name == CoordinateFrameName.RAS:
        return ras_point_to_lps(scaled)
    return scaled


def points_to_canonical_lps_mm(
    points: Iterable[Sequence[Any]],
    *,
    coordinate_system: str = COORDINATE_SYSTEM,
    coordinate_unit: str = LENGTH_UNIT,
    unit_verified: bool = True,
    name: str = "points",
) -> Tuple[Vec3, ...]:
    """Validate and convert an iterable of 3D points into canonical DICOM_LPS millimetres."""
    frame_name = normalize_coordinate_system(coordinate_system)
    scale = unit_scale_to_mm(coordinate_unit, unit_verified=unit_verified)
    out: List[Vec3] = []
    try:
        iterator = iter(points)
    except TypeError as exc:
        raise MorphometryValidationError(f"{name} must be an iterable of 3D points.") from exc
    for idx, pt in enumerate(iterator):
        try:
            px, py, pz = validate_vec3(pt, f"{name}[{idx}]")
        except SE3ValidationError as exc:
            raise MorphometryValidationError(str(exc)) from exc
        if frame_name == CoordinateFrameName.RAS:
            out.append((-px * scale, -py * scale, pz * scale))
        else:
            out.append((px * scale, py * scale, pz * scale))
    return tuple(out)


def direction_to_canonical_lps(
    direction: Sequence[Any],
    *,
    coordinate_system: str = COORDINATE_SYSTEM,
    name: str = "direction",
) -> Vec3:
    """Validate, convert (RAS -> LPS if needed), and unit-normalize a 3D direction vector."""
    frame_name = normalize_coordinate_system(coordinate_system)
    try:
        vec = validate_vec3(direction, name)
        if frame_name == CoordinateFrameName.RAS:
            vec = (-vec[0], -vec[1], vec[2])
        return normalize_vec3(vec, name=name)
    except SE3ValidationError as exc:
        raise MorphometryValidationError(str(exc)) from exc


@dataclass(frozen=True)
class AnatomicalLandmarkSet:
    """
    Canonical research landmark bundle in verified DICOM_LPS millimetres.

    Distinct from Round 9/10 `ScapularLandmarks` because clinical morphometry may
    receive partial landmark subsets (e.g. missing Trigonum Scapulae) or extra
    landmarks (glenoid anterior/posterior rim, supraspinatus fossa line, humeral
    landmarks). Never substitutes `scapular_spine_mm` for `trigonum_scapulae_mm`.
    """

    side: Optional[AnatomicalSide] = None
    glenoid_center_mm: Optional[Vec3] = None
    glenoid_superior_mm: Optional[Vec3] = None
    glenoid_inferior_mm: Optional[Vec3] = None
    glenoid_anterior_mm: Optional[Vec3] = None
    glenoid_posterior_mm: Optional[Vec3] = None
    trigonum_scapulae_mm: Optional[Vec3] = None
    inferior_angle_mm: Optional[Vec3] = None
    supraspinatus_fossa_medial_mm: Optional[Vec3] = None
    supraspinatus_fossa_lateral_mm: Optional[Vec3] = None
    humeral_head_center_mm: Optional[Vec3] = None
    humeral_shaft_axis_point_mm: Optional[Vec3] = None
    acromion_mm: Optional[Vec3] = None
    coracoid_mm: Optional[Vec3] = None
    scapular_spine_mm: Optional[Vec3] = None
    coordinate_system: str = COORDINATE_SYSTEM
    coordinate_unit: str = LENGTH_UNIT
    unit_verified: bool = True
    provenance_notes: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.coordinate_system != COORDINATE_SYSTEM:
            raise MorphometryValidationError(
                f"AnatomicalLandmarkSet requires canonical coordinate_system='{COORDINATE_SYSTEM}' "
                f"(got '{self.coordinate_system}'). Use AnatomicalLandmarkSet.from_landmarks_dict(...) to convert RAS inputs."
            )
        if not isinstance(self.unit_verified, bool) or not self.unit_verified or self.coordinate_unit != LENGTH_UNIT:
            raise MorphometryValidationError(
                "AnatomicalLandmarkSet requires unit_verified=True and coordinate_unit='mm'."
            )
        if self.side is not None and not isinstance(self.side, AnatomicalSide):
            try:
                object.__setattr__(self, "side", AnatomicalSide(str(self.side).lower()))
            except ValueError as exc:
                raise MorphometryValidationError(f"side must be 'left' or 'right' (got {self.side!r}).") from exc

        for field_name in (
            "glenoid_center_mm",
            "glenoid_superior_mm",
            "glenoid_inferior_mm",
            "glenoid_anterior_mm",
            "glenoid_posterior_mm",
            "trigonum_scapulae_mm",
            "inferior_angle_mm",
            "supraspinatus_fossa_medial_mm",
            "supraspinatus_fossa_lateral_mm",
            "humeral_head_center_mm",
            "humeral_shaft_axis_point_mm",
            "acromion_mm",
            "coracoid_mm",
            "scapular_spine_mm",
        ):
            val = getattr(self, field_name)
            if val is not None:
                try:
                    object.__setattr__(self, field_name, validate_vec3(val, field_name))
                except SE3ValidationError as exc:
                    raise MorphometryValidationError(str(exc)) from exc

    @classmethod
    def from_landmarks_dict(
        cls,
        landmarks_by_name: Mapping[str, Sequence[Any]],
        *,
        side: Optional[AnatomicalSide | str] = None,
        coordinate_system: str = COORDINATE_SYSTEM,
        coordinate_unit: str = LENGTH_UNIT,
        unit_verified: bool = True,
    ) -> "AnatomicalLandmarkSet":
        """
        Construct an AnatomicalLandmarkSet from named landmark coordinates in DICOM_LPS or RAS
        and any supported verified length unit ('mm', 'cm', 'in', 'm').
        """
        canonical_fields = (
            "glenoid_center_mm",
            "glenoid_superior_mm",
            "glenoid_inferior_mm",
            "glenoid_anterior_mm",
            "glenoid_posterior_mm",
            "trigonum_scapulae_mm",
            "inferior_angle_mm",
            "supraspinatus_fossa_medial_mm",
            "supraspinatus_fossa_lateral_mm",
            "humeral_head_center_mm",
            "humeral_shaft_axis_point_mm",
            "acromion_mm",
            "coracoid_mm",
            "scapular_spine_mm",
        )
        converted: Dict[str, Vec3] = {}
        for key, pt in landmarks_by_name.items():
            target_key = key if key.endswith("_mm") else f"{key}_mm"
            if target_key not in canonical_fields:
                raise MorphometryValidationError(f"Unknown landmark field '{key}'.")
            converted[target_key] = to_canonical_lps_mm(
                pt,
                coordinate_system=coordinate_system,
                coordinate_unit=coordinate_unit,
                unit_verified=unit_verified,
                name=key,
            )
        return cls(side=side, **converted)  # type: ignore[arg-type]

    def missing_for_scapular_frame(self) -> Tuple[str, ...]:
        missing: List[str] = []
        if self.side is None:
            missing.append("side")
        if self.glenoid_center_mm is None:
            missing.append("glenoid_center_mm")
        if self.glenoid_superior_mm is None:
            missing.append("glenoid_superior_mm")
        if self.glenoid_inferior_mm is None:
            missing.append("glenoid_inferior_mm")
        if self.trigonum_scapulae_mm is None:
            missing.append("trigonum_scapulae_mm")
        return tuple(missing)

    def build_scapular_frame(
        self,
        *,
        min_sin_angle: float = DEFAULT_MIN_SIN_ANGLE,
        min_segment_length_mm: float = 1e-6,
    ) -> Tuple[Optional[ScapularFrame], Tuple[str, ...], Optional[str]]:
        """
        Attempt to build a verified Round 9/10 ScapularFrame without guessing missing anatomy.
        Returns (frame_or_None, missing_fields, error_reason).
        """
        missing = self.missing_for_scapular_frame()
        if missing:
            return None, missing, f"Missing required scapular frame inputs: {', '.join(missing)}."
        try:
            lm = ScapularLandmarks(
                side=self.side,  # type: ignore[arg-type]
                glenoid_center_mm=self.glenoid_center_mm,  # type: ignore[arg-type]
                glenoid_superior_mm=self.glenoid_superior_mm,  # type: ignore[arg-type]
                glenoid_inferior_mm=self.glenoid_inferior_mm,  # type: ignore[arg-type]
                trigonum_scapulae_mm=self.trigonum_scapulae_mm,  # type: ignore[arg-type]
                inferior_angle_mm=self.inferior_angle_mm,
                coordinate_system=COORDINATE_SYSTEM,
                coordinate_unit=LENGTH_UNIT,
                unit_verified=True,
                min_sin_angle=min_sin_angle,
                min_segment_length_mm=min_segment_length_mm,
            )
            return ScapularFrame.from_landmarks(lm), (), None
        except GeometryValidationError as exc:
            return None, (), str(exc)

    @classmethod
    def from_case_landmarks(
        cls,
        landmarks: Sequence[Mapping[str, Any]],
        *,
        side: Optional[AnatomicalSide | str] = None,
        default_coordinate_system: str = COORDINATE_SYSTEM,
        default_coordinate_unit: str = LENGTH_UNIT,
        require_verified_units: bool = True,
        require_explicit_unit_metadata: bool = True,
        allow_unverified_landmarks: bool = False,
    ) -> "AnatomicalLandmarkSet":
        """
        Parse ShoulderTwin case landmark dicts (`case.landmarks`) into canonical DICOM_LPS mm.

        Note on existing codebase behavior:
        - `dicom_service.detect_shoulder_landmarks` sets `source="ai_assisted"`,
          `status="manual_review_required"`, and omits `coordinateUnit`/`unitVerified`.
        - When `require_explicit_unit_metadata=True`, landmarks lacking explicit unit metadata
          are rejected instead of silently assumed to be mm. Callers inspecting legacy CT
          pipeline outputs where DICOM_LPS mm provenance was verified out-of-band may pass
          `require_explicit_unit_metadata=False` with verified defaults, which records an
          explicit assumption in `provenance_notes`.
        """
        normalized_by_key: Dict[str, str] = {}
        for canonical_key, aliases in _LANDMARK_ALIASES.items():
            for alias in aliases:
                normalized_by_key[alias.lower()] = canonical_key

        extracted: Dict[str, Tuple[bool, Vec3]] = {}
        notes: List[str] = []

        for idx, item in enumerate(landmarks):
            if not isinstance(item, Mapping):
                raise MorphometryValidationError(f"landmarks[{idx}] must be a mapping.")
            raw_name = str(item.get("name") or "").strip().lower()
            canonical = normalized_by_key.get(raw_name)
            if canonical is None:
                continue

            status = str(item.get("verificationStatus") or item.get("status") or "").strip().lower()
            is_unverified_status = status in {"manual_review_required", "unverified"}
            if is_unverified_status and not allow_unverified_landmarks:
                notes.append(f"Skipped '{item.get('name')}' due to unverified status '{status}'.")
                continue
            is_verified_landmark = not is_unverified_status

            coords = item.get("coordinatesMm")
            if coords is None:
                raise MorphometryValidationError(f"Landmark '{item.get('name')}' is missing coordinatesMm.")

            item_coord_sys = item.get("coordinateSystem")
            if item_coord_sys is None:
                if require_explicit_unit_metadata:
                    raise MorphometryValidationError(
                        f"Landmark '{item.get('name')}' is missing explicit coordinateSystem metadata."
                    )
                item_coord_sys = default_coordinate_system
                notes.append(
                    f"Landmark '{item.get('name')}' lacked coordinateSystem metadata; assumed {item_coord_sys}."
                )
            elif not isinstance(item_coord_sys, str) or not item_coord_sys.strip():
                raise MorphometryValidationError(
                    f"Landmark '{item.get('name')}' coordinateSystem must be a non-empty string."
                )

            item_unit = item.get("coordinateUnit")
            item_verified = item.get("unitVerified")
            if item_verified is not None and not isinstance(item_verified, bool):
                raise MorphometryValidationError(
                    f"Landmark '{item.get('name')}' unitVerified must be a boolean (got {item_verified!r})."
                )
            if item_unit is not None and (not isinstance(item_unit, str) or not item_unit.strip()):
                raise MorphometryValidationError(
                    f"Landmark '{item.get('name')}' coordinateUnit must be a non-empty string."
                )

            if item_unit is None or item_verified is None:
                if require_explicit_unit_metadata:
                    raise MorphometryValidationError(
                        f"Landmark '{item.get('name')}' is missing explicit coordinateUnit/unitVerified metadata."
                    )
                item_unit = item_unit or default_coordinate_unit
                item_verified = True if item_verified is None else item_verified
                notes.append(
                    f"Landmark '{item.get('name')}' lacked unit metadata; assumed verified {item_unit}."
                )

            effective_verified = item_verified if require_verified_units else True
            pt_lps = to_canonical_lps_mm(
                coords,
                coordinate_system=item_coord_sys,
                coordinate_unit=item_unit,
                unit_verified=effective_verified,
                name=f"landmarks[{idx}].coordinatesMm",
            )

            if canonical in extracted:
                prev_verified, _ = extracted[canonical]
                if prev_verified and not is_verified_landmark:
                    notes.append(
                        f"Retained verified '{canonical}' over duplicate unverified '{item.get('name')}'."
                    )
                    continue
                if prev_verified and is_verified_landmark:
                    raise MorphometryValidationError(
                        f"Conflicting duplicate verified landmarks supplied for '{canonical}'."
                    )
            extracted[canonical] = (is_verified_landmark, pt_lps)

        coords_only: Dict[str, Vec3] = {k: v[1] for k, v in extracted.items()}
        return cls(
            side=side,  # type: ignore[arg-type]
            glenoid_center_mm=coords_only.get("glenoid_center"),
            glenoid_superior_mm=coords_only.get("glenoid_superior"),
            glenoid_inferior_mm=coords_only.get("glenoid_inferior"),
            glenoid_anterior_mm=coords_only.get("glenoid_anterior"),
            glenoid_posterior_mm=coords_only.get("glenoid_posterior"),
            trigonum_scapulae_mm=coords_only.get("trigonum_scapulae"),
            inferior_angle_mm=coords_only.get("inferior_angle"),
            supraspinatus_fossa_medial_mm=coords_only.get("supraspinatus_fossa_medial"),
            supraspinatus_fossa_lateral_mm=coords_only.get("supraspinatus_fossa_lateral"),
            humeral_head_center_mm=coords_only.get("humeral_head_center"),
            humeral_shaft_axis_point_mm=coords_only.get("humeral_shaft_axis"),
            acromion_mm=coords_only.get("acromion"),
            coracoid_mm=coords_only.get("coracoid"),
            scapular_spine_mm=coords_only.get("scapular_spine"),
            provenance_notes=tuple(notes),
        )


def se3_from_implant_transform_dict(
    transform: Mapping[str, Any],
    *,
    coordinate_system: str = COORDINATE_SYSTEM,
) -> SE3Transform:
    """
    Convert a ShoulderTwin `implantTransform` payload into a verified canonical DICOM_LPS mm SE3Transform.

    Aligns with backend/app/services/transforms.py:
    - eulerOrder must be 'XYZ' (or omitted -> canonical 'XYZ').
    - Applies verified coordinate_unit scaling to translation (fail-closed if unitVerified is False).
    - Converts RAS -> DICOM_LPS via similarity R_lps = C @ R_ras @ C^T, t_lps = C @ t_ras where C = diag(-1, -1, 1).
    """
    if not isinstance(transform, Mapping):
        raise MorphometryValidationError("implant_transform must be a mapping.")

    unit_verified = transform.get("unitVerified")
    if not isinstance(unit_verified, bool) or not unit_verified:
        raise MorphometryValidationError(
            "Implant transform requires unitVerified=True for quantitative morphometry."
        )
    coord_unit = transform.get("coordinateUnit", "")
    if not isinstance(coord_unit, str):
        raise MorphometryValidationError("Implant transform coordinateUnit must be a string.")
    scale = unit_scale_to_mm(coord_unit, unit_verified=True)

    euler_order = transform.get("eulerOrder")
    if euler_order is not None and (not isinstance(euler_order, str) or euler_order != CANONICAL_EULER_ORDER):
        raise MorphometryValidationError(
            f"Unsupported eulerOrder '{euler_order}'; canonical convention is '{CANONICAL_EULER_ORDER}'."
        )

    raw_translation = transform.get("translation", [0.0, 0.0, 0.0])
    try:
        tx, ty, tz = validate_vec3(raw_translation, "implantTransform.translation")
    except SE3ValidationError as exc:
        raise MorphometryValidationError(str(exc)) from exc
    t_scaled = (tx * scale, ty * scale, tz * scale)

    try:
        if transform.get("rotationMatrix") is not None:
            rot = validate_so3(transform["rotationMatrix"], name="implantTransform.rotationMatrix")
        else:
            raw_deg = transform.get("rotationDeg", [0.0, 0.0, 0.0])
            rot = euler_xyz_deg_to_so3(raw_deg)
    except SE3ValidationError as exc:
        raise MorphometryValidationError(str(exc)) from exc

    frame_name = normalize_coordinate_system(coordinate_system)
    if frame_name == CoordinateFrameName.RAS:
        # Conjugate rotation by C = diag(-1, -1, 1): flips signs of (0,2), (1,2), (2,0), (2,1).
        rot = (
            (rot[0][0], rot[0][1], -rot[0][2]),
            (rot[1][0], rot[1][1], -rot[1][2]),
            (-rot[2][0], -rot[2][1], rot[2][2]),
        )
        t_scaled = (-t_scaled[0], -t_scaled[1], t_scaled[2])

    try:
        return SE3Transform(
            rotation=rot,
            translation=t_scaled,
            coordinate_system=COORDINATE_SYSTEM,
            length_unit=LENGTH_UNIT,
            unit_verified=True,
        )
    except SE3ValidationError as exc:
        raise MorphometryValidationError(str(exc)) from exc


def jacobi_symmetric_eigen(
    matrix: Sequence[Sequence[float]],
    dim: int,
    sym_tol: float = 1e-9,
) -> Tuple[Tuple[float, ...], Tuple[Tuple[float, ...], ...]]:
    """
    Deterministic pure-Python Jacobi cyclic diagonalization of a dim x dim symmetric matrix.
    Returns (sorted_eigenvalues_ascending, eigenvectors_as_columns_tuple).
    Right-handed column basis is not guaranteed (caller determines normal orientation explicitly).
    """
    if isinstance(dim, bool) or not isinstance(dim, int) or dim <= 0:
        raise MorphometryValidationError("Matrix dimension must be a positive integer.")
    tol_val = as_positive_float(sym_tol, "sym_tol")
    rows = [list(r) for r in matrix]
    if len(rows) != dim or any(len(r) != dim for r in rows):
        raise MorphometryValidationError(f"Expected {dim}x{dim} matrix.")

    a: List[List[float]] = [
        [as_finite_float(rows[r][c], f"matrix[{r}][{c}]") for c in range(dim)]
        for r in range(dim)
    ]

    for i in range(dim):
        for j in range(i + 1, dim):
            scale = max(1.0, abs(a[i][j]), abs(a[j][i]))
            if abs(a[i][j] - a[j][i]) > tol_val * scale:
                raise MorphometryValidationError(
                    f"Matrix is not symmetric at ({i},{j}): {a[i][j]} vs {a[j][i]}."
                )
            avg = 0.5 * (a[i][j] + a[j][i])
            a[i][j] = avg
            a[j][i] = avg

    v: List[List[float]] = [[1.0 if r == c else 0.0 for c in range(dim)] for r in range(dim)]
    if dim == 1:
        return (a[0][0],), ((1.0,),)

    for _ in range(96):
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


def project_vector_onto_plane(vector: Vec3, plane_unit_normal: Vec3) -> Vec3:
    """Project a 3D vector onto the plane perpendicular to unit vector plane_unit_normal."""
    return vec_sub(vector, vec_scale(plane_unit_normal, vec_dot(vector, plane_unit_normal)))
