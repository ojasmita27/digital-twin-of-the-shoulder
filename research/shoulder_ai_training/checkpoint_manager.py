"""
Checkpoint verification, provenance manifests, and validation-only model selection tracker.

Enforces:
- Mandatory SHA-256 verification on checkpoint load (fail-closed on hash mismatch or missing file).
- Strict separation so held-out test metrics can NEVER trigger checkpoint saving or early stopping.
- Full model provenance manifest linking checkpoint -> training config -> dataset version -> environment.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from typing import Any, Dict, Optional, Tuple

from research.ct_segmentation import compute_file_sha256

from .training_config import ShoulderTrainingConfig, TrainingFramework


class CheckpointSecurityError(ValueError):
    """Raised when checkpoint hash, schema, class map, or config verification fails."""


@dataclass(frozen=True)
class ModelProvenanceManifest:
    """Immutable provenance record accompanying any trained P4 model checkpoint."""

    model_name: str
    model_version: str
    framework: str
    architecture_name: str
    checkpoint_filename: str
    checkpoint_sha256: str
    dataset_key: str
    dataset_version: str
    dataset_provenance: str
    split_manifest_sha256: str
    coordinate_system: str
    length_unit: str
    class_label_map: Dict[int, str]
    preprocessing_config: Dict[str, Any]
    training_config_sha256: str
    best_val_epoch: int
    best_val_mean_dice: float
    is_smoke_test_only: bool
    license_id: str
    commercial_use_permitted: Optional[bool]
    runtime_environment: Dict[str, Any]
    clinically_validated: bool = False

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["class_label_map"] = {str(k): v for k, v in self.class_label_map.items()}
        return d

    @classmethod
    def from_dict(cls, raw: MappingLike) -> "ModelProvenanceManifest":
        cmap = {int(k): str(v) for k, v in raw["class_label_map"].items()}
        return cls(
            model_name=str(raw["model_name"]),
            model_version=str(raw["model_version"]),
            framework=str(raw["framework"]),
            architecture_name=str(raw["architecture_name"]),
            checkpoint_filename=str(raw["checkpoint_filename"]),
            checkpoint_sha256=str(raw["checkpoint_sha256"]),
            dataset_key=str(raw["dataset_key"]),
            dataset_version=str(raw["dataset_version"]),
            dataset_provenance=str(raw["dataset_provenance"]),
            split_manifest_sha256=str(raw["split_manifest_sha256"]),
            coordinate_system=str(raw["coordinate_system"]),
            length_unit=str(raw["length_unit"]),
            class_label_map=cmap,
            preprocessing_config=dict(raw["preprocessing_config"]),
            training_config_sha256=str(raw["training_config_sha256"]),
            best_val_epoch=int(raw["best_val_epoch"]),
            best_val_mean_dice=float(raw["best_val_mean_dice"]),
            is_smoke_test_only=bool(raw["is_smoke_test_only"]),
            license_id=str(raw["license_id"]),
            commercial_use_permitted=raw.get("commercial_use_permitted"),
            runtime_environment=dict(raw.get("runtime_environment", {})),
            clinically_validated=bool(raw.get("clinically_validated", False)),
        )


MappingLike = Dict[str, Any]


def compute_config_sha256(config: ShoulderTrainingConfig) -> str:
    payload = json.dumps(config.to_dict(), sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def verify_checkpoint_integrity(
    checkpoint_path: str,
    *,
    expected_sha256: str,
    manifest: Optional[ModelProvenanceManifest] = None,
    expected_framework: Optional[TrainingFramework] = None,
    expected_class_map: Optional[Dict[int, str]] = None,
) -> str:
    """Verify local checkpoint existence, SHA-256 digest, and optional architecture/class schema."""
    if not expected_sha256 or len(expected_sha256.strip()) != 64:
        raise CheckpointSecurityError("expected_sha256 must be a valid 64-char hex digest.")
    if not os.path.isfile(checkpoint_path):
        raise CheckpointSecurityError(f"Checkpoint file does not exist: {checkpoint_path!r}")
    actual = compute_file_sha256(checkpoint_path)
    if actual.lower() != expected_sha256.lower():
        raise CheckpointSecurityError(
            f"Checkpoint SHA-256 mismatch for {checkpoint_path!r}: expected {expected_sha256}, got {actual}."
        )
    if manifest is not None:
        if manifest.checkpoint_sha256.lower() != actual.lower():
            raise CheckpointSecurityError("Checkpoint digest disagrees with ModelProvenanceManifest.")
        if manifest.coordinate_system != "DICOM_LPS" or manifest.length_unit != "mm":
            raise CheckpointSecurityError("Checkpoint manifest coordinate convention is not DICOM_LPS/mm.")
        if expected_framework is not None and manifest.framework != expected_framework.value:
            raise CheckpointSecurityError(
                f"Framework mismatch: expected {expected_framework.value}, got {manifest.framework}."
            )
        if expected_class_map is not None and manifest.class_label_map != expected_class_map:
            raise CheckpointSecurityError(
                f"Class label map mismatch: expected {expected_class_map}, got {manifest.class_label_map}."
            )
    return actual


def write_model_provenance_manifest(
    manifest: ModelProvenanceManifest,
    output_path: str,
    *,
    overwrite: bool = False,
) -> str:
    if os.path.exists(output_path) and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing model provenance manifest: {output_path!r}")
    parent = os.path.dirname(os.path.abspath(output_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(manifest.to_dict(), f, indent=2, sort_keys=True)
    return output_path


def load_model_provenance_manifest(manifest_path: str) -> ModelProvenanceManifest:
    if not os.path.isfile(manifest_path):
        raise CheckpointSecurityError(f"Model provenance manifest not found: {manifest_path!r}")
    with open(manifest_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    return ModelProvenanceManifest.from_dict(raw)


class ValidationCheckpointTracker:
    """
    Tracks best validation Dice and early stopping exclusively from `SplitName.VAL` metrics.
    Explicitly rejects metric updates tagged from `test`.
    """

    def __init__(self, patience_evals: int) -> None:
        if patience_evals < 1:
            raise CheckpointSecurityError("patience_evals must be >= 1.")
        self.patience_evals = patience_evals
        self.best_epoch: int = -1
        self.best_val_dice: float = -1.0
        self.evals_without_improvement: int = 0

    def update(self, *, epoch: int, val_mean_dice: float, split_source: str = "val") -> Tuple[bool, bool]:
        """Return (is_new_best, should_early_stop)."""
        if split_source.strip().lower() != "val":
            raise CheckpointSecurityError(
                f"Checkpoint selection MUST use validation metrics only (received split_source='{split_source}')."
            )
        is_best = val_mean_dice > self.best_val_dice + 1e-6
        if is_best:
            self.best_val_dice = float(val_mean_dice)
            self.best_epoch = int(epoch)
            self.evals_without_improvement = 0
        else:
            self.evals_without_improvement += 1
        should_stop = self.evals_without_improvement >= self.patience_evals
        return is_best, should_stop
