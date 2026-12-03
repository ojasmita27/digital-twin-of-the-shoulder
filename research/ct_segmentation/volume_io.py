"""
Safe, memory-conscious CT volume I/O and DICOM_LPS coordinate management for
ShoulderTwin P2 CT segmentation research.

Design guarantees:
- Preserves DICOM patient LPS (+X Left, +Y Posterior, +Z Superior) and physical mm units.
- Reuses `backend.app.services.dicom_service` series & metadata validators without duplicating logic.
- Stores Hounsfield Units in compact `int16` (`array('h')`) to keep memory footprint minimal on 6 GB RAM.
- Optional `pydicom`, `numpy`, and `nibabel` dependencies fail closed with clear install errors.
- Never silently reinterprets image axes or strips unit verification checks.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass
import math
import os
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from backend.app.services.dicom_service import DicomValidationError, analyze_dicom_series
from research.round9_ate_ablation.se3 import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    vec_cross,
    vec_dot,
    vec_norm,
    vec_sub,
)

Vec3 = Tuple[float, float, float]
VOLUME_AXIS_ORDER: Tuple[str, str, str] = ("slice_z", "row_y", "column_x")

_DISALLOWED_PHI_KEYS = frozenset(
    {
        "patient_name",
        "patientname",
        "patient_id",
        "patientid",
        "dob",
        "date_of_birth",
        "patient_birth_date",
        "patientbirthdate",
        "mrn",
        "ssn",
    }
)


class CTSegmentationError(ValueError):
    """Raised when CT volume geometry, HU scaling, labels, masks, or meshes are invalid."""


class OptionalDependencyError(ImportError):
    """Raised cleanly when an optional imaging or AI package is not installed."""


def _as_finite_float(val: Any, name: str) -> float:
    if isinstance(val, bool):
        raise CTSegmentationError(f"{name} must be a real number, not bool.")
    try:
        num = float(val)
    except (TypeError, ValueError) as exc:
        raise CTSegmentationError(f"{name} must be a real number.") from exc
    if not math.isfinite(num):
        raise CTSegmentationError(f"{name} must be finite (got {val!r}).")
    return num


def _as_positive_float(val: Any, name: str) -> float:
    num = _as_finite_float(val, name)
    if num <= 0.0:
        raise CTSegmentationError(f"{name} must be strictly positive (got {num}).")
    return num


def _clamp_int16(val: float) -> int:
    ival = int(round(val))
    if ival < -32768:
        return -32768
    if ival > 32767:
        return 32767
    return ival


class CompactInt16Volume:
    """
    Low-memory row-major 3D signed 16-bit Hounsfield Unit buffer (axis order: [z, y, x]).
    Uses 2 bytes/voxel via stdlib `array('h')` to avoid full float64 volume allocations.
    """

    __slots__ = ("shape", "_data", "_nz", "_ny", "_nx", "_stride_z")

    def __init__(self, shape: Tuple[int, int, int], initial_data: Optional[array] = None) -> None:
        if len(shape) != 3 or any(isinstance(d, bool) or not isinstance(d, int) or d <= 0 for d in shape):
            raise CTSegmentationError(f"Volume shape must be 3 strictly positive integers (got {shape!r}).")
        nz, ny, nx = shape
        total = nz * ny * nx
        if initial_data is not None:
            if not isinstance(initial_data, array) or initial_data.typecode != "h":
                raise CTSegmentationError("initial_data must be an array('h').")
            if len(initial_data) != total:
                raise CTSegmentationError(
                    f"initial_data length {len(initial_data)} does not match shape {shape} ({total})."
                )
            buf = initial_data
        else:
            buf = array("h", [0]) * total
        self.shape: Tuple[int, int, int] = (nz, ny, nx)
        self._nz = nz
        self._ny = ny
        self._nx = nx
        self._stride_z = ny * nx
        self._data: array = buf

    @classmethod
    def from_nested(cls, slices_zyx: Sequence[Sequence[Sequence[Any]]]) -> "CompactInt16Volume":
        nz = len(slices_zyx)
        if nz == 0:
            raise CTSegmentationError("Volume must have at least 1 slice.")
        ny = len(slices_zyx[0])
        if ny == 0:
            raise CTSegmentationError("Volume slices must have at least 1 row.")
        nx = len(slices_zyx[0][0])
        if nx == 0:
            raise CTSegmentationError("Volume rows must have at least 1 column.")
        flat = array("h")
        for z_idx, sl in enumerate(slices_zyx):
            if len(sl) != ny:
                raise CTSegmentationError(f"Inconsistent row count at slice {z_idx}.")
            for y_idx, row in enumerate(sl):
                if len(row) != nx:
                    raise CTSegmentationError(f"Inconsistent column count at ({z_idx}, {y_idx}).")
                flat.extend(_clamp_int16(_as_finite_float(v, f"voxel[{z_idx},{y_idx}]")) for v in row)
        return cls((nz, ny, nx), flat)

    @property
    def dtype_name(self) -> str:
        return "int16"

    @property
    def size(self) -> int:
        return len(self._data)

    @property
    def nbytes(self) -> int:
        return len(self._data) * self._data.itemsize

    @property
    def raw_array(self) -> array:
        return self._data

    def index(self, z: int, y: int, x: int) -> int:
        return z * self._stride_z + y * self._nx + x

    def get(self, z: int, y: int, x: int) -> int:
        return self._data[z * self._stride_z + y * self._nx + x]

    def set(self, z: int, y: int, x: int, value: int) -> None:
        self._data[z * self._stride_z + y * self._nx + x] = _clamp_int16(value)

    def copy(self) -> "CompactInt16Volume":
        return CompactInt16Volume(self.shape, array("h", self._data))

    def to_numpy(self) -> Any:
        try:
            import numpy as np
        except ImportError as exc:
            raise OptionalDependencyError("numpy is required to convert CompactInt16Volume to ndarray.") from exc
        return np.frombuffer(self._data, dtype=np.int16).reshape(self.shape).copy()


class CompactMask3D:
    """
    Low-memory 3D binary segmentation mask buffer (1 byte/voxel via `bytearray`, axis order [z, y, x]).
    """

    __slots__ = ("shape", "_data", "_nz", "_ny", "_nx", "_stride_z")

    def __init__(self, shape: Tuple[int, int, int], initial_data: Optional[bytearray] = None) -> None:
        if len(shape) != 3 or any(isinstance(d, bool) or not isinstance(d, int) or d <= 0 for d in shape):
            raise CTSegmentationError(f"Mask shape must be 3 strictly positive integers (got {shape!r}).")
        nz, ny, nx = shape
        total = nz * ny * nx
        if initial_data is not None:
            if not isinstance(initial_data, (bytearray, bytes)):
                raise CTSegmentationError("initial_data must be bytearray or bytes.")
            if len(initial_data) != total:
                raise CTSegmentationError(
                    f"Mask buffer length {len(initial_data)} does not match shape {shape} ({total})."
                )
            buf = bytearray(initial_data)
        else:
            buf = bytearray(total)
        self.shape: Tuple[int, int, int] = (nz, ny, nx)
        self._nz = nz
        self._ny = ny
        self._nx = nx
        self._stride_z = ny * nx
        self._data: bytearray = buf

    @property
    def size(self) -> int:
        return len(self._data)

    @property
    def nbytes(self) -> int:
        return len(self._data)

    @property
    def raw_bytes(self) -> bytearray:
        return self._data

    def index(self, z: int, y: int, x: int) -> int:
        return z * self._stride_z + y * self._nx + x

    def get(self, z: int, y: int, x: int) -> int:
        return self._data[z * self._stride_z + y * self._nx + x]

    def set(self, z: int, y: int, x: int, value: int) -> None:
        self._data[z * self._stride_z + y * self._nx + x] = 1 if value else 0

    def count_foreground(self) -> int:
        # bytes.count(1) runs at C speed in Python stdlib
        return self._data.count(1)

    def copy(self) -> "CompactMask3D":
        return CompactMask3D(self.shape, bytearray(self._data))

    def to_numpy(self) -> Any:
        try:
            import numpy as np
        except ImportError as exc:
            raise OptionalDependencyError("numpy is required to convert CompactMask3D to ndarray.") from exc
        return np.frombuffer(self._data, dtype=np.uint8).reshape(self.shape).astype(bool)


@dataclass(frozen=True)
class VolumeProvenance:
    """De-identified acquisition and geometry validation metadata for a CT volume."""

    research_case_id: str
    source_format: str
    series_uid: Optional[str] = None
    study_uid: Optional[str] = None
    relative_source_ref: Optional[str] = None
    slice_count: int = 0
    slice_thickness_mm: Optional[float] = None
    has_gaps: bool = False
    gap_warnings: Tuple[str, ...] = ()
    orientation_valid: bool = True
    spacing_valid: bool = True
    readiness_status: str = "unknown"


@dataclass(frozen=True)
class CTVolume:
    """
    Canonical ShoulderTwin CT volume in verified DICOM patient LPS millimetres.

    Voxel axis order: (slice_z, row_y, column_x).
    Voxel-to-LPS mapping:
      p_lps(z, y, x) = origin_lps_mm
                     + normal_direction_lps * (z * spacing_mm[0])
                     + row_direction_lps * (y * spacing_mm[1])
                     + col_direction_lps * (x * spacing_mm[2])
    """

    data: CompactInt16Volume
    spacing_mm: Tuple[float, float, float]
    origin_lps_mm: Vec3
    row_direction_lps: Vec3
    col_direction_lps: Vec3
    normal_direction_lps: Vec3
    coordinate_system: str = COORDINATE_SYSTEM
    length_unit: str = LENGTH_UNIT
    unit_verified: bool = True
    hu_calibrated: bool = True
    rescale_slope: float = 1.0
    rescale_intercept: float = 0.0
    provenance: Optional[VolumeProvenance] = None

    def __post_init__(self) -> None:
        if not isinstance(self.data, CompactInt16Volume):
            raise CTSegmentationError("data must be a CompactInt16Volume instance.")
        if self.coordinate_system != COORDINATE_SYSTEM:
            raise CTSegmentationError(
                f"CTVolume coordinate_system must be '{COORDINATE_SYSTEM}', got '{self.coordinate_system}'."
            )
        if self.length_unit != LENGTH_UNIT:
            raise CTSegmentationError(
                f"CTVolume length_unit must be '{LENGTH_UNIT}', got '{self.length_unit}'."
            )
        if not isinstance(self.unit_verified, bool) or not self.unit_verified:
            raise CTSegmentationError("Fail-closed policy: CTVolume requires unit_verified=True.")

        if len(self.spacing_mm) != 3:
            raise CTSegmentationError("spacing_mm must have 3 elements (slice_z, row_y, col_x).")
        sp = tuple(_as_positive_float(v, f"spacing_mm[{i}]") for i, v in enumerate(self.spacing_mm))

        def _check_vec(v: Sequence[Any], name: str) -> Vec3:
            if len(v) != 3:
                raise CTSegmentationError(f"{name} must have 3 elements.")
            return (_as_finite_float(v[0], f"{name}[0]"), _as_finite_float(v[1], f"{name}[1]"), _as_finite_float(v[2], f"{name}[2]"))

        orig = _check_vec(self.origin_lps_mm, "origin_lps_mm")
        rdir = _check_vec(self.row_direction_lps, "row_direction_lps")
        cdir = _check_vec(self.col_direction_lps, "col_direction_lps")
        ndir = _check_vec(self.normal_direction_lps, "normal_direction_lps")

        for name, dvec in (("row_direction_lps", rdir), ("col_direction_lps", cdir), ("normal_direction_lps", ndir)):
            if abs(vec_norm(dvec) - 1.0) > 1e-3:
                raise CTSegmentationError(f"{name} must be a unit vector (norm={vec_norm(dvec):.6f}).")
        if abs(vec_dot(rdir, cdir)) > 1e-3 or abs(vec_dot(rdir, ndir)) > 1e-3 or abs(vec_dot(cdir, ndir)) > 1e-3:
            raise CTSegmentationError("Volume direction vectors (row, col, normal) must be mutually orthogonal.")

        _as_positive_float(self.rescale_slope, "rescale_slope")
        _as_finite_float(self.rescale_intercept, "rescale_intercept")

        object.__setattr__(self, "spacing_mm", sp)
        object.__setattr__(self, "origin_lps_mm", orig)
        object.__setattr__(self, "row_direction_lps", rdir)
        object.__setattr__(self, "col_direction_lps", cdir)
        object.__setattr__(self, "normal_direction_lps", ndir)

    @property
    def shape(self) -> Tuple[int, int, int]:
        return self.data.shape

    @property
    def affine_lps_mm(self) -> Tuple[Tuple[float, float, float, float], ...]:
        """
        4x4 affine matrix mapping [z_slice, y_row, x_col, 1]^T -> [X_lps, Y_lps, Z_lps, 1]^T.
        """
        dz, dy, dx = self.spacing_mm
        nx, ny, nz = self.normal_direction_lps
        rx, ry, rz = self.row_direction_lps
        cx, cy, cz = self.col_direction_lps
        ox, oy, oz = self.origin_lps_mm
        return (
            (nx * dz, rx * dy, cx * dx, ox),
            (ny * dz, ry * dy, cy * dx, oy),
            (nz * dz, rz * dy, cz * dx, oz),
            (0.0, 0.0, 0.0, 1.0),
        )

    def voxel_to_lps_mm(self, voxel_zyx: Tuple[float, float, float]) -> Vec3:
        """Map [slice_z, row_y, column_x] index coordinates to physical DICOM_LPS mm."""
        z_idx, y_idx, x_idx = voxel_zyx
        dz, dy, dx = self.spacing_mm
        ox, oy, oz = self.origin_lps_mm
        nx, ny, nz = self.normal_direction_lps
        rx, ry, rz = self.row_direction_lps
        cx, cy, cz = self.col_direction_lps
        return (
            ox + nx * (z_idx * dz) + rx * (y_idx * dy) + cx * (x_idx * dx),
            oy + ny * (z_idx * dz) + ry * (y_idx * dy) + cy * (x_idx * dx),
            oz + nz * (z_idx * dz) + rz * (y_idx * dy) + cz * (x_idx * dx),
        )

    def lps_mm_to_voxel(self, point_lps_mm: Vec3) -> Tuple[float, float, float]:
        """Map physical DICOM_LPS mm to fractional [slice_z, row_y, column_x] index coordinates."""
        dz, dy, dx = self.spacing_mm
        delta = vec_sub(point_lps_mm, self.origin_lps_mm)
        # Direction vectors form an orthonormal basis -> inverse is transpose!
        z_mm = vec_dot(delta, self.normal_direction_lps)
        y_mm = vec_dot(delta, self.row_direction_lps)
        x_mm = vec_dot(delta, self.col_direction_lps)
        return (z_mm / dz, y_mm / dy, x_mm / dx)

    def dicom_analysis_dict(self) -> Dict[str, Any]:
        """Compatibility metadata dictionary matching `backend.app.services.dicom_service`."""
        return {
            "originMm": list(self.origin_lps_mm),
            "orientation": [*self.row_direction_lps, *self.col_direction_lps],
            "spacingMm": list(self.spacing_mm),
            "volumeDimensionsVoxels": list(self.shape),
            "rescaleSlope": self.rescale_slope,
            "rescaleIntercept": self.rescale_intercept,
            "huCalibrated": self.hu_calibrated,
        }


def _validate_slice_orientation_vectors(iop: Sequence[Any]) -> Tuple[Vec3, Vec3, Vec3]:
    if len(iop) != 6:
        raise CTSegmentationError(f"ImageOrientationPatient must have 6 values (got {len(iop)}).")
    vals = [_as_finite_float(v, f"IOP[{i}]") for i, v in enumerate(iop)]
    rdir: Vec3 = (vals[0], vals[1], vals[2])
    cdir: Vec3 = (vals[3], vals[4], vals[5])
    if abs(vec_norm(rdir) - 1.0) > 1e-3 or abs(vec_norm(cdir) - 1.0) > 1e-3:
        raise CTSegmentationError("ImageOrientationPatient row and column vectors must be unit length.")
    if abs(vec_dot(rdir, cdir)) > 1e-3:
        raise CTSegmentationError("ImageOrientationPatient row and column vectors must be orthogonal.")
    ndir = vec_cross(rdir, cdir)
    n_norm = vec_norm(ndir)
    ndir_unit: Vec3 = (ndir[0] / n_norm, ndir[1] / n_norm, ndir[2] / n_norm)
    return rdir, cdir, ndir_unit


def build_volume_from_dicom_slices(
    slices: Sequence[Tuple[Mapping[str, Any], Sequence[Sequence[Any]]]],
    *,
    research_case_id: str = "UNASSIGNED_CASE",
    reject_on_gaps: bool = True,
    unit_verified: bool = True,
    relative_source_ref: Optional[str] = None,
) -> CTVolume:
    """
    Validate, deduplicate, physically sort, HU-rescale to int16, and assemble a `CTVolume`
    from per-slice metadata dicts + raw 2D pixel grids using `dicom_service.analyze_dicom_series`.
    """
    if not slices:
        raise CTSegmentationError("Cannot build CTVolume from empty slice collection.")
    if not isinstance(unit_verified, bool) or not unit_verified:
        raise CTSegmentationError("Fail-closed policy: build_volume_from_dicom_slices requires unit_verified=True.")

    for idx, (meta, _) in enumerate(slices):
        for k in meta.keys():
            if str(k).strip().lower() in _DISALLOWED_PHI_KEYS:
                raise CTSegmentationError(f"PHI protection: slice[{idx}] metadata contains disallowed key '{k}'.")
        slope = _as_positive_float(meta.get("rescaleSlope", 1.0), f"slice[{idx}].rescaleSlope")
        _as_finite_float(meta.get("rescaleIntercept", 0.0), f"slice[{idx}].rescaleIntercept")
        _ = slope

    # Attach transient pixel payload ref without mutating caller's metadata dicts
    tagged_pairs: List[Tuple[Dict[str, Any], Optional[str]]] = []
    pixels_by_idx: Dict[int, Sequence[Sequence[Any]]] = {}
    for idx, (meta, grid) in enumerate(slices):
        m_copy = dict(meta)
        m_copy.setdefault("hasPixelData", True)
        m_copy["_slice_src_idx"] = idx
        tagged_pairs.append((m_copy, None))
        pixels_by_idx[idx] = grid

    try:
        analysis = analyze_dicom_series(tagged_pairs)
    except DicomValidationError as exc:
        raise CTSegmentationError(str(exc)) from exc

    if reject_on_gaps and analysis.get("hasGaps"):
        raise CTSegmentationError(
            "DICOM series rejected due to spacing gaps: " + "; ".join(analysis.get("gapWarnings", []))
        )

    ordered = analysis["sorted_slices"]
    first_meta = ordered[0][0]
    first_pos = first_meta.get("imagePositionPatient")
    if not first_pos or len(first_pos) != 3:
        raise CTSegmentationError("Sorted first slice is missing 3D ImagePositionPatient in LPS mm.")
    origin: Vec3 = (
        _as_finite_float(first_pos[0], "origin[0]"),
        _as_finite_float(first_pos[1], "origin[1]"),
        _as_finite_float(first_pos[2], "origin[2]"),
    )

    rdir, cdir, ndir = _validate_slice_orientation_vectors(first_meta.get("imageOrientationPatient", []))

    # Enforce consistent spacing sign along ndir if >= 2 slices so affine normal matches slice ordering!
    if len(ordered) >= 2:
        pos0 = ordered[0][0].get("imagePositionPatient")
        pos1 = ordered[1][0].get("imagePositionPatient")
        if not pos0 or not pos1 or len(pos0) != 3 or len(pos1) != 3:
            raise CTSegmentationError("Missing ImagePositionPatient on consecutive slices.")
        step_vec = vec_sub(
            (_as_finite_float(pos1[0], "p1[0]"), _as_finite_float(pos1[1], "p1[1]"), _as_finite_float(pos1[2], "p1[2]")),
            origin,
        )
        proj = vec_dot(step_vec, ndir)
        if abs(proj) <= 1e-6:
            raise CTSegmentationError("Consecutive sorted slices have zero spacing along slice normal.")
        if proj < 0.0:
            # Flip normal sign to align +z index with monotonically increasing slice position vector
            ndir = (-ndir[0], -ndir[1], -ndir[2])

        if reject_on_gaps:
            prev_p = origin
            steps: List[float] = []
            for s_idx in range(1, len(ordered)):
                cur_raw = ordered[s_idx][0].get("imagePositionPatient")
                if not cur_raw or len(cur_raw) != 3:
                    raise CTSegmentationError(f"Missing ImagePositionPatient on slice {s_idx}.")
                cur_p: Vec3 = (
                    _as_finite_float(cur_raw[0], f"p{s_idx}[0]"),
                    _as_finite_float(cur_raw[1], f"p{s_idx}[1]"),
                    _as_finite_float(cur_raw[2], f"p{s_idx}[2]"),
                )
                step_mm = abs(vec_dot(vec_sub(cur_p, prev_p), ndir))
                if step_mm <= 1e-6:
                    raise CTSegmentationError(f"Duplicate/zero-spacing slices at index {s_idx}.")
                steps.append(step_mm)
                prev_p = cur_p
            if len(steps) >= 2:
                sorted_steps = sorted(steps)
                med_step = sorted_steps[len(sorted_steps) // 2]
                for s_idx, st in enumerate(steps):
                    if st > 1.8 * med_step or abs(st - med_step) > max(0.25, 0.25 * med_step):
                        raise CTSegmentationError(
                            f"DICOM series rejected due to inconsistent slice step {st:.3f} mm "
                            f"(median {med_step:.3f} mm) between slice {s_idx} and {s_idx + 1}."
                        )

    dz = _as_positive_float(analysis["sliceSpacingMm"], "sliceSpacingMm")
    dy = _as_positive_float(first_meta["pixelSpacingMm"][0], "rowSpacingMm")
    dx = _as_positive_float(first_meta["pixelSpacingMm"][1], "colSpacingMm")

    nz = len(ordered)
    ny = int(first_meta["rows"])
    nx = int(first_meta["columns"])
    flat = array("h")
    slopes = set()
    intercepts = set()

    for s_idx, (meta, _) in enumerate(ordered):
        src_idx = int(meta["_slice_src_idx"])
        grid = pixels_by_idx[src_idx]
        if len(grid) != ny:
            raise CTSegmentationError(f"Slice {s_idx} row count ({len(grid)}) != declared Rows ({ny}).")
        slope = float(meta.get("rescaleSlope", 1.0))
        intercept = float(meta.get("rescaleIntercept", 0.0))
        slopes.add(slope)
        intercepts.add(intercept)
        for r_idx, row in enumerate(grid):
            if len(row) != nx:
                raise CTSegmentationError(f"Slice {s_idx} row {r_idx} column count ({len(row)}) != Columns ({nx}).")
            for val in row:
                raw_v = _as_finite_float(val, f"pixel[{s_idx},{r_idx}]")
                flat.append(_clamp_int16(raw_v * slope + intercept))

    vol_buf = CompactInt16Volume((nz, ny, nx), flat)
    prov = VolumeProvenance(
        research_case_id=research_case_id,
        source_format="dicom_series",
        series_uid=str(first_meta.get("seriesInstanceUid") or ""),
        study_uid=str(first_meta.get("studyInstanceUid") or ""),
        relative_source_ref=relative_source_ref,
        slice_count=nz,
        slice_thickness_mm=float(first_meta.get("sliceThicknessMm", dz)),
        has_gaps=bool(analysis.get("hasGaps", False)),
        gap_warnings=tuple(analysis.get("gapWarnings", ())),
        orientation_valid=True,
        spacing_valid=True,
        readiness_status=str(analysis.get("reconstructionReadiness", "unknown")),
    )

    return CTVolume(
        data=vol_buf,
        spacing_mm=(dz, dy, dx),
        origin_lps_mm=origin,
        row_direction_lps=rdir,
        col_direction_lps=cdir,
        normal_direction_lps=ndir,
        coordinate_system=COORDINATE_SYSTEM,
        length_unit=LENGTH_UNIT,
        unit_verified=True,
        hu_calibrated=True,
        rescale_slope=next(iter(slopes)) if len(slopes) == 1 else 1.0,
        rescale_intercept=next(iter(intercepts)) if len(intercepts) == 1 else 0.0,
        provenance=prov,
    )


def load_dicom_series_from_files(
    file_paths: Sequence[str],
    *,
    research_case_id: str = "UNASSIGNED_CASE",
    reject_on_gaps: bool = True,
) -> CTVolume:
    """
    Load a CT volume from unchanged local DICOM slice files.
    Requires optional `pydicom` + `numpy`. Never uploads or copies files.
    """
    try:
        import pydicom  # noqa: F401
        import numpy as np  # noqa: F401
    except ImportError as exc:
        raise OptionalDependencyError(
            "Loading raw .dcm files requires optional dependencies 'pydicom' and 'numpy'."
        ) from exc

    from backend.app.services.dicom_service import extract_safe_metadata, parse_dicom_dataset

    if not file_paths:
        raise CTSegmentationError("file_paths must be non-empty.")

    parsed_slices: List[Tuple[Mapping[str, Any], Sequence[Sequence[Any]]]] = []
    for path in file_paths:
        with open(path, "rb") as f:
            raw = f.read()
        ds = parse_dicom_dataset(raw, filename=os.path.basename(path))
        meta = extract_safe_metadata(ds, os.path.basename(path), os.path.getsize(path))
        arr = ds.pixel_array
        parsed_slices.append((meta, arr))

    return build_volume_from_dicom_slices(
        parsed_slices,
        research_case_id=research_case_id,
        reject_on_gaps=reject_on_gaps,
        unit_verified=True,
    )


def load_nifti_volume(
    nifti_path: str,
    *,
    research_case_id: str = "UNASSIGNED_CASE",
    source_coordinate_system: str = "RAS",
    unit_verified: bool = False,
) -> CTVolume:
    """
    Load a CT volume from a NIfTI (.nii / .nii.gz) file via optional `nibabel` + `numpy`.

    Explicitly enforces:
    - `unit_verified=True` (fail-closed if caller cannot attest millimetre calibration).
    - Explicit coordinate frame handling: standard NIfTI affines map to RAS (+X R, +Y A, +Z S),
      which is transformed via diag(-1, -1, 1) to DICOM_LPS without silently relabeling axes.
    """
    if not isinstance(unit_verified, bool) or not unit_verified:
        raise CTSegmentationError("Fail-closed policy: load_nifti_volume requires explicit unit_verified=True.")
    if source_coordinate_system not in {"RAS", "DICOM_LPS"}:
        raise CTSegmentationError(
            f"Unsupported NIfTI source_coordinate_system '{source_coordinate_system}'. Use 'RAS' or 'DICOM_LPS'."
        )
    try:
        import nibabel as nib
        import numpy as np
    except ImportError as exc:
        raise OptionalDependencyError(
            "Loading NIfTI volumes requires optional dependencies 'nibabel' and 'numpy'."
        ) from exc

    img = nib.load(nifti_path)
    affine = np.asarray(img.affine, dtype=np.float64)
    if affine.shape != (4, 4):
        raise CTSegmentationError(f"Expected 4x4 NIfTI affine, got {affine.shape}.")

    # NIfTI array axes are [x_i, y_j, z_k]; transpose to ShoulderTwin [z_k, y_j, x_i]
    raw_xyz = np.asarray(img.dataobj)
    if raw_xyz.ndim != 3:
        raise CTSegmentationError(f"Expected 3D CT NIfTI volume, got shape {raw_xyz.shape}.")

    lps_sign = np.diag([-1.0, -1.0, 1.0, 1.0]) if source_coordinate_system == "RAS" else np.eye(4)
    affine_lps = lps_sign @ affine

    col_vec = affine_lps[:3, 0]
    row_vec = affine_lps[:3, 1]
    norm_vec = affine_lps[:3, 2]
    dx = float(np.linalg.norm(col_vec))
    dy = float(np.linalg.norm(row_vec))
    dz = float(np.linalg.norm(norm_vec))
    if dx <= 0.0 or dy <= 0.0 or dz <= 0.0:
        raise CTSegmentationError("NIfTI affine has zero voxel spacing.")

    cdir = tuple(float(v) for v in (col_vec / dx))
    rdir = tuple(float(v) for v in (row_vec / dy))
    ndir = tuple(float(v) for v in (norm_vec / dz))
    origin = tuple(float(v) for v in affine_lps[:3, 3])

    nx, ny, nz = raw_xyz.shape
    flat = array("h")
    for k in range(nz):
        slice_yx = np.rint(np.clip(raw_xyz[:, :, k].T, -32768, 32767)).astype(np.int16)
        flat.frombytes(slice_yx.tobytes())

    buf = CompactInt16Volume((nz, ny, nx), flat)
    prov = VolumeProvenance(
        research_case_id=research_case_id,
        source_format="nifti",
        slice_count=nz,
        orientation_valid=True,
        spacing_valid=True,
        readiness_status="nifti_loaded",
    )
    return CTVolume(
        data=buf,
        spacing_mm=(dz, dy, dx),
        origin_lps_mm=origin,  # type: ignore[arg-type]
        row_direction_lps=rdir,  # type: ignore[arg-type]
        col_direction_lps=cdir,  # type: ignore[arg-type]
        normal_direction_lps=ndir,  # type: ignore[arg-type]
        coordinate_system=COORDINATE_SYSTEM,
        length_unit=LENGTH_UNIT,
        unit_verified=True,
        hu_calibrated=True,
        provenance=prov,
    )
