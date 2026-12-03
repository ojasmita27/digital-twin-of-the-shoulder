"""
Classical Hounsfield Unit threshold + 3D connected-component baseline segmentation adapter.

Zero heavy dependencies (pure Python 3.11 stdlib); runs locally in low memory on Windows 6 GB RAM.
Produces disjoint bone masks and explicitly labeled geometric articular subregions.
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Dict, Optional, Sequence, Tuple

from .model_interface import (
    AnatomicalStructure,
    ModelMetadata,
    RepresentationKind,
    SegmentationModelAdapter,
    SegmentationPrediction,
    StructureMaskRecord,
    StructureStatus,
)
from .postprocessing import (
    derive_glenoid_and_humeral_subregions,
    fill_interior_holes_3d,
    filter_small_components,
    separate_scapula_and_humerus,
)
from .preprocessing import ExecutionProfile, PreprocessedCTVolume
from .volume_io import CTSegmentationError, CompactMask3D


@dataclass(frozen=True)
class ClassicalBaselineConfig:
    """Configurable parameters for classical HU threshold + connected-component baseline."""

    bone_hu_threshold: int = 300
    upper_hu_threshold: Optional[int] = 3071
    min_component_voxels: int = 20
    fill_small_holes: bool = True
    min_ap_separation_mm: float = 5.0
    target_structures: Tuple[AnatomicalStructure, ...] = (
        AnatomicalStructure.SCAPULA,
        AnatomicalStructure.HUMERUS,
        AnatomicalStructure.GLENOID_REGION,
        AnatomicalStructure.HUMERAL_HEAD,
        AnatomicalStructure.CLAVICLE,
    )

    def __post_init__(self) -> None:
        if isinstance(self.bone_hu_threshold, bool) or not isinstance(self.bone_hu_threshold, int):
            raise CTSegmentationError("bone_hu_threshold must be an integer HU value.")
        if self.upper_hu_threshold is not None and (
            isinstance(self.upper_hu_threshold, bool) or self.upper_hu_threshold <= self.bone_hu_threshold
        ):
            raise CTSegmentationError("upper_hu_threshold must be > bone_hu_threshold.")
        if isinstance(self.min_component_voxels, bool) or self.min_component_voxels < 1:
            raise CTSegmentationError("min_component_voxels must be >= 1.")


class ClassicalThresholdSegmentationAdapter(SegmentationModelAdapter):
    """Dependency-free baseline combining HU bone thresholding, CC analysis, and LPS separation."""

    adapter_name: str = "classical_hu_cc_baseline"

    def __init__(self, config: Optional[ClassicalBaselineConfig] = None) -> None:
        self.config = config if config is not None else ClassicalBaselineConfig()

    def is_available(self) -> Tuple[bool, Optional[str]]:
        return True, None

    def build_metadata(self) -> ModelMetadata:
        return ModelMetadata(
            model_name="ClassicalHUThresholdCC",
            adapter_kind=self.adapter_name,
            model_version="1.0.0-baseline",
            license_id="ShoulderTwin-Research-Internal",
            commercial_use_permitted=True,
            checkpoint_path=None,
            checkpoint_sha256="none_algorithmic",
            execution_profile=ExecutionProfile.LOCAL,
            config_dict={
                "bone_hu_threshold": self.config.bone_hu_threshold,
                "upper_hu_threshold": self.config.upper_hu_threshold,
                "min_component_voxels": self.config.min_component_voxels,
                "fill_small_holes": self.config.fill_small_holes,
                "min_ap_separation_mm": self.config.min_ap_separation_mm,
            },
            notes=(
                "Classical intensity threshold baseline; sensitive to osteopenia, severe OA joint-space loss, and metal artifact.",
            ),
        )

    def segment(
        self,
        preprocessed: PreprocessedCTVolume,
        *,
        target_structures: Optional[Sequence[AnatomicalStructure]] = None,
    ) -> SegmentationPrediction:
        if not isinstance(preprocessed, PreprocessedCTVolume):
            raise CTSegmentationError("preprocessed must be a PreprocessedCTVolume instance.")

        t0 = time.perf_counter()
        vol = preprocessed.volume
        targets = tuple(target_structures) if target_structures is not None else self.config.target_structures
        sp = vol.spacing_mm
        vox_vol = sp[0] * sp[1] * sp[2]
        lo = self.config.bone_hu_threshold
        hi = self.config.upper_hu_threshold if self.config.upper_hu_threshold is not None else 32767

        raw_hu = vol.data.raw_array
        fg_bytes = bytearray(len(raw_hu))
        for i, hu in enumerate(raw_hu):
            if lo <= hu <= hi:
                fg_bytes[i] = 1
        fg_mask = CompactMask3D(vol.shape, fg_bytes)
        fg_mask, _ = filter_small_components(fg_mask, min_voxels=self.config.min_component_voxels)
        if self.config.fill_small_holes and fg_mask.count_foreground() > 0:
            fg_mask, _ = fill_interior_holes_3d(fg_mask)

        scap_mask, hum_mask, sep_meta = separate_scapula_and_humerus(
            fg_mask,
            vol,
            min_component_voxels=self.config.min_component_voxels,
            min_ap_separation_mm=self.config.min_ap_separation_mm,
        )

        # Build any 3rd/remaining bone components as surrounding_structures cleanly
        used_fg = bytearray(vol.data.size)
        if scap_mask is not None:
            for i, v in enumerate(scap_mask.raw_bytes):
                if v:
                    used_fg[i] = 1
        if hum_mask is not None:
            for i, v in enumerate(hum_mask.raw_bytes):
                if v:
                    used_fg[i] = 1

        rem_bytes = bytearray(
            1 if (fg_mask.raw_bytes[i] and not used_fg[i]) else 0 for i in range(vol.data.size)
        )
        rem_mask = CompactMask3D(vol.shape, rem_bytes)
        rem_cnt = rem_mask.count_foreground()

        gl_roi, hum_head, sub_err = derive_glenoid_and_humeral_subregions(scap_mask, hum_mask, vol)

        records: Dict[AnatomicalStructure, StructureMaskRecord] = {}
        warnings: list[str] = []
        if sep_meta.get("manual_review_required"):
            warnings.append(str(sep_meta.get("notes", "Manual separation review recommended.")))

        sep_status = (
            StructureStatus.ESTIMATED_WITH_ASSUMPTIONS
            if sep_meta.get("manual_review_required")
            else StructureStatus.COMPUTED
        )

        if AnatomicalStructure.SCAPULA in targets:
            if scap_mask is not None and scap_mask.count_foreground() > 0:
                cnt = scap_mask.count_foreground()
                records[AnatomicalStructure.SCAPULA] = StructureMaskRecord(
                    structure=AnatomicalStructure.SCAPULA,
                    status=sep_status,
                    representation_kind=RepresentationKind.BINARY_BONE_MASK,
                    mask=scap_mask,
                    voxel_count=cnt,
                    volume_mm3=cnt * vox_vol,
                    assumptions=(f"HU threshold [{lo}, {hi}]; separation={sep_meta.get('method')}.",),
                )
            else:
                records[AnatomicalStructure.SCAPULA] = StructureMaskRecord(
                    structure=AnatomicalStructure.SCAPULA,
                    status=StructureStatus.NOT_COMPUTABLE,
                    representation_kind=RepresentationKind.NOT_AVAILABLE,
                    mask=None,
                    voxel_count=0,
                    volume_mm3=0.0,
                    failure_reason=str(sep_meta.get("notes", "Scapula could not be isolated.")),
                )

        if AnatomicalStructure.HUMERUS in targets:
            if hum_mask is not None and hum_mask.count_foreground() > 0:
                cnt = hum_mask.count_foreground()
                records[AnatomicalStructure.HUMERUS] = StructureMaskRecord(
                    structure=AnatomicalStructure.HUMERUS,
                    status=sep_status,
                    representation_kind=RepresentationKind.BINARY_BONE_MASK,
                    mask=hum_mask,
                    voxel_count=cnt,
                    volume_mm3=cnt * vox_vol,
                    assumptions=(f"HU threshold [{lo}, {hi}]; separation={sep_meta.get('method')}.",),
                )
            else:
                records[AnatomicalStructure.HUMERUS] = StructureMaskRecord(
                    structure=AnatomicalStructure.HUMERUS,
                    status=StructureStatus.NOT_COMPUTABLE,
                    representation_kind=RepresentationKind.NOT_AVAILABLE,
                    mask=None,
                    voxel_count=0,
                    volume_mm3=0.0,
                    failure_reason=str(sep_meta.get("notes", "Humerus could not be isolated.")),
                )

        if AnatomicalStructure.GLENOID_REGION in targets:
            if gl_roi is not None and gl_roi.count_foreground() > 0:
                cnt = gl_roi.count_foreground()
                records[AnatomicalStructure.GLENOID_REGION] = StructureMaskRecord(
                    structure=AnatomicalStructure.GLENOID_REGION,
                    status=StructureStatus.ESTIMATED_WITH_ASSUMPTIONS,
                    representation_kind=RepresentationKind.GEOMETRIC_SUBREGION_MASK,
                    mask=gl_roi,
                    voxel_count=cnt,
                    volume_mm3=cnt * vox_vol,
                    assumptions=(
                        "Derived as glenoid-facing lateral scapular subregion (NOT cartilage segmentation).",
                    ),
                )
            else:
                records[AnatomicalStructure.GLENOID_REGION] = StructureMaskRecord(
                    structure=AnatomicalStructure.GLENOID_REGION,
                    status=StructureStatus.NOT_COMPUTABLE,
                    representation_kind=RepresentationKind.NOT_AVAILABLE,
                    mask=None,
                    voxel_count=0,
                    volume_mm3=0.0,
                    failure_reason=sub_err or "Insufficient scapula/humerus masks to isolate glenoid subregion.",
                )

        if AnatomicalStructure.HUMERAL_HEAD in targets:
            if hum_head is not None and hum_head.count_foreground() > 0:
                cnt = hum_head.count_foreground()
                records[AnatomicalStructure.HUMERAL_HEAD] = StructureMaskRecord(
                    structure=AnatomicalStructure.HUMERAL_HEAD,
                    status=StructureStatus.ESTIMATED_WITH_ASSUMPTIONS,
                    representation_kind=RepresentationKind.GEOMETRIC_SUBREGION_MASK,
                    mask=hum_head,
                    voxel_count=cnt,
                    volume_mm3=cnt * vox_vol,
                    assumptions=(
                        "Derived as proximal glenoid-facing humeral subregion without anatomical neck boundary segmentation.",
                    ),
                )
            else:
                records[AnatomicalStructure.HUMERAL_HEAD] = StructureMaskRecord(
                    structure=AnatomicalStructure.HUMERAL_HEAD,
                    status=StructureStatus.NOT_COMPUTABLE,
                    representation_kind=RepresentationKind.NOT_AVAILABLE,
                    mask=None,
                    voxel_count=0,
                    volume_mm3=0.0,
                    failure_reason=sub_err or "Insufficient humerus/scapula masks to isolate humeral head subregion.",
                )

        if AnatomicalStructure.CLAVICLE in targets:
            # Classical HU+CC baseline does not reliably distinguish clavicle from ribs/acromion without an anatomical atlas
            records[AnatomicalStructure.CLAVICLE] = StructureMaskRecord(
                structure=AnatomicalStructure.CLAVICLE,
                status=StructureStatus.NOT_AVAILABLE,
                representation_kind=RepresentationKind.NOT_AVAILABLE,
                mask=None,
                voxel_count=0,
                volume_mm3=0.0,
                assumptions=(
                    "Classical HU+CC baseline cannot reliably disambiguate clavicle from acromion/ribs without trained anatomical labeling.",
                ),
                failure_reason="Requires pretrained multi-label model (e.g., TotalSegmentator 'total' task clavicula labels).",
            )

        if AnatomicalStructure.SURROUNDING_STRUCTURES in targets:
            if rem_cnt > 0:
                records[AnatomicalStructure.SURROUNDING_STRUCTURES] = StructureMaskRecord(
                    structure=AnatomicalStructure.SURROUNDING_STRUCTURES,
                    status=StructureStatus.ESTIMATED_WITH_ASSUMPTIONS,
                    representation_kind=RepresentationKind.BINARY_BONE_MASK,
                    mask=rem_mask,
                    voxel_count=rem_cnt,
                    volume_mm3=rem_cnt * vox_vol,
                    assumptions=("Residual foreground bone components excluding primary scapula and humerus.",),
                )
            else:
                records[AnatomicalStructure.SURROUNDING_STRUCTURES] = StructureMaskRecord(
                    structure=AnatomicalStructure.SURROUNDING_STRUCTURES,
                    status=StructureStatus.NOT_AVAILABLE,
                    representation_kind=RepresentationKind.NOT_AVAILABLE,
                    mask=None,
                    voxel_count=0,
                    volume_mm3=0.0,
                    failure_reason="No residual high-HU surrounding bone components detected.",
                )

        elapsed = time.perf_counter() - t0
        return SegmentationPrediction(
            volume_shape=vol.shape,
            spacing_mm=vol.spacing_mm,
            origin_lps_mm=vol.origin_lps_mm,
            row_direction_lps=vol.row_direction_lps,
            col_direction_lps=vol.col_direction_lps,
            normal_direction_lps=vol.normal_direction_lps,
            structures=records,
            model_metadata=self.build_metadata(),
            device_used="cpu",
            runtime_seconds=elapsed,
            warnings=tuple(warnings),
        )
