"""
LPS-preserving 3D surface mesh extraction (watertight 5-tet Marching Tetrahedra),
vertex-clustering decimation, STL/PLY export (strictly refusing to overwrite existing
files), and quality assessment reusing `backend.app.services.mesh_quality.analyze_mesh`.

Pure Python 3.11 stdlib. No `scikit-image` or `trimesh` required.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
import struct
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.app.services.mesh_quality import MeshParseError, analyze_mesh

from .volume_io import CTSegmentationError, CTVolume, CompactMask3D

Point3D = Tuple[float, float, float]
Triangle = Tuple[int, int, int]


class InvalidMeshError(CTSegmentationError):
    """Raised when an extracted or decimated mesh is empty, degenerate, or invalid."""


@dataclass(frozen=True)
class ExtractedMesh:
    """Validated 3D surface mesh in canonical DICOM_LPS millimetres."""

    structure_name: str
    vertices_lps_mm: Tuple[Point3D, ...]
    faces: Tuple[Triangle, ...]
    coordinate_system: str = "DICOM_LPS"
    length_unit: str = "mm"
    voxel_count: int = 0
    signed_volume_mm3: float = 0.0
    surface_area_mm2: float = 0.0
    quality_report: Optional[Dict[str, Any]] = None


# 5-tet Kuhn decompositions for parity 0 and parity 1 (exact face-diagonal matching!)
_TETS_PARITY_0: Tuple[Tuple[int, int, int, int], ...] = (
    (0, 3, 5, 6),
    (1, 0, 3, 5),
    (2, 0, 6, 3),
    (4, 0, 5, 6),
    (7, 3, 6, 5),
)

_TETS_PARITY_1: Tuple[Tuple[int, int, int, int], ...] = (
    (1, 2, 4, 7),
    (0, 1, 2, 4),
    (3, 1, 7, 2),
    (5, 1, 4, 7),
    (6, 2, 7, 4),
)

_CUBE_CORNER_OFFSETS: Tuple[Tuple[int, int, int], ...] = (
    (0, 0, 0),  # 0
    (0, 0, 1),  # 1
    (0, 1, 0),  # 2
    (0, 1, 1),  # 3
    (1, 0, 0),  # 4
    (1, 0, 1),  # 5
    (1, 1, 0),  # 6
    (1, 1, 1),  # 7
)


def _cross(a: Point3D, b: Point3D) -> Point3D:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot(a: Point3D, b: Point3D) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _sub(a: Point3D, b: Point3D) -> Point3D:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _orient_triangle(
    vertices: Sequence[Point3D],
    tri: Triangle,
    outward_hint_dir: Point3D,
) -> Triangle:
    p0, p1, p2 = vertices[tri[0]], vertices[tri[1]], vertices[tri[2]]
    n = _cross(_sub(p1, p0), _sub(p2, p0))
    if _dot(n, outward_hint_dir) < 0.0:
        return (tri[0], tri[2], tri[1])
    return tri


def _compute_area_and_signed_volume(
    vertices: Sequence[Point3D],
    faces: Sequence[Triangle],
) -> Tuple[float, float]:
    area = 0.0
    vol6 = 0.0
    for a, b, c in faces:
        pa, pb, pc = vertices[a], vertices[b], vertices[c]
        cr = _cross(_sub(pb, pa), _sub(pc, pa))
        area += 0.5 * math.sqrt(_dot(cr, cr))
        vol6 += _dot(pa, _cross(pb, pc))
    return area, abs(vol6) / 6.0


def extract_surface_mesh_lps(
    mask: CompactMask3D,
    volume: CTVolume,
    *,
    structure_name: str = "structure",
    taubin_smoothing_iters: int = 0,
    validate_quality: bool = True,
) -> ExtractedMesh:
    """
    Extract a watertight, outward-wound 2-manifold triangle mesh in canonical DICOM_LPS mm
    from a `CompactMask3D` using parity-matched 5-tetrahedron Marching Tetrahedra on a
    1-voxel zero-padded lattice.
    """
    if not isinstance(mask, CompactMask3D):
        raise CTSegmentationError("mask must be a CompactMask3D instance.")
    if mask.shape != volume.shape:
        raise CTSegmentationError("mask shape does not match CTVolume shape.")
    fg_count = mask.count_foreground()
    if fg_count == 0:
        raise InvalidMeshError(f"Cannot extract mesh for '{structure_name}': mask is empty.")
    if isinstance(taubin_smoothing_iters, bool) or taubin_smoothing_iters < 0:
        raise CTSegmentationError("taubin_smoothing_iters must be >= 0.")

    nz, ny, nx = mask.shape
    pz, py, px = nz + 2, ny + 2, nx + 2
    p_stride_z = py * px

    # Virtual padded grid indices [0..nz+1, 0..ny+1, 0..nx+1]; real mask sits at [1..nz, 1..ny, 1..nx]
    # Note: cell (cz, cy, cx) touches real corners mapped by (z-1, y-1, x-1)
    padded = bytearray(pz * py * px)
    src = mask.raw_bytes
    src_stride_z = ny * nx
    for z in range(nz):
        s_z = z * src_stride_z
        d_z = (z + 1) * p_stride_z
        for y in range(ny):
            s_row = s_z + y * nx
            d_row = d_z + (y + 1) * px + 1
            padded[d_row : d_row + nx] = src[s_row : s_row + nx]

    def _grid_lps(gz: int, gy: int, gx: int) -> Point3D:
        return volume.voxel_to_lps_mm((float(gz - 1), float(gy - 1), float(gx - 1)))

    # Precompute LPS coordinate only on demand for active edge vertices
    corner_lps_cache: Dict[int, Point3D] = {}

    def _corner_lps(g_idx: int, gz: int, gy: int, gx: int) -> Point3D:
        pt = corner_lps_cache.get(g_idx)
        if pt is None:
            pt = _grid_lps(gz, gy, gx)
            corner_lps_cache[g_idx] = pt
        return pt

    edge_to_vid: Dict[Tuple[int, int], int] = {}
    vertices: List[Point3D] = []
    faces: List[Triangle] = []

    def _get_edge_midpoint_vid(idx_a: int, pt_a: Point3D, idx_b: int, pt_b: Point3D) -> int:
        key = (idx_a, idx_b) if idx_a < idx_b else (idx_b, idx_a)
        vid = edge_to_vid.get(key)
        if vid is not None:
            return vid
        vid = len(vertices)
        vertices.append((0.5 * (pt_a[0] + pt_b[0]), 0.5 * (pt_a[1] + pt_b[1]), 0.5 * (pt_a[2] + pt_b[2])))
        edge_to_vid[key] = vid
        return vid

    for cz in range(pz - 1):
        for cy in range(py - 1):
            base = cz * p_stride_z + cy * px
            for cx in range(px - 1):
                c_g_idxs = (
                    base + cx,
                    base + cx + 1,
                    base + px + cx,
                    base + px + cx + 1,
                    base + p_stride_z + cx,
                    base + p_stride_z + cx + 1,
                    base + p_stride_z + px + cx,
                    base + p_stride_z + px + cx + 1,
                )
                c_vals = (
                    padded[c_g_idxs[0]],
                    padded[c_g_idxs[1]],
                    padded[c_g_idxs[2]],
                    padded[c_g_idxs[3]],
                    padded[c_g_idxs[4]],
                    padded[c_g_idxs[5]],
                    padded[c_g_idxs[6]],
                    padded[c_g_idxs[7]],
                )
                s_vals = c_vals[0] + c_vals[1] + c_vals[2] + c_vals[3] + c_vals[4] + c_vals[5] + c_vals[6] + c_vals[7]
                if s_vals == 0 or s_vals == 8:
                    continue

                tets = _TETS_PARITY_0 if ((cz + cy + cx) & 1) == 0 else _TETS_PARITY_1
                for tet in tets:
                    ins: List[int] = []
                    outs: List[int] = []
                    for lc in tet:
                        if c_vals[lc]:
                            ins.append(lc)
                        else:
                            outs.append(lc)
                    if not ins or not outs:
                        continue

                    # Outward hint vector in LPS from mean(in) -> mean(out)
                    in_pts = [
                        _corner_lps(
                            c_g_idxs[lc],
                            cz + _CUBE_CORNER_OFFSETS[lc][0],
                            cy + _CUBE_CORNER_OFFSETS[lc][1],
                            cx + _CUBE_CORNER_OFFSETS[lc][2],
                        )
                        for lc in ins
                    ]
                    out_pts = [
                        _corner_lps(
                            c_g_idxs[lc],
                            cz + _CUBE_CORNER_OFFSETS[lc][0],
                            cy + _CUBE_CORNER_OFFSETS[lc][1],
                            cx + _CUBE_CORNER_OFFSETS[lc][2],
                        )
                        for lc in outs
                    ]
                    mean_in = (
                        sum(p[0] for p in in_pts) / len(in_pts),
                        sum(p[1] for p in in_pts) / len(in_pts),
                        sum(p[2] for p in in_pts) / len(in_pts),
                    )
                    mean_out = (
                        sum(p[0] for p in out_pts) / len(out_pts),
                        sum(p[1] for p in out_pts) / len(out_pts),
                        sum(p[2] for p in out_pts) / len(out_pts),
                    )
                    out_dir = _sub(mean_out, mean_in)

                    if len(ins) == 1:
                        i0 = ins[0]
                        p_in = in_pts[0]
                        v0 = _get_edge_midpoint_vid(c_g_idxs[i0], p_in, c_g_idxs[outs[0]], out_pts[0])
                        v1 = _get_edge_midpoint_vid(c_g_idxs[i0], p_in, c_g_idxs[outs[1]], out_pts[1])
                        v2 = _get_edge_midpoint_vid(c_g_idxs[i0], p_in, c_g_idxs[outs[2]], out_pts[2])
                        faces.append(_orient_triangle(vertices, (v0, v1, v2), out_dir))
                    elif len(ins) == 3:
                        o0 = outs[0]
                        p_out = out_pts[0]
                        v0 = _get_edge_midpoint_vid(c_g_idxs[ins[0]], in_pts[0], c_g_idxs[o0], p_out)
                        v1 = _get_edge_midpoint_vid(c_g_idxs[ins[1]], in_pts[1], c_g_idxs[o0], p_out)
                        v2 = _get_edge_midpoint_vid(c_g_idxs[ins[2]], in_pts[2], c_g_idxs[o0], p_out)
                        faces.append(_orient_triangle(vertices, (v0, v1, v2), out_dir))
                    else:
                        # 2 inside, 2 outside -> quad cut into 2 triangles
                        v00 = _get_edge_midpoint_vid(c_g_idxs[ins[0]], in_pts[0], c_g_idxs[outs[0]], out_pts[0])
                        v01 = _get_edge_midpoint_vid(c_g_idxs[ins[0]], in_pts[0], c_g_idxs[outs[1]], out_pts[1])
                        v11 = _get_edge_midpoint_vid(c_g_idxs[ins[1]], in_pts[1], c_g_idxs[outs[1]], out_pts[1])
                        v10 = _get_edge_midpoint_vid(c_g_idxs[ins[1]], in_pts[1], c_g_idxs[outs[0]], out_pts[0])
                        faces.append(_orient_triangle(vertices, (v00, v01, v11), out_dir))
                        faces.append(_orient_triangle(vertices, (v00, v11, v10), out_dir))

    if not vertices or len(faces) < 4:
        raise InvalidMeshError(f"Extracted mesh for '{structure_name}' is degenerate ({len(faces)} faces).")

    if taubin_smoothing_iters > 0:
        vertices = _taubin_smooth(vertices, faces, iterations=taubin_smoothing_iters)

    return _finalize_mesh(
        structure_name=structure_name,
        vertices=vertices,
        faces=faces,
        voxel_count=fg_count,
        validate_quality=validate_quality,
    )


def _taubin_smooth(
    vertices: List[Point3D],
    faces: Sequence[Triangle],
    *,
    iterations: int = 2,
    lam: float = 0.45,
    mu: float = -0.47,
) -> List[Point3D]:
    n = len(vertices)
    adj: List[set[int]] = [set() for _ in range(n)]
    for a, b, c in faces:
        adj[a].add(b)
        adj[a].add(c)
        adj[b].add(a)
        adj[b].add(c)
        adj[c].add(a)
        adj[c].add(b)

    cur = list(vertices)

    def _laplacian_step(pts: List[Point3D], factor: float) -> List[Point3D]:
        nxt: List[Point3D] = []
        for i, p in enumerate(pts):
            nbs = adj[i]
            if not nbs:
                nxt.append(p)
                continue
            k = float(len(nbs))
            mx = sum(pts[j][0] for j in nbs) / k
            my = sum(pts[j][1] for j in nbs) / k
            mz = sum(pts[j][2] for j in nbs) / k
            nxt.append((p[0] + factor * (mx - p[0]), p[1] + factor * (my - p[1]), p[2] + factor * (mz - p[2])))
        return nxt

    for _ in range(iterations):
        cur = _laplacian_step(cur, lam)
        cur = _laplacian_step(cur, mu)
    return cur


def _finalize_mesh(
    *,
    structure_name: str,
    vertices: Sequence[Point3D],
    faces: Sequence[Triangle],
    voxel_count: int,
    validate_quality: bool = True,
) -> ExtractedMesh:
    area, signed_vol = _compute_area_and_signed_volume(vertices, faces)
    if area <= 1e-8 or not math.isfinite(area) or not math.isfinite(signed_vol):
        raise InvalidMeshError(f"Mesh '{structure_name}' has degenerate surface area ({area}).")

    q_report: Optional[Dict[str, Any]] = None
    if validate_quality:
        ply_bytes = export_mesh_ply_bytes(vertices, faces)
        try:
            q_report = analyze_mesh(ply_bytes, "ply")
        except MeshParseError as exc:
            raise InvalidMeshError(f"Mesh quality analyzer rejected '{structure_name}': {exc}") from exc
        if q_report.get("degenerateTriangleCount", 0) > 0:
            raise InvalidMeshError(
                f"Mesh '{structure_name}' contains {q_report['degenerateTriangleCount']} degenerate triangles."
            )

    return ExtractedMesh(
        structure_name=structure_name,
        vertices_lps_mm=tuple(vertices),
        faces=tuple(faces),
        voxel_count=voxel_count,
        signed_volume_mm3=signed_vol,
        surface_area_mm2=area,
        quality_report=q_report,
    )


def decimate_mesh_vertex_clustering(
    mesh: ExtractedMesh,
    *,
    grid_step_mm: float = 2.5,
    validate_quality: bool = True,
) -> ExtractedMesh:
    """
    Lightweight voxel-grid vertex clustering decimation in LPS mm.
    Rejects excessive decimation that collapses the mesh below 4 valid triangles.
    """
    if not isinstance(mesh, ExtractedMesh):
        raise CTSegmentationError("mesh must be an ExtractedMesh instance.")
    if isinstance(grid_step_mm, bool) or grid_step_mm <= 0.0 or not math.isfinite(grid_step_mm):
        raise CTSegmentationError("grid_step_mm must be a finite positive float.")

    verts = mesh.vertices_lps_mm
    if not verts:
        raise InvalidMeshError("Cannot decimate empty mesh.")
    min_x = min(p[0] for p in verts)
    min_y = min(p[1] for p in verts)
    min_z = min(p[2] for p in verts)

    clusters: Dict[Tuple[int, int, int], List[int]] = {}
    v_to_cell: List[Tuple[int, int, int]] = []
    for idx, (x, y, z) in enumerate(verts):
        cell = (
            int(math.floor((x - min_x) / grid_step_mm)),
            int(math.floor((y - min_y) / grid_step_mm)),
            int(math.floor((z - min_z) / grid_step_mm)),
        )
        v_to_cell.append(cell)
        clusters.setdefault(cell, []).append(idx)

    cell_to_new_vid: Dict[Tuple[int, int, int], int] = {}
    new_verts: List[Point3D] = []
    for cell in sorted(clusters.keys()):
        idxs = clusters[cell]
        k = float(len(idxs))
        cell_to_new_vid[cell] = len(new_verts)
        new_verts.append(
            (
                sum(verts[i][0] for i in idxs) / k,
                sum(verts[i][1] for i in idxs) / k,
                sum(verts[i][2] for i in idxs) / k,
            )
        )

    new_faces: List[Triangle] = []
    seen_tris: set[Tuple[int, int, int]] = set()
    for a, b, c in mesh.faces:
        na = cell_to_new_vid[v_to_cell[a]]
        nb = cell_to_new_vid[v_to_cell[b]]
        nc = cell_to_new_vid[v_to_cell[c]]
        if na == nb or nb == nc or na == nc:
            continue
        pa, pb, pc = new_verts[na], new_verts[nb], new_verts[nc]
        cr = _cross(_sub(pb, pa), _sub(pc, pa))
        if math.sqrt(_dot(cr, cr)) <= 1e-8:
            continue
        canon = tuple(sorted((na, nb, nc)))
        if canon in seen_tris:
            continue
        seen_tris.add(canon)  # type: ignore[arg-type]
        new_faces.append((na, nb, nc))

    if len(new_faces) < 4:
        raise InvalidMeshError(
            f"Decimation at grid_step_mm={grid_step_mm} collapsed mesh '{mesh.structure_name}' to < 4 triangles."
        )

    area, signed_vol = _compute_area_and_signed_volume(new_verts, new_faces)
    q_report: Optional[Dict[str, Any]] = None
    if validate_quality:
        q_report = analyze_mesh(export_mesh_ply_bytes(new_verts, new_faces), "ply")

    return ExtractedMesh(
        structure_name=mesh.structure_name,
        vertices_lps_mm=tuple(new_verts),
        faces=tuple(new_faces),
        voxel_count=mesh.voxel_count,
        signed_volume_mm3=signed_vol,
        surface_area_mm2=area,
        quality_report=q_report,
    )


def export_mesh_stl_bytes(vertices: Sequence[Point3D], faces: Sequence[Triangle]) -> bytes:
    """Serialize vertices (DICOM_LPS mm) and triangular faces into binary STL bytes."""
    if not vertices or not faces:
        raise InvalidMeshError("Cannot export empty mesh to STL.")
    header = b"ShoulderTwin P2 LPS Research Mesh (mm)".ljust(80, b"\0")
    chunks: List[bytes] = [header, struct.pack("<I", len(faces))]
    for a, b, c in faces:
        pa, pb, pc = vertices[a], vertices[b], vertices[c]
        cr = _cross(_sub(pb, pa), _sub(pc, pa))
        ln = math.sqrt(_dot(cr, cr))
        n = (cr[0] / ln, cr[1] / ln, cr[2] / ln) if ln > 1e-12 else (0.0, 0.0, 0.0)
        chunks.append(struct.pack("<3f3f3f3fH", *n, *pa, *pb, *pc, 0))
    return b"".join(chunks)


def export_mesh_ply_bytes(vertices: Sequence[Point3D], faces: Sequence[Triangle]) -> bytes:
    """Serialize vertices (DICOM_LPS mm) and indexed faces into ASCII PLY bytes."""
    if not vertices or not faces:
        raise InvalidMeshError("Cannot export empty mesh to PLY.")
    lines = [
        "ply",
        "format ascii 1.0",
        "comment ShoulderTwin P2 DICOM_LPS mm mesh",
        f"element vertex {len(vertices)}",
        "property float x",
        "property float y",
        "property float z",
        f"element face {len(faces)}",
        "property list uchar int vertex_indices",
        "end_header",
    ]
    for x, y, z in vertices:
        lines.append(f"{x:.6f} {y:.6f} {z:.6f}")
    for a, b, c in faces:
        lines.append(f"3 {a} {b} {c}")
    lines.append("")
    return "\n".join(lines).encode("ascii")


def write_mesh_file(
    mesh: ExtractedMesh,
    output_path: str,
    *,
    file_format: str = "stl",
    overwrite: bool = False,
) -> str:
    """
    Write an `ExtractedMesh` to `.stl` or `.ply` without overwriting existing files unless
    explicitly permitted (`overwrite=False` default).
    """
    if not isinstance(mesh, ExtractedMesh):
        raise CTSegmentationError("mesh must be an ExtractedMesh instance.")
    if os.path.exists(output_path) and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing mesh file: {output_path!r}")

    fmt = file_format.lower().lstrip(".")
    if fmt == "stl":
        payload = export_mesh_stl_bytes(mesh.vertices_lps_mm, mesh.faces)
    elif fmt == "ply":
        payload = export_mesh_ply_bytes(mesh.vertices_lps_mm, mesh.faces)
    else:
        raise CTSegmentationError(f"Unsupported mesh export format '{file_format}'. Use 'stl' or 'ply'.")

    parent = os.path.dirname(os.path.abspath(output_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(output_path, "wb") as f:
        f.write(payload)
    return output_path
