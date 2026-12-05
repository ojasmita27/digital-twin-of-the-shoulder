"""
Runtime environment capture, epoch training/validation history tracking, and multi-class metrics.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import importlib.metadata as importlib_meta
import importlib.util
import json
import os
import platform
import sys
from typing import Any, Dict, List, Optional, Tuple


def _pkg_version(import_name: str, dist_name: Optional[str] = None) -> Optional[str]:
    if importlib.util.find_spec(import_name) is None:
        return None
    try:
        return importlib_meta.version(dist_name or import_name)
    except Exception:
        return "installed_version_unknown"


def capture_runtime_environment() -> Dict[str, Any]:
    """Capture Python, PyTorch, MONAI, nnU-Net, nibabel, CUDA, GPU model, CPU, and RAM details."""
    cuda_available = False
    cuda_version: Optional[str] = None
    gpu_name: Optional[str] = None
    gpu_vram_gb: Optional[float] = None

    torch_ver = _pkg_version("torch")
    if torch_ver is not None:
        try:
            import torch

            cuda_available = bool(torch.cuda.is_available())
            cuda_version = getattr(torch.version, "cuda", None)
            if cuda_available:
                props = torch.cuda.get_device_properties(0)
                gpu_name = str(props.name)
                gpu_vram_gb = round(props.total_memory / (1024.0 ** 3), 2)
        except Exception:
            pass

    ram_gb: Optional[float] = None
    try:
        if os.path.isfile("/proc/meminfo"):
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        ram_gb = round(float(line.split()[1]) / (1024.0 * 1024.0), 2)
                        break
    except Exception:
        pass

    return {
        "python_version": sys.version.split()[0],
        "os_platform": f"{platform.system()} {platform.release()} ({platform.machine()})".strip(),
        "cpu_count": os.cpu_count(),
        "ram_total_gb": ram_gb,
        "torch_version": torch_ver,
        "monai_version": _pkg_version("monai"),
        "nnunetv2_version": _pkg_version("nnunetv2"),
        "nibabel_version": _pkg_version("nibabel"),
        "numpy_version": _pkg_version("numpy"),
        "cuda_available": cuda_available,
        "cuda_version": cuda_version,
        "gpu_name": gpu_name,
        "gpu_vram_gb": gpu_vram_gb,
    }


@dataclass(frozen=True)
class EpochMetricRecord:
    """Training and optional validation metrics recorded at a single epoch."""

    epoch: int
    train_loss: float
    learning_rate: float
    epoch_seconds: float
    val_loss: Optional[float] = None
    val_mean_dice: Optional[float] = None
    val_per_class_dice: Optional[Dict[str, float]] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TrainingHistory:
    """Loss and validation curves persisted for audit and Kaggle execution review."""

    experiment_name: str
    status: str  # COMPLETED | SMOKE_TEST_COMPLETED | STOPPED_EARLY | INTERRUPTED | NOT_RUN
    epochs: List[EpochMetricRecord]
    best_val_epoch: Optional[int]
    best_val_mean_dice: Optional[float]
    total_runtime_seconds: float
    environment: Dict[str, Any]
    notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "experiment_name": self.experiment_name,
            "status": self.status,
            "epochs": [e.to_dict() for e in self.epochs],
            "best_val_epoch": self.best_val_epoch,
            "best_val_mean_dice": self.best_val_mean_dice,
            "total_runtime_seconds": round(self.total_runtime_seconds, 4),
            "environment": dict(self.environment),
            "notes": list(self.notes),
        }

    def write_json(self, output_path: str, *, overwrite: bool = False) -> str:
        if os.path.exists(output_path) and not overwrite:
            raise FileExistsError(f"Refusing to overwrite training history: {output_path!r}")
        parent = os.path.dirname(os.path.abspath(output_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2, sort_keys=True)
        return output_path
