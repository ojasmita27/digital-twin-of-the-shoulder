"""
Executable MONAI 3D SegResNet / UNet GPU training & resume loop.

Raises `OptionalDependencyError` cleanly in CPU-only stdlib environments without
fabricating weights or metrics. Designed for resumable execution within Kaggle GPU limits.
"""

from __future__ import annotations

import importlib.util
import os
import random
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from research.ct_segmentation import OptionalDependencyError, compute_file_sha256

from .augmentation import build_monai_train_and_val_transforms
from .checkpoint_manager import (
    ModelProvenanceManifest,
    ValidationCheckpointTracker,
    compute_config_sha256,
    verify_checkpoint_integrity,
    write_model_provenance_manifest,
)
from .data_splitting import SplitManifest, SplitName, assert_no_patient_split_leakage
from .dataset_manifest import DatasetManifest, IngestedScanRecord
from .training_config import ShoulderTrainingConfig, TrainingConfigError, TrainingFramework
from .training_metrics import EpochMetricRecord, TrainingHistory, capture_runtime_environment


def _require_gpu_training_deps() -> None:
    missing = [pkg for pkg in ("torch", "monai", "nibabel", "numpy") if importlib.util.find_spec(pkg) is None]
    if missing:
        raise OptionalDependencyError(
            f"GPU model training requires optional packages {missing}; run on Kaggle GPU with environment_lock.txt."
        )


def _set_deterministic_seed(seed: int, deterministic_cudnn: bool) -> None:
    import numpy as np
    import torch

    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)
    if deterministic_cudnn:
        torch.backends.cudnn.deterministic = True
        torch.backends.cudnn.benchmark = False


def build_monai_network(cfg: ShoulderTrainingConfig) -> Any:
    """Instantiate MONAI 3D `SegResNet` or `UNet` matching `cfg.num_classes`."""
    _require_gpu_training_deps()
    from monai.networks.nets import SegResNet, UNet

    if cfg.framework == TrainingFramework.MONAI_SEGRESNET:
        return SegResNet(
            spatial_dims=3,
            init_filters=16 if cfg.is_smoke_test else 32,
            in_channels=1,
            out_channels=cfg.num_classes,
            blocks_down=(1, 2, 2, 4),
            blocks_up=(1, 1, 1),
            dropout_prob=0.1,
        )
    if cfg.framework == TrainingFramework.MONAI_UNET:
        return UNet(
            spatial_dims=3,
            in_channels=1,
            out_channels=cfg.num_classes,
            channels=(16, 32, 64, 128) if cfg.is_smoke_test else (32, 64, 128, 256, 320),
            strides=(2, 2, 2) if cfg.is_smoke_test else (2, 2, 2, 2),
            num_res_units=2,
        )
    raise TrainingConfigError(f"build_monai_network does not handle framework={cfg.framework.value}")


def execute_monai_training_loop(
    *,
    config: ShoulderTrainingConfig,
    dataset_manifest: DatasetManifest,
    split_manifest: SplitManifest,
    output_dir: str,
    train_items: Sequence[Dict[str, Any]],
    val_items: Sequence[Dict[str, Any]],
    resume_checkpoint_path: Optional[str] = None,
) -> Tuple[TrainingHistory, Optional[ModelProvenanceManifest]]:
    """
    Run deterministic MONAI 3D training strictly using TRAIN and VAL items (never TEST).
    Saves resume checkpoint (`last_checkpoint.pt`), best validation checkpoint (`best_model.pt`),
    `training_history.json`, and `model_provenance.json`.
    """
    _require_gpu_training_deps()
    assert_no_patient_split_leakage(split_manifest)
    if not train_items or not val_items:
        raise TrainingConfigError("Both train_items and val_items must be non-empty.")

    import torch
    from monai.data import DataLoader, CacheDataset, decollate_batch
    from monai.inferers import sliding_window_inference
    from monai.losses import DiceCELoss
    from monai.metrics import DiceMetric
    from monai.transforms import AsDiscrete, Compose

    _set_deterministic_seed(config.seed, config.optimizer.deterministic_cudnn)
    env = capture_runtime_environment()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    os.makedirs(output_dir, exist_ok=True)
    train_tfms, val_tfms = build_monai_train_and_val_transforms(config)
    train_ds = CacheDataset(data=list(train_items), transform=train_tfms, cache_rate=0.25 if not config.is_smoke_test else 1.0)
    val_ds = CacheDataset(data=list(val_items), transform=val_tfms, cache_rate=0.5 if not config.is_smoke_test else 1.0)

    train_loader = DataLoader(
        train_ds,
        batch_size=config.patch_sampling.batch_size,
        shuffle=True,
        num_workers=config.patch_sampling.num_workers,
    )
    val_loader = DataLoader(val_ds, batch_size=1, shuffle=False, num_workers=config.patch_sampling.num_workers)

    model = build_monai_network(config).to(device)
    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=config.optimizer.learning_rate,
        weight_decay=config.optimizer.weight_decay,
    )
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=config.optimizer.max_epochs)
    loss_fn = DiceCELoss(to_onehot_y=True, softmax=True, include_background=False)
    dice_metric = DiceMetric(include_background=False, reduction="mean_batch", get_not_nans=False)
    post_pred = Compose([AsDiscrete(argmax=True, to_onehot=config.num_classes)])
    post_lbl = Compose([AsDiscrete(to_onehot=config.num_classes)])
    scaler = torch.cuda.amp.GradScaler(enabled=(config.optimizer.use_amp and torch.cuda.is_available()))

    tracker = ValidationCheckpointTracker(config.optimizer.early_stopping_patience_evals)
    start_epoch = 1
    history_epochs: List[EpochMetricRecord] = []

    if config.pretrained_checkpoint_path is not None and config.pretrained_checkpoint_sha256 is not None:
        verify_checkpoint_integrity(
            config.pretrained_checkpoint_path,
            expected_sha256=config.pretrained_checkpoint_sha256,
        )
        state = torch.load(config.pretrained_checkpoint_path, map_location=device)
        sd = state.get("model_state_dict", state) if isinstance(state, dict) else state
        model.load_state_dict(sd, strict=False)

    if resume_checkpoint_path is not None and os.path.isfile(resume_checkpoint_path):
        ckpt = torch.load(resume_checkpoint_path, map_location=device)
        model.load_state_dict(ckpt["model_state_dict"])
        optimizer.load_state_dict(ckpt["optimizer_state_dict"])
        scheduler.load_state_dict(ckpt["scheduler_state_dict"])
        start_epoch = int(ckpt["epoch"]) + 1
        tracker.best_epoch = int(ckpt.get("best_val_epoch", -1))
        tracker.best_val_dice = float(ckpt.get("best_val_dice", -1.0))

    best_ckpt_path = os.path.join(output_dir, "best_model.pt")
    last_ckpt_path = os.path.join(output_dir, "last_checkpoint.pt")
    t_start = time.perf_counter()
    final_status = "SMOKE_TEST_COMPLETED" if config.is_smoke_test else "COMPLETED"

    for epoch in range(start_epoch, config.optimizer.max_epochs + 1):
        ep_t0 = time.perf_counter()
        model.train()
        running_loss = 0.0
        step_count = 0
        for batch in train_loader:
            inputs = batch["image"].to(device)
            labels = batch["label"].to(device)
            optimizer.zero_grad(set_to_none=True)
            with torch.cuda.amp.autocast(enabled=(config.optimizer.use_amp and torch.cuda.is_available())):
                outputs = model(inputs)
                loss = loss_fn(outputs, labels)
            scaler.scale(loss).backward()
            scaler.step(optimizer)
            scaler.update()
            running_loss += float(loss.item())
            step_count += 1
        scheduler.step()
        mean_train_loss = running_loss / max(1, step_count)
        cur_lr = float(optimizer.param_groups[0]["lr"])

        val_mean_dice: Optional[float] = None
        val_per_class: Optional[Dict[str, float]] = None
        if epoch % config.optimizer.val_interval_epochs == 0 or epoch == config.optimizer.max_epochs:
            model.eval()
            dice_metric.reset()
            with torch.no_grad():
                for vbatch in val_loader:
                    v_in = vbatch["image"].to(device)
                    v_lbl = vbatch["label"].to(device)
                    v_out = sliding_window_inference(
                        v_in,
                        roi_size=config.patch_sampling.patch_size_zyx,
                        sw_batch_size=1,
                        predictor=model,
                        overlap=0.25,
                    )
                    preds_list = [post_pred(i) for i in decollate_batch(v_out)]
                    lbls_list = [post_lbl(i) for i in decollate_batch(v_lbl)]
                    dice_metric(y_pred=preds_list, y=lbls_list)
            agg = dice_metric.aggregate().detach().cpu().tolist()
            if isinstance(agg, float):
                agg = [agg]
            cls_names = [config.class_label_map[idx] for idx in sorted(config.class_label_map) if idx > 0]
            val_per_class = {name: float(agg[i]) for i, name in enumerate(cls_names) if i < len(agg)}
            val_mean_dice = sum(val_per_class.values()) / max(1, len(val_per_class))

            is_best, should_stop = tracker.update(epoch=epoch, val_mean_dice=val_mean_dice, split_source="val")
            if is_best:
                torch.save(
                    {
                        "epoch": epoch,
                        "model_state_dict": model.state_dict(),
                        "val_mean_dice": val_mean_dice,
                        "config": config.to_dict(),
                    },
                    best_ckpt_path,
                )
            torch.save(
                {
                    "epoch": epoch,
                    "model_state_dict": model.state_dict(),
                    "optimizer_state_dict": optimizer.state_dict(),
                    "scheduler_state_dict": scheduler.state_dict(),
                    "best_val_epoch": tracker.best_epoch,
                    "best_val_dice": tracker.best_val_dice,
                },
                last_ckpt_path,
            )
            history_epochs.append(
                EpochMetricRecord(
                    epoch=epoch,
                    train_loss=mean_train_loss,
                    learning_rate=cur_lr,
                    epoch_seconds=time.perf_counter() - ep_t0,
                    val_mean_dice=val_mean_dice,
                    val_per_class_dice=val_per_class,
                )
            )
            if should_stop and not config.is_smoke_test:
                final_status = "STOPPED_EARLY"
                break
        else:
            history_epochs.append(
                EpochMetricRecord(
                    epoch=epoch,
                    train_loss=mean_train_loss,
                    learning_rate=cur_lr,
                    epoch_seconds=time.perf_counter() - ep_t0,
                )
            )

    history = TrainingHistory(
        experiment_name=config.experiment_name,
        status=final_status,
        epochs=history_epochs,
        best_val_epoch=(tracker.best_epoch if tracker.best_epoch > 0 else None),
        best_val_mean_dice=(tracker.best_val_dice if tracker.best_val_dice >= 0.0 else None),
        total_runtime_seconds=time.perf_counter() - t_start,
        environment=env,
        notes=(
            "Selection performed strictly on SplitName.VAL; SplitName.TEST never accessed during training.",
        ),
    )
    history.write_json(os.path.join(output_dir, "training_history.json"), overwrite=True)

    provenance: Optional[ModelProvenanceManifest] = None
    if os.path.isfile(best_ckpt_path):
        ckpt_sha = compute_file_sha256(best_ckpt_path)
        provenance = ModelProvenanceManifest(
            model_name=f"ShoulderTwin-P4-{config.framework.value}",
            model_version=("0.1.0-smoke" if config.is_smoke_test else "1.0.0-p4"),
            framework=config.framework.value,
            architecture_name=("SegResNet" if config.framework == TrainingFramework.MONAI_SEGRESNET else "UNet"),
            checkpoint_filename=os.path.basename(best_ckpt_path),
            checkpoint_sha256=ckpt_sha,
            dataset_key=dataset_manifest.dataset_key,
            dataset_version=dataset_manifest.source_version,
            dataset_provenance=dataset_manifest.annotation_provenance.value,
            split_manifest_sha256=split_manifest.manifest_sha256,
            coordinate_system=config.spatial.coordinate_system,
            length_unit=config.spatial.length_unit,
            class_label_map=config.class_label_map,
            preprocessing_config={
                "target_spacing_mm": list(config.spatial.target_spacing_mm),
                "clip_min_hu": config.intensity.clip_min_hu,
                "clip_max_hu": config.intensity.clip_max_hu,
                "scaling_mode": config.intensity.scaling_mode,
                "patch_size_zyx": list(config.patch_sampling.patch_size_zyx),
            },
            training_config_sha256=compute_config_sha256(config),
            best_val_epoch=tracker.best_epoch,
            best_val_mean_dice=tracker.best_val_dice,
            is_smoke_test_only=config.is_smoke_test,
            license_id=dataset_manifest.license_id,
            commercial_use_permitted=(dataset_manifest.license_id.lower() == "cc-by-4.0"),
            runtime_environment=env,
            clinically_validated=False,
        )
        write_model_provenance_manifest(provenance, os.path.join(output_dir, "model_provenance.json"), overwrite=True)

    return history, provenance
