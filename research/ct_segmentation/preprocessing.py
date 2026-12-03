"""
Memory-efficient CT preprocessing and ROI extraction preserving DICOM_LPS geometry.

Supports chunked int16 HU clipping, voxel- or physical-LPS-bounded ROI cropping with
exact origin updates, and bounded-memory chunk iterators suitable for 6 GB RAM laptops.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass
from enum import Enum
import math
from typing import Iterator, Optional, Tuple

from .volume_io import CTSegmentationError, CTVolume, CompactInt16Volume

Vec3 = Tuple[float, float, float]


class ExecutionProfile(str, Enum):
    LOCAL = "local"
    GPU_RESEARCH = "gpu_research"


@dataclass(frozen=True)
class ROIBoundsVoxel:
    """Half-open voxel ROI bounds [start, stop) along (slice_z, row_y, col_x)."""

    z_start: int
    z_stop: int
    y_start: int
    y_stop: int
    x_start: int
    x_stop: int

    def __post_init__(self) -> None:
        for name in ("z_start", "z_stop", "y_start", "y_stop", "x_start", "x_stop"):
            val = getattr(self, name)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise CTSegmentationError(f"{name} must be a non-negative integer.")
        if self.z_start >= self.z_stop or self.y_start >= self.y_stop or self.x_start >= self.x_stop:
            raise CTSegmentationError("ROIBoundsVoxel stop index must be strictly greater than start index.")


@dataclass(frozen=True)
class PreprocessConfig:
    """Reproducible configuration for CT volume preprocessing."""

    clip_hu_min: int = -1024
    clip_hu_max: int = 3071
    roi_bounds_voxel: Optional[ROIBoundsVoxel] = None
    roi_bounds_lps_mm: Optional[Tuple[Vec3, Vec3]] = None
    chunk_size_z: int = 32
    execution_profile: ExecutionProfile = ExecutionProfile.LOCAL

    def __post_init__(self) -> None:
        if isinstance(self.clip_hu_min, bool) or isinstance(self.clip_hu_max, bool):
            raise CTSegmentationError("HU bounds must be integers, not bool.")
        if self.clip_hu_min >= self.clip_hu_max:
            raise CTSegmentationError("clip_hu_min must be < clip_hu_max.")
        if self.clip_hu_min < -32768 or self.clip_hu_max > 32767:
            raise CTSegmentationError("HU bounds must fit within int16 [-32768, 32767].")
        if isinstance(self.chunk_size_z, bool) or not isinstance(self.chunk_size_z, int) or self.chunk_size_z <= 0:
            raise CTSegmentationError("chunk_size_z must be a positive integer.")
        if self.roi_bounds_voxel is not None and self.roi_bounds_lps_mm is not None:
            raise CTSegmentationError("Specify at most one of roi_bounds_voxel or roi_bounds_lps_mm.")
        if not isinstance(self.execution_profile, ExecutionProfile):
            object.__setattr__(self, "execution_profile", ExecutionProfile(self.execution_profile))


@dataclass(frozen=True)
class PreprocessedCTVolume:
    """Preprocessed `CTVolume` paired with exact ROI crop provenance and config."""

    volume: CTVolume
    source_shape: Tuple[int, int, int]
    roi_bounds_applied: ROIBoundsVoxel
    config: PreprocessConfig
    was_clipped_count: int
    nbytes: int


def _resolve_lps_roi_bounds(volume: CTVolume, lps_box: Tuple[Vec3, Vec3]) -> ROIBoundsVoxel:
    """
    Convert an axis-aligned physical LPS bounding box (min_lps, max_lps) into clamped
    voxel ROI bounds by transforming all 8 box corners through `volume.lps_mm_to_voxel`.
    """
    p_min, p_max = lps_box
    xs = (p_min[0], p_max[0])
    ys = (p_min[1], p_max[1])
    zs = (p_min[2], p_max[2])
    if xs[0] > xs[1] or ys[0] > ys[1] or zs[0] > zs[1]:
        raise CTSegmentationError("roi_bounds_lps_mm must have min <= max along each LPS axis.")

    nz, ny, nx = volume.shape
    voxels = [volume.lps_mm_to_voxel((x, y, z)) for x in xs for y in ys for z in zs]
    eps = 1e-6
    z0 = max(0, int(math.floor(min(v[0] for v in voxels) + eps)))
    z1 = min(nz, int(math.ceil(max(v[0] for v in voxels) - eps)) + 1)
    y0 = max(0, int(math.floor(min(v[1] for v in voxels) + eps)))
    y1 = min(ny, int(math.ceil(max(v[1] for v in voxels) - eps)) + 1)
    x0 = max(0, int(math.floor(min(v[2] for v in voxels) + eps)))
    x1 = min(nx, int(math.ceil(max(v[2] for v in voxels) - eps)) + 1)
    if z0 >= z1 or y0 >= y1 or x0 >= x1:
        raise CTSegmentationError("roi_bounds_lps_mm does not intersect CT volume extent.")
    return ROIBoundsVoxel(z0, z1, y0, y1, x0, x1)


def preprocess_ct_volume(
    volume: CTVolume,
    config: Optional[PreprocessConfig] = None,
) -> PreprocessedCTVolume:
    """
    Validate geometry, extract optional ROI preserving exact LPS origin/affine,
    and clamp HU values into `int16` in memory-bounded z-chunks.
    """
    if not isinstance(volume, CTVolume):
        raise CTSegmentationError("volume must be a CTVolume instance.")
    cfg = config if config is not None else PreprocessConfig()
    nz, ny, nx = volume.shape

    if cfg.roi_bounds_voxel is not None:
        rb = cfg.roi_bounds_voxel
        if rb.z_stop > nz or rb.y_stop > ny or rb.x_stop > nx:
            raise CTSegmentationError(
                f"roi_bounds_voxel ({rb}) exceeds volume shape {volume.shape}."
            )
    elif cfg.roi_bounds_lps_mm is not None:
        rb = _resolve_lps_roi_bounds(volume, cfg.roi_bounds_lps_mm)
    else:
        rb = ROIBoundsVoxel(0, nz, 0, ny, 0, nx)

    out_nz = rb.z_stop - rb.z_start
    out_ny = rb.y_stop - rb.y_start
    out_nx = rb.x_stop - rb.x_start
    out_arr = array("h")
    lo_hu = cfg.clip_hu_min
    hi_hu = cfg.clip_hu_max
    clipped_cnt = 0
    src_data = volume.data.raw_array
    src_stride_z = ny * nx

    for z_chunk_start in range(rb.z_start, rb.z_stop, cfg.chunk_size_z):
        z_chunk_stop = min(rb.z_stop, z_chunk_start + cfg.chunk_size_z)
        for z in range(z_chunk_start, z_chunk_stop):
            z_base = z * src_stride_z
            for y in range(rb.y_start, rb.y_stop):
                row_start = z_base + y * nx + rb.x_start
                row_stop = z_base + y * nx + rb.x_stop
                row_slice = src_data[row_start:row_stop]
                for val in row_slice:
                    if val < lo_hu:
                        out_arr.append(lo_hu)
                        clipped_cnt += 1
                    elif val > hi_hu:
                        out_arr.append(hi_hu)
                        clipped_cnt += 1
                    else:
                        out_arr.append(val)

    new_origin = volume.voxel_to_lps_mm((float(rb.z_start), float(rb.y_start), float(rb.x_start)))
    out_buf = CompactInt16Volume((out_nz, out_ny, out_nx), out_arr)
    out_vol = CTVolume(
        data=out_buf,
        spacing_mm=volume.spacing_mm,
        origin_lps_mm=new_origin,
        row_direction_lps=volume.row_direction_lps,
        col_direction_lps=volume.col_direction_lps,
        normal_direction_lps=volume.normal_direction_lps,
        coordinate_system=volume.coordinate_system,
        length_unit=volume.length_unit,
        unit_verified=True,
        hu_calibrated=volume.hu_calibrated,
        rescale_slope=volume.rescale_slope,
        rescale_intercept=volume.rescale_intercept,
        provenance=volume.provenance,
    )
    return PreprocessedCTVolume(
        volume=out_vol,
        source_shape=volume.shape,
        roi_bounds_applied=rb,
        config=cfg,
        was_clipped_count=clipped_cnt,
        nbytes=out_buf.nbytes,
    )


def iter_windowed_float32_chunks(
    volume: CTVolume,
    *,
    window_center: float = 450.0,
    window_width: float = 1500.0,
    chunk_size_z: int = 16,
) -> Iterator[Tuple[int, int, array]]:
    """
    Yield bounded-memory normalized `[0.0, 1.0]` `float32` (`array('f')`) slice chunks along Z
    without ever allocating a full float32/float64 3D copy of the entire CT volume.
    """
    if window_width <= 0.0:
        raise CTSegmentationError("window_width must be > 0.")
    if chunk_size_z <= 0:
        raise CTSegmentationError("chunk_size_z must be > 0.")
    nz, ny, nx = volume.shape
    lo = window_center - 0.5 * window_width
    inv_w = 1.0 / window_width
    raw = volume.data.raw_array
    stride_z = ny * nx

    for z0 in range(0, nz, chunk_size_z):
        z1 = min(nz, z0 + chunk_size_z)
        chunk = array("f")
        for idx in range(z0 * stride_z, z1 * stride_z):
            norm = (raw[idx] - lo) * inv_w
            if norm < 0.0:
                norm = 0.0
            elif norm > 1.0:
                norm = 1.0
            chunk.append(norm)
        yield (z0, z1, chunk)
