"""
P4 Research Inference Adapter integrating trained checkpoints cleanly with P2 and P3.

Invariants enforced:
- Subclasses P2 `SegmentationModelAdapter` and outputs `SegmentationPrediction` in DICOM_LPS mm.
- Verifies checkpoint SHA-256 + `ModelProvenanceManifest` compatibility before loading weights.
- Embeds model name, version, checkpoint SHA-256, training dataset version, provenance,
  and preprocessing configuration inside every prediction record.
- Never falls back silently to synthetic masks or classical heuristics when dependencies or
  checkpoints are missing (`is_available()` -> False, `segment()` -> `OptionalDependencyError`
  or `CTSegmentationError`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import importlib.util
import time
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from research.ct_segmentation import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    AnatomicalStructure,
    CTSegmentationError,
    CompactMask3D,
    DevicePreference,
    ExecutionProfile,
    ModelMetadata,
    OptionalDependencyError,
    PostprocessConfig,
    PreprocessConfig,
    PreprocessedCTVolume,
    RepresentationKind,
    SegmentationModelAdapter,
    SegmentationPrediction,
    StructureMaskRecord,
    StructureStatus,
)
from research.segmentation_benchmark import RegisteredSegmentationMethod

from .checkpoint_manager import (
    ModelProvenanceManifest,
    load_model_provenance_manifest,
    verify_checkpoint_integrity,
)
from .training_config import TrainingFramework


_SEMANTIC_NAME_TO_STRUCTURE: Dict[str, AnatomicalStructure] = {
    "scapula": AnatomicalStructure.SCAPULA,
    "humerus": AnatomicalStructure.HUMERUS,
    "clavicle": AnatomicalStructure.CLAVICLE,
}


@dataclass(frozen=True)
class TrainedShoulderModelConfig:
    """Configuration binding a verified trained P4 checkpoint and its provenance manifest."""

    checkpoint_path: str
    provenance_manifest_path: str
    expected_checkpoint_sha256: str
    deterministic_inference: bool = True
    sw_batch_size: int = 1
    sw_overlap: float = 0.25
    device: DevicePreference = DevicePreference.AUTO
    use_amp: bool = True
    require_same_coordinate_system: bool = True

    def __post_init__(self) -> None:
        if not self.checkpoint_path or not self.provenance_manifest_path:
            raise CTSegmentationError("checkpoint_path and provenance_manifest_path must be non-empty.")
        if not self.expected_checkpoint_sha256 or len(self.expected_checkpoint_sha256) != 64:
            raise CTSegmentationError("expected_checkpoint_sha256 must be a valid 64-character SHA-256 digest.")
        if not (0.0 <= self.sw_overlap < 1.0):
            raise CTSegmentationError("sw_overlap must lie in [0.0, 1.0).")


def load_verified_model_manifest(cfg: TrainedShoulderModelConfig) -> ModelProvenanceManifest:
    """Load `ModelProvenanceManifest` and verify checkpoint file SHA-256 + schema fail-closed."""
    manifest = load_model_provenance_manifest(cfg.provenance_manifest_path)
    verify_checkpoint_integrity(
        cfg.checkpoint_path,
        expected_sha256=cfg.expected_checkpoint_sha256,
        manifest=manifest,
        expected_framework=TrainingFramework(manifest.framework),
    )
    return manifest


def build_prediction_from_label_masks(
    *,
    preprocessed: PreprocessedCTVolume,
    masks_by_structure: Mapping[AnatomicalStructure, CompactMask3D],
    model_metadata: ModelMetadata,
    device_used: str,
    runtime_seconds: float,
    warnings: Tuple[str, ...] = (),
) -> SegmentationPrediction:
    """
    Construct a geometry-validated P2 `SegmentationPrediction` from extracted binary masks
    matching `preprocessed.volume` in canonical DICOM_LPS mm.
    """
    vol = preprocessed.volume
    if vol.coordinate_system != COORDINATE_SYSTEM or vol.length_unit != LENGTH_UNIT:
        raise CTSegmentationError("Input PreprocessedCTVolume must use DICOM_LPS and mm units.")

    vv_mm3 = vol.spacing_mm[0] * vol.spacing_mm[1] * vol.spacing_mm[2]
    records: Dict[AnatomicalStructure, StructureMaskRecord] = {}
    for st in (AnatomicalStructure.SCAPULA, AnatomicalStructure.HUMERUS, AnatomicalStructure.CLAVICLE):
        mk = masks_by_structure.get(st)
        if mk is None:
            records[st] = StructureMaskRecord(
                structure=st,
                status=StructureStatus.NOT_AVAILABLE,
                representation_kind=RepresentationKind.NOT_AVAILABLE,
                mask=None,
                voxel_count=0,
                volume_mm3=0.0,
                failure_reason="Structure not produced by model class map or unavailable.",
            )
            continue
        if mk.shape != vol.shape:
            raise CTSegmentationError(
                f"Predicted mask for {st.value} has shape {mk.shape} != volume shape {vol.shape}."
            )
        cnt = mk.count_foreground()
        records[st] = StructureMaskRecord(
            structure=st,
            status=StructureStatus.COMPUTED if cnt > 0 else StructureStatus.NOT_COMPUTABLE,
            representation_kind=(
                RepresentationKind.BINARY_BONE_MASK if cnt > 0 else RepresentationKind.NOT_AVAILABLE
            ),
            mask=(mk if cnt > 0 else None),
            voxel_count=cnt,
            volume_mm3=cnt * vv_mm3,
            assumptions=(
                f"Trained model dataset_version={model_metadata.config_dict.get('dataset_version', 'unknown')}",
                f"dataset_provenance={model_metadata.config_dict.get('dataset_provenance', 'unknown')}",
            ),
            failure_reason=("Empty foreground prediction for structure." if cnt == 0 else None),
        )

    return SegmentationPrediction(
        volume_shape=vol.shape,
        spacing_mm=vol.spacing_mm,
        origin_lps_mm=vol.origin_lps_mm,
        row_direction_lps=vol.row_direction_lps,
        col_direction_lps=vol.col_direction_lps,
        normal_direction_lps=vol.normal_direction_lps,
        structures=records,
        model_metadata=model_metadata,
        device_used=device_used,
        runtime_seconds=runtime_seconds,
        coordinate_system=vol.coordinate_system,
        length_unit=vol.length_unit,
        warnings=warnings,
    )


class ShoulderAIInferenceAdapter(SegmentationModelAdapter):
    """
    Research-only P2/P3 segmentation adapter wrapping a verified trained P4 MONAI checkpoint.
    Fail-closed on unverified checkpoints, coordinate mismatch, or absent GPU/torch deps.
    """

    adapter_name: str = "shoulder_p4_trained_monai"

    def __init__(self, config: TrainedShoulderModelConfig) -> None:
        self.config = config
        self._manifest: Optional[ModelProvenanceManifest] = None

    def load_verified_manifest(self) -> ModelProvenanceManifest:
        if self._manifest is None:
            self._manifest = load_verified_model_manifest(self.config)
        return self._manifest

    def is_available(self) -> Tuple[bool, Optional[str]]:
        missing = [pkg for pkg in ("torch", "monai", "numpy") if importlib.util.find_spec(pkg) is None]
        if missing:
            return (
                False,
                f"Missing runtime inference dependencies {missing}; P4 trained weights require PyTorch + MONAI.",
            )
        try:
            self.load_verified_manifest()
        except Exception as exc:
            return False, f"Checkpoint/manifest verification failed: {exc}"
        return True, None

    def build_metadata(self) -> ModelMetadata:
        manifest = self.load_verified_manifest()
        return ModelMetadata(
            model_name=manifest.model_name,
            adapter_kind=self.adapter_name,
            model_version=manifest.model_version,
            license_id=manifest.license_id,
            commercial_use_permitted=manifest.commercial_use_permitted,
            checkpoint_path=self.config.checkpoint_path,
            checkpoint_sha256=manifest.checkpoint_sha256,
            execution_profile=ExecutionProfile.GPU_RESEARCH,
            config_dict={
                "framework": manifest.framework,
                "architecture_name": manifest.architecture_name,
                "dataset_key": manifest.dataset_key,
                "dataset_version": manifest.dataset_version,
                "dataset_provenance": manifest.dataset_provenance,
                "training_config_sha256": manifest.training_config_sha256,
                "split_manifest_sha256": manifest.split_manifest_sha256,
                "preprocessing_config": manifest.preprocessing_config,
                "class_label_map": {str(k): v for k, v in manifest.class_label_map.items()},
                "deterministic_inference": self.config.deterministic_inference,
                "is_smoke_test_only": manifest.is_smoke_test_only,
                "clinically_validated": False,
            },
            notes=(
                "Research-only trained model; NOT clinically validated.",
                "Checkpoint SHA-256 and provenance manifest verified before metadata export.",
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
        vol = preprocessed.volume
        if vol.coordinate_system != COORDINATE_SYSTEM or vol.length_unit != LENGTH_UNIT:
            raise CTSegmentationError(
                f"Fail-closed geometry guard: expected {COORDINATE_SYSTEM}/{LENGTH_UNIT}, "
                f"got {vol.coordinate_system}/{vol.length_unit}."
            )
        if any(s <= 0.0 for s in vol.spacing_mm):
            raise CTSegmentationError(f"Invalid CTVolume spacing_mm={vol.spacing_mm}.")

        avail, reason = self.is_available()
        if not avail:
            if "Missing runtime inference dependencies" in (reason or ""):
                raise OptionalDependencyError(reason or "Missing inference dependencies.")
            raise CTSegmentationError(reason or "Checkpoint verification failed.")

        import numpy as np
        import torch
        from monai.inferers import sliding_window_inference
        from monai.networks.nets import SegResNet, UNet

        t0 = time.perf_counter()
        manifest = self.load_verified_manifest()
        if self.config.deterministic_inference:
            torch.backends.cudnn.deterministic = True
            torch.backends.cudnn.benchmark = False

        if self.config.device == DevicePreference.CPU:
            device = torch.device("cpu")
        elif self.config.device == DevicePreference.CUDA:
            device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        else:
            device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

        num_classes = len(manifest.class_label_map)
        if manifest.architecture_name == "SegResNet":
            model = SegResNet(
                spatial_dims=3,
                init_filters=16 if manifest.is_smoke_test_only else 32,
                in_channels=1,
                out_channels=num_classes,
                blocks_down=(1, 2, 2, 4),
                blocks_up=(1, 1, 1),
            )
        elif manifest.architecture_name == "UNet":
            model = UNet(
                spatial_dims=3,
                in_channels=1,
                out_channels=num_classes,
                channels=(16, 32, 64, 128) if manifest.is_smoke_test_only else (32, 64, 128, 256, 320),
                strides=(2, 2, 2) if manifest.is_smoke_test_only else (2, 2, 2, 2),
                num_res_units=2,
            )
        else:
            raise CTSegmentationError(f"Unsupported architecture_name={manifest.architecture_name!r} in manifest.")

        ckpt = torch.load(self.config.checkpoint_path, map_location=device)
        sd = ckpt.get("model_state_dict", ckpt) if isinstance(ckpt, dict) else ckpt
        model.load_state_dict(sd, strict=True)
        model.to(device)
        model.eval()

        clip_min = float(manifest.preprocessing_config.get("clip_min_hu", -200.0))
        clip_max = float(manifest.preprocessing_config.get("clip_max_hu", 1500.0))
        roi_zyx = tuple(int(v) for v in manifest.preprocessing_config.get("patch_size_zyx", [96, 96, 96]))

        hu_arr = vol.data.to_numpy().astype(np.float32)
        hu_arr = np.clip(hu_arr, clip_min, clip_max)
        hu_arr = (hu_arr - clip_min) / (clip_max - clip_min)
        tensor = torch.from_numpy(hu_arr)[None, None, ...].to(device)

        with torch.no_grad():
            with torch.cuda.amp.autocast(enabled=(self.config.use_amp and device.type == "cuda")):
                logits = sliding_window_inference(
                    tensor,
                    roi_size=roi_zyx,
                    sw_batch_size=self.config.sw_batch_size,
                    predictor=model,
                    overlap=self.config.sw_overlap,
                )
            pred_labels = torch.argmax(logits, dim=1)[0].detach().cpu().numpy().astype(np.uint8)

        masks_by_st: Dict[AnatomicalStructure, CompactMask3D] = {}
        wanted = set(target_structures) if target_structures is not None else None
        for cls_idx, cls_name in manifest.class_label_map.items():
            if cls_idx == 0:
                continue
            st = _SEMANTIC_NAME_TO_STRUCTURE.get(cls_name)
            if st is None:
                continue
            if wanted is not None and st not in wanted:
                continue
            bin_bytes = bytearray((pred_labels == cls_idx).astype(np.uint8).tobytes())
            masks_by_st[st] = CompactMask3D(vol.shape, bin_bytes)

        meta = self.build_metadata()
        warnings = (
            ("Model trained on smoke-test schedule only; NOT a converged segmentation model.",)
            if manifest.is_smoke_test_only
            else ()
        )
        return build_prediction_from_label_masks(
            preprocessed=preprocessed,
            masks_by_structure=masks_by_st,
            model_metadata=meta,
            device_used=str(device),
            runtime_seconds=time.perf_counter() - t0,
            warnings=warnings,
        )


def register_p4_model_for_benchmark(
    adapter: SegmentationModelAdapter,
    *,
    method_key: str = "p4_shoulder_monai_segresnet",
    preprocess_config: Optional[PreprocessConfig] = None,
    postprocess_config: Optional[PostprocessConfig] = None,
    device_requested: str = "auto",
) -> RegisteredSegmentationMethod:
    """Create a P3 `RegisteredSegmentationMethod` wrapping a P4 trained inference adapter."""
    return RegisteredSegmentationMethod(
        method_key=method_key,
        adapter=adapter,
        preprocess_config=(preprocess_config if preprocess_config is not None else PreprocessConfig()),
        postprocess_config=(postprocess_config if postprocess_config is not None else PostprocessConfig()),
        device_requested=device_requested,
    )
