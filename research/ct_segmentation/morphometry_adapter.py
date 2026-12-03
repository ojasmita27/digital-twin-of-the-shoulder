"""
Safe research-only adapter exporting CT segmentation masks, extracted meshes, and
subregion ROIs into `research.clinical_morphometry` and `research.clinical_validation`.

Strictly preserves coordinate/unit metadata (`DICOM_LPS`, `mm`), model provenance,
and non-clinical research status (`clinically_validated=False`).
Never fabricates scapular landmarks from segmentation masks alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from research.clinical_morphometry import (
    AnatomicalLandmarkSet,
    ClinicalMorphometryReport,
    MeshGeometry,
    ShoulderMorphometryBridge,
)
from research.clinical_validation import (
    AnnotationCompletenessStatus,
    AnnotationMethod,
    CaseAnnotationBundle,
    ImageMetadata,
    LandmarkAnnotation,
    LandmarkType,
    MorphometryCompatibilityResult,
    ROIAnnotation,
    ROIType,
    validate_deidentified_research_id,
    validate_relative_reference_path,
    verify_report_compatibility,
)
from research.round9_ate_ablation.geometry import AnatomicalSide
from research.round9_ate_ablation.se3 import COORDINATE_SYSTEM, LENGTH_UNIT

from .mesh_export import ExtractedMesh
from .model_interface import AnatomicalStructure, SegmentationPrediction
from .volume_io import CTSegmentationError, CTVolume, CompactMask3D

Vec3 = Tuple[float, float, float]


@dataclass(frozen=True)
class SegmentationMorphometryHandoff:
    """
    Reproducible provenance-tagged handoff connecting `research.ct_segmentation` outputs
    to `research.clinical_morphometry` and `research.clinical_validation`.
    """

    research_case_id: str
    coordinate_system: str
    length_unit: str
    clinically_validated: bool
    model_provenance: Dict[str, Any]
    scapula_mesh: Optional[MeshGeometry]
    humerus_mesh: Optional[MeshGeometry]
    scapula_mesh_ref: Optional[str]
    humerus_mesh_ref: Optional[str]
    glenoid_roi_points_lps_mm: Optional[Tuple[Vec3, ...]]
    humeral_head_roi_points_lps_mm: Optional[Tuple[Vec3, ...]]
    validation_bundle: CaseAnnotationBundle
    clinical_morphometry_report: Optional[ClinicalMorphometryReport]
    compatibility_check: Optional[MorphometryCompatibilityResult]
    notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "research_case_id": self.research_case_id,
            "coordinate_system": self.coordinate_system,
            "length_unit": self.length_unit,
            "clinically_validated": self.clinically_validated,
            "model_provenance": dict(self.model_provenance),
            "has_scapula_mesh": self.scapula_mesh is not None,
            "has_humerus_mesh": self.humerus_mesh is not None,
            "scapula_mesh_ref": self.scapula_mesh_ref,
            "humerus_mesh_ref": self.humerus_mesh_ref,
            "glenoid_roi_point_count": len(self.glenoid_roi_points_lps_mm) if self.glenoid_roi_points_lps_mm else 0,
            "humeral_head_roi_point_count": (
                len(self.humeral_head_roi_points_lps_mm) if self.humeral_head_roi_points_lps_mm else 0
            ),
            "has_morphometry_report": self.clinical_morphometry_report is not None,
            "compatible_with_validation": (
                self.compatibility_check.compatible if self.compatibility_check is not None else None
            ),
            "notes": list(self.notes),
        }


def _extract_boundary_or_sampled_lps_points(
    mask: CompactMask3D,
    volume: CTVolume,
    *,
    max_points: int = 2000,
) -> Tuple[Vec3, ...]:
    """
    Convert 6-connected boundary voxels of an ROI mask directly into canonical DICOM_LPS mm,
    deterministically subsampling only if point count exceeds `max_points`.
    """
    nz, ny, nx = mask.shape
    stride_z = ny * nx
    raw = mask.raw_bytes
    pts: List[Vec3] = []
    for idx, val in enumerate(raw):
        if not val:
            continue
        z = idx // stride_z
        rem = idx - z * stride_z
        y = rem // nx
        x = rem - y * nx
        is_bound = (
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
        if is_bound:
            pts.append(volume.voxel_to_lps_mm((float(z), float(y), float(x))))
    if len(pts) > max_points:
        step = max(1, len(pts) // max_points)
        pts = pts[::step][:max_points]
    return tuple(pts)


def export_segmentation_to_morphometry_and_validation(
    prediction: SegmentationPrediction,
    volume: CTVolume,
    *,
    research_case_id: str = "SEG_CASE_001",
    annotation_session_id: str = "AI_SEG_S1",
    side: Optional[AnatomicalSide] = None,
    meshes_by_structure: Optional[Mapping[AnatomicalStructure, ExtractedMesh]] = None,
    relative_mesh_refs: Optional[Mapping[AnatomicalStructure, str]] = None,
    verified_landmarks: Optional[AnatomicalLandmarkSet] = None,
    is_synthetic: bool = False,
) -> SegmentationMorphometryHandoff:
    """
    Package CT segmentation results into `MeshGeometry`, `CaseAnnotationBundle`, and
    (when explicit `verified_landmarks` are supplied) `ClinicalMorphometryReport`.
    """
    if not isinstance(prediction, SegmentationPrediction):
        raise CTSegmentationError("prediction must be a SegmentationPrediction instance.")
    if not isinstance(volume, CTVolume):
        raise CTSegmentationError("volume must be a CTVolume instance.")

    case_id = validate_deidentified_research_id(research_case_id, "research_case_id")
    sess_id = validate_deidentified_research_id(annotation_session_id, "annotation_session_id")
    model_meta = prediction.model_metadata
    annotator_code = validate_deidentified_research_id(
        model_meta.adapter_kind.upper()[:32], "annotator_code"
    )

    meshes = meshes_by_structure or {}
    refs = relative_mesh_refs or {}

    def _to_mesh_geom(struct: AnatomicalStructure) -> Optional[MeshGeometry]:
        em = meshes.get(struct)
        if em is None:
            return None
        return MeshGeometry(
            vertices_lps_mm=em.vertices_lps_mm,
            faces=em.faces,
            source_coordinate_system=COORDINATE_SYSTEM,
            source_unit=LENGTH_UNIT,
        )

    def _safe_ref(struct: AnatomicalStructure) -> Optional[str]:
        r = refs.get(struct)
        if r is None:
            return None
        return validate_relative_reference_path(r, f"relative_mesh_refs[{struct.value}]")

    scap_mesh = _to_mesh_geom(AnatomicalStructure.SCAPULA)
    hum_mesh = _to_mesh_geom(AnatomicalStructure.HUMERUS)
    scap_ref = _safe_ref(AnatomicalStructure.SCAPULA)
    hum_ref = _safe_ref(AnatomicalStructure.HUMERUS)

    img_meta = ImageMetadata(
        voxel_spacing_mm=(volume.spacing_mm[2], volume.spacing_mm[1], volume.spacing_mm[0]),
        orientation_direction_cosines=(*volume.row_direction_lps, *volume.col_direction_lps),
        slice_thickness_mm=volume.spacing_mm[0],
        coordinate_system=COORDINATE_SYSTEM,
        coordinate_unit=LENGTH_UNIT,
        unit_verified=True,
        relative_series_ref=(
            validate_relative_reference_path(volume.provenance.relative_source_ref, "relative_source_ref")
            if (volume.provenance and volume.provenance.relative_source_ref)
            else None
        ),
    )

    rois: List[ROIAnnotation] = []
    gl_pts: Optional[Tuple[Vec3, ...]] = None
    hum_pts: Optional[Tuple[Vec3, ...]] = None

    gl_mask = prediction.get_mask(AnatomicalStructure.GLENOID_REGION)
    if gl_mask is not None and gl_mask.count_foreground() > 0:
        gl_pts = _extract_boundary_or_sampled_lps_points(gl_mask, volume)
        if gl_pts:
            rois.append(
                ROIAnnotation(
                    research_case_id=case_id,
                    annotation_id=f"{case_id}_{sess_id}_glenoid_roi",
                    annotator_code=annotator_code,
                    roi_type=ROIType.GLENOID_ARTICULAR_FACE_ROI,
                    coordinate_system=COORDINATE_SYSTEM,
                    coordinate_unit=LENGTH_UNIT,
                    unit_verified=True,
                    points=gl_pts,
                    external_reference_path=scap_ref,
                    image_metadata=img_meta,
                    annotation_method=AnnotationMethod.SEMI_AUTOMATIC,
                    confidence_notes=(
                        f"model={model_meta.model_name}@{model_meta.model_version}; "
                        f"sha256={model_meta.checkpoint_sha256}; non-clinical research output"
                    ),
                    status=AnnotationCompletenessStatus.PRESENT,
                )
            )

    hum_head_mask = prediction.get_mask(AnatomicalStructure.HUMERAL_HEAD)
    if hum_head_mask is not None and hum_head_mask.count_foreground() > 0:
        hum_pts = _extract_boundary_or_sampled_lps_points(hum_head_mask, volume)
        if hum_pts:
            rois.append(
                ROIAnnotation(
                    research_case_id=case_id,
                    annotation_id=f"{case_id}_{sess_id}_humeral_head_roi",
                    annotator_code=annotator_code,
                    roi_type=ROIType.HUMERAL_ARTICULAR_SURFACE_ROI,
                    coordinate_system=COORDINATE_SYSTEM,
                    coordinate_unit=LENGTH_UNIT,
                    unit_verified=True,
                    points=hum_pts,
                    external_reference_path=hum_ref,
                    image_metadata=img_meta,
                    annotation_method=AnnotationMethod.SEMI_AUTOMATIC,
                    confidence_notes=(
                        f"model={model_meta.model_name}@{model_meta.model_version}; "
                        f"sha256={model_meta.checkpoint_sha256}; geometric subregion (NOT cartilage)"
                    ),
                    status=AnnotationCompletenessStatus.PRESENT,
                )
            )

    landmark_records: List[LandmarkAnnotation] = []
    bundle_side = side
    if verified_landmarks is not None:
        if not isinstance(verified_landmarks, AnatomicalLandmarkSet):
            raise CTSegmentationError("verified_landmarks must be an AnatomicalLandmarkSet instance or None.")
        if bundle_side is None:
            bundle_side = verified_landmarks.side
        lm_method = (
            AnnotationMethod.SYNTHETIC_GROUND_TRUTH if is_synthetic else AnnotationMethod.IMPORTED_PROTOCOL
        )
        lm_specs = (
            (LandmarkType.GLENOID_CENTER, getattr(verified_landmarks, "glenoid_center_mm", None)),
            (LandmarkType.GLENOID_SUPERIOR, getattr(verified_landmarks, "glenoid_superior_mm", None)),
            (LandmarkType.GLENOID_INFERIOR, getattr(verified_landmarks, "glenoid_inferior_mm", None)),
            (LandmarkType.TRIGONUM_SCAPULAE, getattr(verified_landmarks, "trigonum_scapulae_mm", None)),
            (LandmarkType.HUMERAL_HEAD_CENTER, getattr(verified_landmarks, "humeral_head_center_mm", None)),
        )
        for lm_type, coords in lm_specs:
            if coords is not None:
                landmark_records.append(
                    LandmarkAnnotation(
                        research_case_id=case_id,
                        annotation_id=f"{case_id}_{sess_id}_{lm_type.value}",
                        annotator_code=annotator_code,
                        landmark_type=lm_type,
                        coordinates=coords,
                        coordinate_system=COORDINATE_SYSTEM,
                        coordinate_unit=LENGTH_UNIT,
                        unit_verified=True,
                        image_metadata=img_meta,
                        annotation_method=lm_method,
                        confidence_notes="Explicitly provided verified landmarks (not fabricated from segmentation mask).",
                        status=AnnotationCompletenessStatus.PRESENT,
                    )
                )

    bundle = CaseAnnotationBundle(
        research_case_id=case_id,
        annotator_code=annotator_code,
        annotation_session_id=sess_id,
        side=bundle_side,
        landmarks=tuple(landmark_records),
        rois=tuple(rois),
        image_metadata=img_meta,
        is_synthetic=is_synthetic,
    )

    morph_report: Optional[ClinicalMorphometryReport] = None
    compat: Optional[MorphometryCompatibilityResult] = None
    notes: List[str] = [
        f"Segmentation model: {model_meta.model_name} ({model_meta.model_version}), sha256={model_meta.checkpoint_sha256}.",
        "Research-only handoff: NOT clinically validated.",
    ]

    if verified_landmarks is not None:
        if not isinstance(verified_landmarks, AnatomicalLandmarkSet):
            raise CTSegmentationError("verified_landmarks must be an AnatomicalLandmarkSet instance or None.")
        humerus_full_pts: Optional[Tuple[Vec3, ...]] = None
        if hum_pts is None:
            hum_bone = prediction.get_mask(AnatomicalStructure.HUMERUS)
            if hum_bone is not None and hum_bone.count_foreground() > 0:
                humerus_full_pts = _extract_boundary_or_sampled_lps_points(hum_bone, volume)

        morph_report = ShoulderMorphometryBridge.evaluate(
            landmarks=verified_landmarks,
            coordinate_system=COORDINATE_SYSTEM,
            coordinate_unit=LENGTH_UNIT,
            unit_verified=True,
            glenoid_surface_points=gl_pts,
            humeral_head_points=hum_pts,
            humerus_full_points=humerus_full_pts,
        )
        compat = verify_report_compatibility(bundle, morph_report)
    else:
        notes.append(
            "No explicit verified AnatomicalLandmarkSet supplied; ShoulderMorphometryBridge.evaluate was not invoked and no landmarks were fabricated."
        )

    return SegmentationMorphometryHandoff(
        research_case_id=case_id,
        coordinate_system=COORDINATE_SYSTEM,
        length_unit=LENGTH_UNIT,
        clinically_validated=False,
        model_provenance=model_meta.to_dict(),
        scapula_mesh=scap_mesh,
        humerus_mesh=hum_mesh,
        scapula_mesh_ref=scap_ref,
        humerus_mesh_ref=hum_ref,
        glenoid_roi_points_lps_mm=gl_pts,
        humeral_head_roi_points_lps_mm=hum_pts,
        validation_bundle=bundle,
        clinical_morphometry_report=morph_report,
        compatibility_check=compat,
        notes=tuple(notes),
    )
