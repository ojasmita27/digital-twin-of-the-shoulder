"""
End-to-end CT segmentation pipeline orchestrator and analytical synthetic shoulder phantom builder.

Supports CPU/6 GB RAM local execution via `ClassicalThresholdSegmentationAdapter` as well as
optional GPU/research adapters, postprocessing, LPS mesh extraction, validation, and handoff.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from research.clinical_morphometry import AnatomicalLandmarkSet
from research.round9_ate_ablation.geometry import AnatomicalSide
from research.round9_ate_ablation.se3 import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    SE3Transform,
    exp_so3,
    normalize_vec3,
    vec_add,
    vec_norm,
    vec_scale,
    vec_sub,
)

from .classical_baseline import ClassicalThresholdSegmentationAdapter
from .evaluation import (
    EvaluationCohortKind,
    SegmentationEvaluationReport,
    evaluate_segmentation_prediction,
)
from .mesh_export import ExtractedMesh, decimate_mesh_vertex_clustering, extract_surface_mesh_lps
from .model_interface import AnatomicalStructure, SegmentationModelAdapter, SegmentationPrediction
from .morphometry_adapter import SegmentationMorphometryHandoff, export_segmentation_to_morphometry_and_validation
from .postprocessing import PostprocessConfig, postprocess_prediction
from .preprocessing import PreprocessConfig, PreprocessedCTVolume, preprocess_ct_volume
from .volume_io import (
    CTSegmentationError,
    CTVolume,
    CompactMask3D,
    build_volume_from_dicom_slices,
)

Vec3 = Tuple[float, float, float]


@dataclass(frozen=True)
class SegmentationPipelineConfig:
    """Configuration bundle for `run_segmentation_pipeline`."""

    preprocess: PreprocessConfig = PreprocessConfig()
    postprocess: PostprocessConfig = PostprocessConfig()
    extract_meshes: bool = True
    mesh_structures: Tuple[AnatomicalStructure, ...] = (
        AnatomicalStructure.SCAPULA,
        AnatomicalStructure.HUMERUS,
    )
    decimate_grid_step_mm: Optional[float] = None
    taubin_smoothing_iters: int = 1


@dataclass(frozen=True)
class SegmentationPipelineResult:
    """Complete reproducible output artifact from `run_segmentation_pipeline`."""

    preprocessed: PreprocessedCTVolume
    raw_prediction: SegmentationPrediction
    postprocessed_prediction: SegmentationPrediction
    meshes: Dict[AnatomicalStructure, ExtractedMesh]
    evaluation: Optional[SegmentationEvaluationReport]
    handoff: SegmentationMorphometryHandoff

    def to_summary_dict(self) -> Dict[str, Any]:
        return {
            "preprocessed_shape": list(self.preprocessed.volume.shape),
            "source_shape": list(self.preprocessed.source_shape),
            "coordinate_system": self.preprocessed.volume.coordinate_system,
            "length_unit": self.preprocessed.volume.length_unit,
            "prediction": self.postprocessed_prediction.to_metadata_dict(),
            "meshes": {
                k.value: {
                    "vertex_count": len(m.vertices_lps_mm),
                    "face_count": len(m.faces),
                    "surface_area_mm2": round(m.surface_area_mm2, 4),
                    "signed_volume_mm3": round(m.signed_volume_mm3, 4),
                    "watertight": m.quality_report.get("watertight") if m.quality_report else None,
                    "non_manifold_edges": (
                        m.quality_report.get("nonManifoldEdgeCount") if m.quality_report else None
                    ),
                }
                for k, m in self.meshes.items()
            },
            "evaluation": self.evaluation.to_dict() if self.evaluation is not None else None,
            "handoff": self.handoff.to_dict(),
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_summary_dict(), indent=indent, sort_keys=True)


def run_segmentation_pipeline(
    volume: CTVolume,
    *,
    adapter: Optional[SegmentationModelAdapter] = None,
    config: Optional[SegmentationPipelineConfig] = None,
    research_case_id: str = "SEG_CASE_001",
    side: Optional[AnatomicalSide] = None,
    reference_masks: Optional[Mapping[AnatomicalStructure | str, Optional[CompactMask3D]]] = None,
    cohort_kind: EvaluationCohortKind = EvaluationCohortKind.SYNTHETIC_PHANTOM,
    verified_landmarks: Optional[AnatomicalLandmarkSet] = None,
    is_synthetic: bool = False,
) -> SegmentationPipelineResult:
    """Execute end-to-end CT preprocessing, segmentation, postprocessing, mesh export, evaluation, and handoff."""
    if not isinstance(volume, CTVolume):
        raise CTSegmentationError("volume must be a CTVolume instance.")
    cfg = config if config is not None else SegmentationPipelineConfig()
    model = adapter if adapter is not None else ClassicalThresholdSegmentationAdapter()

    pre = preprocess_ct_volume(volume, cfg.preprocess)
    raw_pred = model.segment(pre)
    clean_pred = postprocess_prediction(raw_pred, pre.volume, cfg.postprocess)

    meshes: Dict[AnatomicalStructure, ExtractedMesh] = {}
    if cfg.extract_meshes:
        for struct in cfg.mesh_structures:
            mask = clean_pred.get_mask(struct)
            if mask is not None and mask.count_foreground() > 0:
                mesh = extract_surface_mesh_lps(
                    mask,
                    pre.volume,
                    structure_name=struct.value,
                    taubin_smoothing_iters=cfg.taubin_smoothing_iters,
                    validate_quality=True,
                )
                if cfg.decimate_grid_step_mm is not None:
                    mesh = decimate_mesh_vertex_clustering(
                        mesh,
                        grid_step_mm=cfg.decimate_grid_step_mm,
                        validate_quality=True,
                    )
                meshes[struct] = mesh

    eval_report: Optional[SegmentationEvaluationReport] = None
    if reference_masks is not None:
        eval_report = evaluate_segmentation_prediction(
            clean_pred,
            reference_masks,
            cohort_kind=cohort_kind,
        )

    handoff = export_segmentation_to_morphometry_and_validation(
        clean_pred,
        pre.volume,
        research_case_id=research_case_id,
        side=side,
        meshes_by_structure=meshes,
        verified_landmarks=verified_landmarks,
        is_synthetic=is_synthetic,
    )

    return SegmentationPipelineResult(
        preprocessed=pre,
        raw_prediction=raw_pred,
        postprocessed_prediction=clean_pred,
        meshes=meshes,
        evaluation=eval_report,
        handoff=handoff,
    )


@dataclass(frozen=True)
class SyntheticShoulderPhantom:
    """Analytical synthetic CT volume + exact ground-truth masks and anatomical reference."""

    volume: CTVolume
    reference_masks: Dict[AnatomicalStructure, CompactMask3D]
    scapula_centroid_lps_mm: Vec3
    humerus_head_center_lps_mm: Vec3
    humerus_head_radius_mm: float
    landmarks: AnatomicalLandmarkSet


def build_synthetic_shoulder_ct_phantom(
    *,
    research_case_id: str = "SYNTH_PHANTOM_01",
    shape: Tuple[int, int, int] = (24, 28, 28),
    spacing_mm: Tuple[float, float, float] = (2.0, 2.0, 2.0),
    origin_lps_mm: Vec3 = (100.0, -30.0, 200.0),
    rotate_deg: float = 0.0,
    rescale_slope: float = 1.0,
    rescale_intercept: float = -1024.0,
    side: AnatomicalSide = AnatomicalSide.right,
    touching_joint: bool = False,
) -> SyntheticShoulderPhantom:
    """
    Create a lightweight, deterministic, non-axis-aligned analytical CT phantom in DICOM_LPS mm:
    - Posterior Scapula ellipsoid/block (+Y_lps side)
    - Anterior-Lateral Humerus spherical head + proximal shaft (-Y_lps & lateral side)
    - Rescaled through `rescaleSlope`/`rescaleIntercept` via `build_volume_from_dicom_slices`
      to simultaneously verify HU slope/intercept rescaling & slice ordering!
    """
    nz, ny, nx = shape
    dz, dy, dx = spacing_mm
    rot = exp_so3(vec_scale(normalize_vec3((0.0, 0.0, 1.0)), math.radians(rotate_deg)))
    rdir: Vec3 = (rot[0][0], rot[1][0], rot[2][0])
    cdir: Vec3 = (rot[0][1], rot[1][1], rot[2][1])
    ndir = (
        rdir[1] * cdir[2] - rdir[2] * cdir[1],
        rdir[2] * cdir[0] - rdir[0] * cdir[2],
        rdir[0] * cdir[1] - rdir[1] * cdir[0],
    )
    _ = side

    # Center of volume in LPS mm
    vol_center = vec_add(
        origin_lps_mm,
        vec_add(
            vec_scale(ndir, 0.5 * (nz - 1) * dz),
            vec_add(vec_scale(rdir, 0.5 * (ny - 1) * dy), vec_scale(cdir, 0.5 * (nx - 1) * dx)),
        ),
    )
    # Place Scapula posterior (+Y_lps) and Humerus anterior (-Y_lps)
    scap_center = vec_add(vol_center, (0.0, 11.0, 0.0))
    hum_center = vec_add(vol_center, (-2.0, -4.0 if touching_joint else -11.0, 1.0))
    hum_rad = 9.0

    # Local orthogonal basis for scapular plate (medial-lateral, ant-post, sup-inf)
    scap_mask_bytes = bytearray(nz * ny * nx)
    hum_mask_bytes = bytearray(nz * ny * nx)

    slices_payload: List[Tuple[Dict[str, Any], List[List[int]]]] = []
    # Provide slices in reverse order intentionally to verify physical slice sorting!
    for z in reversed(range(nz)):
        pos_z = vec_add(origin_lps_mm, vec_scale(ndir, z * dz))
        grid: List[List[int]] = []
        for y in range(ny):
            row_vals: List[int] = []
            for x in range(nx):
                p = vec_add(pos_z, vec_add(vec_scale(rdir, y * dy), vec_scale(cdir, x * dx)))
                # Ellipsoidal scapula body posterior (+Y)
                ds = vec_sub(p, scap_center)
                in_scap = (ds[0] / 12.0) ** 2 + (ds[1] / 6.5) ** 2 + (ds[2] / 11.0) ** 2 <= 1.0

                # Spherical humeral head (+ short shaft extending inferiorly)
                dh = vec_sub(p, hum_center)
                in_head = vec_norm(dh) <= hum_rad
                in_shaft = (
                    (dh[0] / 4.5) ** 2 + (dh[1] / 4.5) ** 2 <= 1.0
                    and -14.0 <= dh[2] <= 0.0
                )
                in_hum = (in_head or in_shaft) and not in_scap

                flat_idx = z * (ny * nx) + y * nx + x
                if in_scap:
                    scap_mask_bytes[flat_idx] = 1
                    hu_val = 650.0
                elif in_hum:
                    hum_mask_bytes[flat_idx] = 1
                    hu_val = 750.0
                else:
                    hu_val = 30.0  # soft tissue background

                raw_stored = int(round((hu_val - rescale_intercept) / rescale_slope))
                row_vals.append(raw_stored)
            grid.append(row_vals)

        meta = {
            "filename": f"slice_{z:03d}.dcm",
            "modality": "CT",
            "seriesInstanceUid": f"1.2.826.0.1.{research_case_id}",
            "studyInstanceUid": f"1.2.826.0.2.{research_case_id}",
            "sopInstanceUid": f"1.2.826.0.3.{research_case_id}.{z}",
            "instanceNumber": z + 1,
            "rows": ny,
            "columns": nx,
            "pixelSpacingMm": [dy, dx],
            "sliceThicknessMm": dz,
            "imagePositionPatient": list(pos_z),
            "imageOrientationPatient": [*rdir, *cdir],
            "rescaleSlope": rescale_slope,
            "rescaleIntercept": rescale_intercept,
            "hasPixelData": True,
        }
        slices_payload.append((meta, grid))

    vol = build_volume_from_dicom_slices(
        slices_payload,
        research_case_id=research_case_id,
        reject_on_gaps=True,
        unit_verified=True,
        relative_source_ref=f"synthetic/{research_case_id}/ct",
    )

    ref_masks = {
        AnatomicalStructure.SCAPULA: CompactMask3D(shape, scap_mask_bytes),
        AnatomicalStructure.HUMERUS: CompactMask3D(shape, hum_mask_bytes),
    }

    landmarks = AnatomicalLandmarkSet(
        side=side,
        glenoid_center_mm=scap_center,
        glenoid_superior_mm=vec_add(scap_center, (0.0, 0.0, 10.0)),
        glenoid_inferior_mm=vec_add(scap_center, (0.0, 0.0, -10.0)),
        trigonum_scapulae_mm=vec_add(scap_center, (60.0 if side == AnatomicalSide.right else -60.0, 0.0, 0.0)),
        humeral_head_center_mm=hum_center,
    )

    return SyntheticShoulderPhantom(
        volume=vol,
        reference_masks=ref_masks,
        scapula_centroid_lps_mm=scap_center,
        humerus_head_center_lps_mm=hum_center,
        humerus_head_radius_mm=hum_rad,
        landmarks=landmarks,
    )
