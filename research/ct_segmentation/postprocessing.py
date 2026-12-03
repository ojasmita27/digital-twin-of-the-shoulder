"""
Pure Python 3.11 stdlib 3D mask postprocessing for ShoulderTwin CT segmentation:
- Iterative 3D connected-component labeling & small-component filtering
- Exact 3D exterior-reachability hole filling
- Disjoint Scapula vs. Humerus separation in DICOM_LPS coordinates (connected components
  with pure-Python discrete distance-transform watershed fallback for touching joints)
- Geometric glenoid-region and humeral-head subregion extraction (clearly separated from bone masks)
"""

from __future__ import annotations

from array import array
from collections import deque
from dataclasses import dataclass
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .model_interface import (
    AnatomicalStructure,
    RepresentationKind,
    SegmentationPrediction,
    StructureMaskRecord,
    StructureStatus,
)
from .volume_io import CTSegmentationError, CTVolume, CompactMask3D

Vec3 = Tuple[float, float, float]


@dataclass(frozen=True)
class ComponentSummary:
    """Summary metrics for a 3D 6-connected foreground component."""

    label_id: int
    voxel_count: int
    volume_mm3: float
    centroid_voxel: Vec3
    centroid_lps_mm: Optional[Vec3]
    bbox_voxel: Tuple[int, int, int, int, int, int]  # (zmin, zmax, ymin, ymax, xmin, xmax)


@dataclass(frozen=True)
class PostprocessConfig:
    """Configurable post-processing assumptions for bone masks."""

    min_component_voxels: int = 20
    fill_interior_holes: bool = True
    enforce_disjoint_bones: bool = True
    keep_largest_component_for_primary_bones: bool = True
    min_ap_separation_mm: float = 5.0


def connected_components_3d(
    mask: CompactMask3D,
    *,
    volume_for_lps: Optional[CTVolume] = None,
    spacing_mm: Optional[Tuple[float, float, float]] = None,
    min_voxels: int = 1,
) -> Tuple[array, Tuple[ComponentSummary, ...]]:
    """
    Deterministic 6-connected 3D component labeling using flat-index BFS (`array('i')`).
    Component IDs in returned label array are remapped descending by voxel_count (1 = largest).
    """
    if not isinstance(mask, CompactMask3D):
        raise CTSegmentationError("mask must be a CompactMask3D instance.")
    if isinstance(min_voxels, bool) or not isinstance(min_voxels, int) or min_voxels < 1:
        raise CTSegmentationError("min_voxels must be an integer >= 1.")

    nz, ny, nx = mask.shape
    stride_z = ny * nx
    total = nz * stride_z
    raw = mask.raw_bytes
    sp = volume_for_lps.spacing_mm if volume_for_lps is not None else (spacing_mm or (1.0, 1.0, 1.0))
    voxel_vol = sp[0] * sp[1] * sp[2]

    temp_labels = array("i", [0]) * total
    raw_comps: List[Tuple[int, List[int], Vec3, Tuple[int, int, int, int, int, int]]] = []
    next_id = 1
    q: deque[int] = deque()

    for idx in range(total):
        if raw[idx] == 0 or temp_labels[idx] != 0:
            continue
        comp_indices: List[int] = []
        temp_labels[idx] = next_id
        q.append(idx)

        sum_z = sum_y = sum_x = 0
        zmin, zmax = nz, -1
        ymin, ymax = ny, -1
        xmin, xmax = nx, -1

        while q:
            cur = q.popleft()
            comp_indices.append(cur)
            z = cur // stride_z
            rem = cur - z * stride_z
            y = rem // nx
            x = rem - y * nx

            sum_z += z
            sum_y += y
            sum_x += x
            if z < zmin:
                zmin = z
            if z > zmax:
                zmax = z
            if y < ymin:
                ymin = y
            if y > ymax:
                ymax = y
            if x < xmin:
                xmin = x
            if x > xmax:
                xmax = x

            if x + 1 < nx:
                nb = cur + 1
                if raw[nb] and temp_labels[nb] == 0:
                    temp_labels[nb] = next_id
                    q.append(nb)
            if x > 0:
                nb = cur - 1
                if raw[nb] and temp_labels[nb] == 0:
                    temp_labels[nb] = next_id
                    q.append(nb)
            if y + 1 < ny:
                nb = cur + nx
                if raw[nb] and temp_labels[nb] == 0:
                    temp_labels[nb] = next_id
                    q.append(nb)
            if y > 0:
                nb = cur - nx
                if raw[nb] and temp_labels[nb] == 0:
                    temp_labels[nb] = next_id
                    q.append(nb)
            if z + 1 < nz:
                nb = cur + stride_z
                if raw[nb] and temp_labels[nb] == 0:
                    temp_labels[nb] = next_id
                    q.append(nb)
            if z > 0:
                nb = cur - stride_z
                if raw[nb] and temp_labels[nb] == 0:
                    temp_labels[nb] = next_id
                    q.append(nb)

        cnt = len(comp_indices)
        if cnt >= min_voxels:
            c_vox = (sum_z / cnt, sum_y / cnt, sum_x / cnt)
            raw_comps.append((next_id, comp_indices, c_vox, (zmin, zmax, ymin, ymax, xmin, xmax)))
        next_id += 1

    raw_comps.sort(key=lambda item: (-len(item[1]), item[2]))
    final_labels = array("i", [0]) * total
    summaries: List[ComponentSummary] = []

    for final_id, (_, indices, c_vox, bbox) in enumerate(raw_comps, start=1):
        for p_idx in indices:
            final_labels[p_idx] = final_id
        c_lps = volume_for_lps.voxel_to_lps_mm(c_vox) if volume_for_lps is not None else None
        cnt = len(indices)
        summaries.append(
            ComponentSummary(
                label_id=final_id,
                voxel_count=cnt,
                volume_mm3=cnt * voxel_vol,
                centroid_voxel=c_vox,
                centroid_lps_mm=c_lps,
                bbox_voxel=bbox,
            )
        )

    return final_labels, tuple(summaries)


def filter_small_components(
    mask: CompactMask3D,
    *,
    min_voxels: int = 20,
    keep_largest_k: Optional[int] = None,
) -> Tuple[CompactMask3D, int]:
    """Keep only connected components with `voxel_count >= min_voxels` (and optionally top-K)."""
    labels, comps = connected_components_3d(mask, min_voxels=min_voxels)
    allowed = set(c.label_id for c in (comps[:keep_largest_k] if keep_largest_k is not None else comps))
    out_bytes = bytearray(len(labels))
    removed_fg = 0
    raw = mask.raw_bytes
    for i, lbl in enumerate(labels):
        if lbl in allowed:
            out_bytes[i] = 1
        elif raw[i]:
            removed_fg += 1
    return CompactMask3D(mask.shape, out_bytes), removed_fg


def fill_interior_holes_3d(mask: CompactMask3D) -> Tuple[CompactMask3D, int]:
    """
    Fill enclosed 3D background cavities inside foreground structures by BFS flood-filling
    from the volume's outer 6-face border. Border-connected background remains 0.
    """
    if not isinstance(mask, CompactMask3D):
        raise CTSegmentationError("mask must be a CompactMask3D instance.")
    nz, ny, nx = mask.shape
    stride_z = ny * nx
    total = nz * stride_z
    raw = mask.raw_bytes

    exterior = bytearray(total)
    q: deque[int] = deque()

    # Seed all background voxels on the 6 outer faces of the volume box
    for z in range(nz):
        z_base = z * stride_z
        for y in range(ny):
            y_base = z_base + y * nx
            on_zy_face = (z == 0 or z == nz - 1 or y == 0 or y == ny - 1)
            if on_zy_face:
                for x in range(nx):
                    idx = y_base + x
                    if raw[idx] == 0 and exterior[idx] == 0:
                        exterior[idx] = 1
                        q.append(idx)
            else:
                for x in (0, nx - 1):
                    idx = y_base + x
                    if raw[idx] == 0 and exterior[idx] == 0:
                        exterior[idx] = 1
                        q.append(idx)

    while q:
        cur = q.popleft()
        z = cur // stride_z
        rem = cur - z * stride_z
        y = rem // nx
        x = rem - y * nx

        if x + 1 < nx:
            nb = cur + 1
            if raw[nb] == 0 and exterior[nb] == 0:
                exterior[nb] = 1
                q.append(nb)
        if x > 0:
            nb = cur - 1
            if raw[nb] == 0 and exterior[nb] == 0:
                exterior[nb] = 1
                q.append(nb)
        if y + 1 < ny:
            nb = cur + nx
            if raw[nb] == 0 and exterior[nb] == 0:
                exterior[nb] = 1
                q.append(nb)
        if y > 0:
            nb = cur - nx
            if raw[nb] == 0 and exterior[nb] == 0:
                exterior[nb] = 1
                q.append(nb)
        if z + 1 < nz:
            nb = cur + stride_z
            if raw[nb] == 0 and exterior[nb] == 0:
                exterior[nb] = 1
                q.append(nb)
        if z > 0:
            nb = cur - stride_z
            if raw[nb] == 0 and exterior[nb] == 0:
                exterior[nb] = 1
                q.append(nb)

    out = bytearray(total)
    filled_count = 0
    for i in range(total):
        if raw[i]:
            out[i] = 1
        elif exterior[i] == 0:
            out[i] = 1
            filled_count += 1
    return CompactMask3D(mask.shape, out), filled_count


def _chamfer_distance_layers(mask: CompactMask3D) -> array:
    """
    Pure-Python BFS distance layer map inside `mask`: distance 1 on outer foreground shell,
    increasing strictly inward toward bone core centers.
    """
    nz, ny, nx = mask.shape
    stride_z = ny * nx
    total = nz * stride_z
    raw = mask.raw_bytes
    dist = array("H", [0]) * total
    q: deque[int] = deque()

    for idx in range(total):
        if raw[idx] == 0:
            continue
        z = idx // stride_z
        rem = idx - z * stride_z
        y = rem // nx
        x = rem - y * nx
        is_border = (
            x == 0
            or x == nx - 1
            or y == 0
            or y == ny - 1
            or z == 0
            or z == nz - 1
            or raw[idx - 1] == 0
            or raw[idx + 1] == 0
            or raw[idx - nx] == 0
            or raw[idx + nx] == 0
            or raw[idx - stride_z] == 0
            or raw[idx + stride_z] == 0
        )
        if is_border:
            dist[idx] = 1
            q.append(idx)

    while q:
        cur = q.popleft()
        nd = dist[cur] + 1
        z = cur // stride_z
        rem = cur - z * stride_z
        y = rem // nx
        x = rem - y * nx
        if x + 1 < nx and raw[cur + 1] and dist[cur + 1] == 0:
            dist[cur + 1] = nd
            q.append(cur + 1)
        if x > 0 and raw[cur - 1] and dist[cur - 1] == 0:
            dist[cur - 1] = nd
            q.append(cur - 1)
        if y + 1 < ny and raw[cur + nx] and dist[cur + nx] == 0:
            dist[cur + nx] = nd
            q.append(cur + nx)
        if y > 0 and raw[cur - nx] and dist[cur - nx] == 0:
            dist[cur - nx] = nd
            q.append(cur - nx)
        if z + 1 < nz and raw[cur + stride_z] and dist[cur + stride_z] == 0:
            dist[cur + stride_z] = nd
            q.append(cur + stride_z)
        if z > 0 and raw[cur - stride_z] and dist[cur - stride_z] == 0:
            dist[cur - stride_z] = nd
            q.append(cur - stride_z)

    return dist


def separate_scapula_and_humerus(
    bone_mask: CompactMask3D,
    volume: CTVolume,
    *,
    min_component_voxels: int = 20,
    min_ap_separation_mm: float = 5.0,
) -> Tuple[Optional[CompactMask3D], Optional[CompactMask3D], Dict[str, Any]]:
    """
    Separate a combined bone foreground mask into disjoint Scapula and Humerus masks in
    verified DICOM_LPS coordinates (+Y = Posterior Scapula, -Y = Anterior Humerus).

    Returns (scapula_mask_or_None, humerus_mask_or_None, separation_metadata).
    """
    if not isinstance(bone_mask, CompactMask3D):
        raise CTSegmentationError("bone_mask must be a CompactMask3D instance.")
    if bone_mask.shape != volume.shape:
        raise CTSegmentationError("bone_mask shape does not match volume shape.")

    labels, comps = connected_components_3d(
        bone_mask,
        volume_for_lps=volume,
        min_voxels=min_component_voxels,
    )
    if not comps:
        return None, None, {
            "method": "none",
            "status": StructureStatus.NOT_COMPUTABLE.value,
            "manual_review_required": True,
            "overlap_voxel_count": 0,
            "notes": "No foreground bone component meets minimum voxel threshold.",
        }

    total = bone_mask.size
    if len(comps) >= 2:
        c0, c1 = comps[0], comps[1]
        assert c0.centroid_lps_mm is not None and c1.centroid_lps_mm is not None
        ap_diff = abs(c0.centroid_lps_mm[1] - c1.centroid_lps_mm[1])
        # Higher +Y in DICOM_LPS is posterior -> Scapula; lower Y is anterior -> Humerus
        if c0.centroid_lps_mm[1] >= c1.centroid_lps_mm[1]:
            scap_id, hum_id = c0.label_id, c1.label_id
        else:
            scap_id, hum_id = c1.label_id, c0.label_id

        scap_bytes = bytearray(total)
        hum_bytes = bytearray(total)
        for i, lbl in enumerate(labels):
            if lbl == scap_id:
                scap_bytes[i] = 1
            elif lbl == hum_id:
                hum_bytes[i] = 1

        ambiguous = ap_diff < min_ap_separation_mm
        return (
            CompactMask3D(bone_mask.shape, scap_bytes),
            CompactMask3D(bone_mask.shape, hum_bytes),
            {
                "method": "connected_components_lps_ap",
                "status": (
                    StructureStatus.ESTIMATED_WITH_ASSUMPTIONS.value
                    if ambiguous
                    else StructureStatus.COMPUTED.value
                ),
                "manual_review_required": ambiguous,
                "ap_separation_mm": round(ap_diff, 4),
                "overlap_voxel_count": 0,
                "notes": (
                    f"Ambiguous anterior-posterior separation ({ap_diff:.2f} mm < {min_ap_separation_mm:.2f} mm)."
                    if ambiguous
                    else "Disjoint components cleanly separated along DICOM_LPS posterior-anterior axis."
                ),
            },
        )

    # Single connected component (e.g., touching glenohumeral joint): distance-layer two-seed split
    comp = comps[0]
    fg_indices = [i for i, lbl in enumerate(labels) if lbl == comp.label_id]
    nz, ny, nx = bone_mask.shape
    stride_z = ny * nx
    y_lps_vals: List[Tuple[int, float]] = []
    for idx in fg_indices:
        z = idx // stride_z
        rem = idx - z * stride_z
        y = rem // nx
        x = rem - y * nx
        pt_lps = volume.voxel_to_lps_mm((float(z), float(y), float(x)))
        y_lps_vals.append((idx, pt_lps[1]))

    sorted_y = sorted(val for _, val in y_lps_vals)
    y_min, y_max = sorted_y[0], sorted_y[-1]
    y_med = sorted_y[len(sorted_y) // 2]
    if (y_max - y_min) < min_ap_separation_mm:
        single_bytes = bytearray(1 if lbl == comp.label_id else 0 for lbl in labels)
        return (
            CompactMask3D(bone_mask.shape, single_bytes),
            None,
            {
                "method": "single_component_unseparable",
                "status": StructureStatus.NOT_COMPUTABLE.value,
                "manual_review_required": True,
                "overlap_voxel_count": 0,
                "notes": "Single bone component has insufficient A-P spread to separate scapula from humerus.",
            },
        )

    dist = _chamfer_distance_layers(bone_mask)
    scap_seed = max((idx for idx, yv in y_lps_vals if yv >= y_med), key=lambda i: dist[i])
    hum_seed = max((idx for idx, yv in y_lps_vals if yv < y_med), key=lambda i: dist[i])

    # Geodesic breadth-first competition prioritized from high-distance cores outward
    ws_owner = bytearray(total)  # 1 = scapula, 2 = humerus
    buckets: Dict[int, deque[int]] = {}
    max_d = max(dist[scap_seed], dist[hum_seed])
    ws_owner[scap_seed] = 1
    ws_owner[hum_seed] = 2
    buckets.setdefault(dist[scap_seed], deque()).append(scap_seed)
    buckets.setdefault(dist[hum_seed], deque()).append(hum_seed)

    cur_d = max_d
    while cur_d >= 1:
        q = buckets.get(cur_d)
        if not q:
            cur_d -= 1
            continue
        cur = q.popleft()
        owner = ws_owner[cur]
        z = cur // stride_z
        rem = cur - z * stride_z
        y = rem // nx
        x = rem - y * nx
        nbs = []
        if x + 1 < nx:
            nbs.append(cur + 1)
        if x > 0:
            nbs.append(cur - 1)
        if y + 1 < ny:
            nbs.append(cur + nx)
        if y > 0:
            nbs.append(cur - nx)
        if z + 1 < nz:
            nbs.append(cur + stride_z)
        if z > 0:
            nbs.append(cur - stride_z)
        for nb in nbs:
            if labels[nb] == comp.label_id and ws_owner[nb] == 0:
                ws_owner[nb] = owner
                nb_d = dist[nb]
                buckets.setdefault(nb_d, deque()).append(nb)
                if nb_d > cur_d:
                    cur_d = nb_d

    scap_bytes = bytearray(1 if o == 1 else 0 for o in ws_owner)
    hum_bytes = bytearray(1 if o == 2 else 0 for o in ws_owner)
    return (
        CompactMask3D(bone_mask.shape, scap_bytes),
        CompactMask3D(bone_mask.shape, hum_bytes),
        {
            "method": "distance_layer_watershed",
            "status": StructureStatus.ESTIMATED_WITH_ASSUMPTIONS.value,
            "manual_review_required": True,
            "overlap_voxel_count": 0,
            "notes": "Single connected bone component split via anterior-posterior core distance watershed; review joint boundary.",
        },
    )


def _centroid_lps(mask: CompactMask3D, volume: CTVolume) -> Optional[Vec3]:
    nz, ny, nx = mask.shape
    stride_z = ny * nx
    raw = mask.raw_bytes
    sz = sy = sx = cnt = 0
    for idx, val in enumerate(raw):
        if val:
            z = idx // stride_z
            rem = idx - z * stride_z
            y = rem // nx
            x = rem - y * nx
            sz += z
            sy += y
            sx += x
            cnt += 1
    if cnt == 0:
        return None
    return volume.voxel_to_lps_mm((sz / cnt, sy / cnt, sx / cnt))


def derive_glenoid_and_humeral_subregions(
    scapula_mask: Optional[CompactMask3D],
    humerus_mask: Optional[CompactMask3D],
    volume: CTVolume,
    *,
    glenoid_top_fraction: float = 0.22,
    humeral_head_top_fraction: float = 0.38,
) -> Tuple[Optional[CompactMask3D], Optional[CompactMask3D], Optional[str]]:
    """
    Derive geometric glenoid-facing scapular ROI and glenoid-facing humeral-head subregion masks.
    Never claims articular cartilage segmentation.
    """
    if scapula_mask is None or humerus_mask is None:
        return None, None, "Both scapula and humerus masks are required to orient geometric articular subregions."

    c_scap = _centroid_lps(scapula_mask, volume)
    c_hum = _centroid_lps(humerus_mask, volume)
    if c_scap is None or c_hum is None:
        return None, None, "Empty scapula or humerus mask."

    dx = c_hum[0] - c_scap[0]
    dy = c_hum[1] - c_scap[1]
    dz = c_hum[2] - c_scap[2]
    norm = math.sqrt(dx * dx + dy * dy + dz * dz)
    if norm <= 1e-6:
        return None, None, "Scapula and humerus centroids coincide; cannot orient glenoid/humeral subregions."
    u = (dx / norm, dy / norm, dz / norm)

    nz, ny, nx = volume.shape
    stride_z = ny * nx

    def _select_top_projected(mask: CompactMask3D, dir_vec: Vec3, top_frac: float) -> Optional[CompactMask3D]:
        proj_list: List[Tuple[int, float]] = []
        raw = mask.raw_bytes
        for idx, val in enumerate(raw):
            if val:
                z = idx // stride_z
                rem = idx - z * stride_z
                y = rem // nx
                x = rem - y * nx
                p = volume.voxel_to_lps_mm((float(z), float(y), float(x)))
                proj = (p[0] - c_scap[0]) * dir_vec[0] + (p[1] - c_scap[1]) * dir_vec[1] + (p[2] - c_scap[2]) * dir_vec[2]
                proj_list.append((idx, proj))
        if len(proj_list) < 6:
            return None
        proj_list.sort(key=lambda item: item[1], reverse=True)
        keep_n = max(6, int(round(top_frac * len(proj_list))))
        out_b = bytearray(mask.size)
        for idx, _ in proj_list[:keep_n]:
            out_b[idx] = 1
        return CompactMask3D(mask.shape, out_b)

    glenoid_roi = _select_top_projected(scapula_mask, u, glenoid_top_fraction)
    # Closest humeral voxels to scapula have minimum projection along u -> reverse vector -u
    hum_head = _select_top_projected(humerus_mask, (-u[0], -u[1], -u[2]), humeral_head_top_fraction)
    return glenoid_roi, hum_head, None


def postprocess_prediction(
    prediction: SegmentationPrediction,
    volume: CTVolume,
    config: Optional[PostprocessConfig] = None,
) -> SegmentationPrediction:
    """
    Apply configurable connected-component cleanup, hole filling, and disjoint bone enforcement
    to a `SegmentationPrediction`.
    """
    cfg = config if config is not None else PostprocessConfig()
    sp = volume.spacing_mm
    vox_vol = sp[0] * sp[1] * sp[2]
    new_structures: Dict[AnatomicalStructure, StructureMaskRecord] = {}
    warnings = list(prediction.warnings)

    occupied = bytearray(volume.data.size)
    priority_order = (
        AnatomicalStructure.SCAPULA,
        AnatomicalStructure.HUMERUS,
        AnatomicalStructure.CLAVICLE,
        AnatomicalStructure.SURROUNDING_STRUCTURES,
        AnatomicalStructure.GLENOID_REGION,
        AnatomicalStructure.HUMERAL_HEAD,
    )

    for struct in priority_order:
        rec = prediction.structures.get(struct)
        if rec is None:
            continue
        if rec.mask is None:
            new_structures[struct] = rec
            continue

        cleaned, _ = filter_small_components(
            rec.mask,
            min_voxels=cfg.min_component_voxels,
            keep_largest_k=(
                1
                if (
                    cfg.keep_largest_component_for_primary_bones
                    and struct in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS)
                )
                else None
            ),
        )
        assumptions = list(rec.assumptions)
        if cfg.fill_interior_holes and rec.representation_kind == RepresentationKind.BINARY_BONE_MASK:
            cleaned, n_filled = fill_interior_holes_3d(cleaned)
            if n_filled > 0:
                assumptions.append(f"Filled {n_filled} enclosed interior cavity voxel(s).")

        if (
            cfg.enforce_disjoint_bones
            and struct in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS, AnatomicalStructure.CLAVICLE)
        ):
            raw_c = cleaned.raw_bytes
            removed_overlap = 0
            for i in range(len(raw_c)):
                if raw_c[i]:
                    if occupied[i]:
                        raw_c[i] = 0
                        removed_overlap += 1
                    else:
                        occupied[i] = 1
            if removed_overlap > 0:
                warnings.append(f"Removed {removed_overlap} overlapping voxel(s) from {struct.value} to preserve disjoint bone masks.")

        cnt = cleaned.count_foreground()
        if cnt == 0:
            new_structures[struct] = StructureMaskRecord(
                structure=struct,
                status=StructureStatus.NOT_COMPUTABLE,
                representation_kind=RepresentationKind.NOT_AVAILABLE,
                mask=None,
                voxel_count=0,
                volume_mm3=0.0,
                assumptions=tuple(assumptions),
                failure_reason=f"Structure '{struct.value}' became empty after component filtering.",
            )
        else:
            new_structures[struct] = StructureMaskRecord(
                structure=struct,
                status=rec.status,
                representation_kind=rec.representation_kind,
                mask=cleaned,
                voxel_count=cnt,
                volume_mm3=cnt * vox_vol,
                assumptions=tuple(assumptions),
                failure_reason=rec.failure_reason,
            )

    return SegmentationPrediction(
        volume_shape=prediction.volume_shape,
        spacing_mm=prediction.spacing_mm,
        origin_lps_mm=prediction.origin_lps_mm,
        row_direction_lps=prediction.row_direction_lps,
        col_direction_lps=prediction.col_direction_lps,
        normal_direction_lps=prediction.normal_direction_lps,
        structures=new_structures,
        model_metadata=prediction.model_metadata,
        device_used=prediction.device_used,
        runtime_seconds=prediction.runtime_seconds,
        coordinate_system=prediction.coordinate_system,
        length_unit=prediction.length_unit,
        cartilage_policy_note=prediction.cartilage_policy_note,
        warnings=tuple(warnings),
    )
