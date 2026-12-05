"""
Leakage-safe patient-level train / validation / held-out test splitting and cross-validation.

Invariants enforced:
- Grouping is ALWAYS strictly by `patient_id` BEFORE generating patches, crops, or augmentations.
- Also checks `image_sha256` disjointness across splits so duplicated CT volumes with different
  IDs cannot leak across splits.
- Supports stratified allocation by `(pathology_group, laterality_profile, spacing_bucket, scanner_site)`
  when cohort size permits, with deterministic seeded PRNG (`random.Random(seed)`).
- Enforces `guard_split_access` so hyperparameter tuning, threshold calibration, and checkpoint
  selection can NEVER access `SplitName.TEST`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
import hashlib
import json
import os
import random
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .dataset_manifest import DatasetManifest, IngestedScanRecord


class SplitName(str, Enum):
    TRAIN = "train"
    VAL = "val"
    TEST = "test"


class SplitLeakageError(ValueError):
    """Raised whenever patient overlap, image-hash overlap, or held-out test misuse is detected."""


@dataclass(frozen=True)
class PatientSplitAssignment:
    patient_id: str
    split: SplitName
    scan_ids: Tuple[str, ...]
    image_sha256s: Tuple[str, ...]
    stratification_key: str
    fold_index: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "patient_id": self.patient_id,
            "split": self.split.value,
            "scan_ids": list(self.scan_ids),
            "image_sha256s": list(self.image_sha256s),
            "stratification_key": self.stratification_key,
            "fold_index": self.fold_index,
        }


@dataclass(frozen=True)
class SplitClassDistribution:
    split: SplitName
    n_patients: int
    n_scans: int
    class_scan_counts: Dict[str, int]
    laterality_counts: Dict[str, int]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "split": self.split.value,
            "n_patients": self.n_patients,
            "n_scans": self.n_scans,
            "class_scan_counts": dict(self.class_scan_counts),
            "laterality_counts": dict(self.laterality_counts),
        }


@dataclass(frozen=True)
class SplitManifest:
    """Persisted, verified patient-level split manifest."""

    dataset_key: str
    seed: int
    ratios: Tuple[float, float, float]
    assignments: Tuple[PatientSplitAssignment, ...]
    distributions: Dict[str, SplitClassDistribution]
    small_cohort_warning: Optional[str]
    manifest_sha256: str

    def scans_for_split(
        self,
        dataset_manifest: DatasetManifest,
        split: SplitName,
        *,
        purpose: str = "evaluation",
    ) -> Tuple[IngestedScanRecord, ...]:
        guard_split_access(split, purpose=purpose)
        allowed_pids = {a.patient_id for a in self.assignments if a.split == split}
        return tuple(rec for rec in dataset_manifest.accepted_scans if rec.patient_id in allowed_pids)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dataset_key": self.dataset_key,
            "seed": self.seed,
            "ratios": list(self.ratios),
            "assignments": [a.to_dict() for a in self.assignments],
            "distributions": {k: v.to_dict() for k, v in self.distributions.items()},
            "small_cohort_warning": self.small_cohort_warning,
            "manifest_sha256": self.manifest_sha256,
        }


def guard_split_access(split: SplitName, *, purpose: str) -> None:
    """Block tuning, threshold fitting, or checkpoint selection against held-out test split."""
    forbidden_purposes = {
        "training",
        "hyperparameter_tuning",
        "threshold_tuning",
        "checkpoint_selection",
        "early_stopping",
    }
    norm_purpose = purpose.strip().lower()
    if split == SplitName.TEST and norm_purpose in forbidden_purposes:
        raise SplitLeakageError(
            f"Forbidden access to held-out TEST split for purpose '{purpose}'. "
            "Held-out test subjects must remain untouched until final evaluation."
        )


def _patient_stratification_key(scans: Sequence[IngestedScanRecord]) -> str:
    sites = sorted({s.scanner_site or "unk_site" for s in scans})
    paths = sorted({s.pathology_group or "unk_path" for s in scans})
    lats = sorted({s.laterality or "unk_lat" for s in scans})
    spacings = sorted({s.spacing_bucket() for s in scans})
    return f"{'|'.join(paths)}::{','.join(lats)}::{','.join(spacings)}::{','.join(sites)}"


def _compute_split_distributions(
    assignments: Sequence[PatientSplitAssignment],
    scans_by_patient: Dict[str, List[IngestedScanRecord]],
) -> Dict[str, SplitClassDistribution]:
    dists: Dict[str, SplitClassDistribution] = {}
    for sp in (SplitName.TRAIN, SplitName.VAL, SplitName.TEST):
        sp_assigns = [a for a in assignments if a.split == sp]
        cls_counts: Dict[str, int] = {}
        lat_counts: Dict[str, int] = {}
        n_scans = 0
        for a in sp_assigns:
            for rec in scans_by_patient[a.patient_id]:
                n_scans += 1
                lat = rec.laterality or "unspecified"
                lat_counts[lat] = lat_counts.get(lat, 0) + 1
                for cs in rec.class_stats:
                    if cs.voxel_count > 0:
                        cls_counts[cs.semantic_class] = cls_counts.get(cs.semantic_class, 0) + 1
        dists[sp.value] = SplitClassDistribution(
            split=sp,
            n_patients=len(sp_assigns),
            n_scans=n_scans,
            class_scan_counts=cls_counts,
            laterality_counts=lat_counts,
        )
    return dists


def assert_no_patient_split_leakage(split_manifest: SplitManifest) -> None:
    """Verify zero patient_id, scan_id, or image_sha256 overlap across train/val/test splits."""
    pids_by_split: Dict[SplitName, set[str]] = {SplitName.TRAIN: set(), SplitName.VAL: set(), SplitName.TEST: set()}
    sids_by_split: Dict[SplitName, set[str]] = {SplitName.TRAIN: set(), SplitName.VAL: set(), SplitName.TEST: set()}
    hashes_by_split: Dict[SplitName, set[str]] = {SplitName.TRAIN: set(), SplitName.VAL: set(), SplitName.TEST: set()}

    for a in split_manifest.assignments:
        for other_sp, other_pids in pids_by_split.items():
            if other_sp != a.split and a.patient_id in other_pids:
                raise SplitLeakageError(f"Patient leakage: '{a.patient_id}' appears in both {a.split.value} and {other_sp.value}.")
        pids_by_split[a.split].add(a.patient_id)

        for sid in a.scan_ids:
            for other_sp, other_sids in sids_by_split.items():
                if other_sp != a.split and sid in other_sids:
                    raise SplitLeakageError(f"Scan leakage: '{sid}' appears in both {a.split.value} and {other_sp.value}.")
            sids_by_split[a.split].add(sid)

        for h in a.image_sha256s:
            for other_sp, other_hashes in hashes_by_split.items():
                if other_sp != a.split and h in other_hashes:
                    raise SplitLeakageError(
                        f"Duplicate image content leakage ({h[:12]}...) across {a.split.value} and {other_sp.value}."
                    )
            hashes_by_split[a.split].add(h)


def create_patient_level_split(
    dataset_manifest: DatasetManifest,
    *,
    train_ratio: float = 0.70,
    val_ratio: float = 0.15,
    test_ratio: float = 0.15,
    seed: int = 20261205,
) -> SplitManifest:
    """
    Create a deterministic stratified patient-level 70/15/15 split.
    Groups all scans and derived patches strictly by `patient_id` first.
    """
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise SplitLeakageError("seed must be an integer.")
    if abs((train_ratio + val_ratio + test_ratio) - 1.0) > 1e-6:
        raise SplitLeakageError("train_ratio + val_ratio + test_ratio must sum to 1.0.")
    if any(r <= 0.0 for r in (train_ratio, val_ratio, test_ratio)):
        raise SplitLeakageError("All split ratios must be > 0.0.")

    scans = dataset_manifest.accepted_scans
    if not scans:
        raise SplitLeakageError("Cannot split an empty DatasetManifest.")

    scans_by_patient: Dict[str, List[IngestedScanRecord]] = {}
    for rec in scans:
        scans_by_patient.setdefault(rec.patient_id, []).append(rec)

    patients = sorted(scans_by_patient.keys())
    n_patients = len(patients)
    if n_patients < 3:
        raise SplitLeakageError(
            f"Need at least 3 distinct patients for train/val/test split (got {n_patients}). "
            "Use K-fold CV or acquire more subjects."
        )

    n_val = max(1, int(round(n_patients * val_ratio)))
    n_test = max(1, int(round(n_patients * test_ratio)))
    if n_val + n_test >= n_patients:
        n_val = 1
        n_test = 1
    n_train = n_patients - n_val - n_test

    rng = random.Random(seed)
    strata: Dict[str, List[str]] = {}
    for pid in patients:
        skey = _patient_stratification_key(scans_by_patient[pid])
        strata.setdefault(skey, []).append(pid)

    ordered_pids: List[str] = []
    for skey in sorted(strata.keys()):
        bucket = list(strata[skey])
        rng.shuffle(bucket)
        ordered_pids.extend(bucket)

    # Round-robin quota fill across stratified order preserves stratum proportions cleanly
    split_buckets: Dict[SplitName, List[str]] = {SplitName.TRAIN: [], SplitName.VAL: [], SplitName.TEST: []}
    quotas = {SplitName.TRAIN: n_train, SplitName.VAL: n_val, SplitName.TEST: n_test}
    targets = {
        SplitName.TRAIN: train_ratio * n_patients,
        SplitName.VAL: val_ratio * n_patients,
        SplitName.TEST: test_ratio * n_patients,
    }

    for pid in ordered_pids:
        available = [sp for sp in (SplitName.TEST, SplitName.VAL, SplitName.TRAIN) if len(split_buckets[sp]) < quotas[sp]]
        # Choose the split most behind its continuous target ratio
        chosen = max(available, key=lambda sp: targets[sp] - len(split_buckets[sp]))
        split_buckets[chosen].append(pid)

    assignments: List[PatientSplitAssignment] = []
    for sp in (SplitName.TRAIN, SplitName.VAL, SplitName.TEST):
        for pid in sorted(split_buckets[sp]):
            p_scans = scans_by_patient[pid]
            assignments.append(
                PatientSplitAssignment(
                    patient_id=pid,
                    split=sp,
                    scan_ids=tuple(s.scan_id for s in p_scans),
                    image_sha256s=tuple(s.image_sha256 for s in p_scans),
                    stratification_key=_patient_stratification_key(p_scans),
                )
            )

    small_warn: Optional[str] = None
    if n_patients < 20 or n_test < 5:
        small_warn = (
            f"Small cohort (n_patients={n_patients}, n_test={n_test}): independent test precision is limited; "
            "supplement with patient-level K-fold CV and avoid claiming strong statistical generalization."
        )

    dists = _compute_split_distributions(assignments, scans_by_patient)
    payload_for_hash = json.dumps([a.to_dict() for a in assignments], sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(payload_for_hash).hexdigest()

    manifest = SplitManifest(
        dataset_key=dataset_manifest.dataset_key,
        seed=seed,
        ratios=(train_ratio, val_ratio, test_ratio),
        assignments=tuple(assignments),
        distributions=dists,
        small_cohort_warning=small_warn,
        manifest_sha256=digest,
    )
    assert_no_patient_split_leakage(manifest)
    return manifest


@dataclass(frozen=True)
class CrossValidationPlan:
    """Patient-level K-fold CV plan with an untouched held-out test subset where feasible."""

    dataset_key: str
    seed: int
    n_folds: int
    folds: Tuple[SplitManifest, ...]
    held_out_test_patients: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dataset_key": self.dataset_key,
            "seed": self.seed,
            "n_folds": self.n_folds,
            "held_out_test_patients": list(self.held_out_test_patients),
            "folds": [f.to_dict() for f in self.folds],
        }


def create_patient_kfold_cv(
    dataset_manifest: DatasetManifest,
    *,
    n_folds: int = 5,
    test_ratio: float = 0.15,
    seed: int = 20261205,
) -> CrossValidationPlan:
    """Create leakage-free patient-level K-fold splits over non-test patients."""
    if n_folds < 2:
        raise SplitLeakageError("n_folds must be >= 2.")
    base = create_patient_level_split(dataset_manifest, train_ratio=0.85 - test_ratio, val_ratio=0.15, test_ratio=test_ratio, seed=seed)
    scans_by_patient: Dict[str, List[IngestedScanRecord]] = {}
    for rec in dataset_manifest.accepted_scans:
        scans_by_patient.setdefault(rec.patient_id, []).append(rec)

    test_pids = tuple(sorted(a.patient_id for a in base.assignments if a.split == SplitName.TEST))
    dev_pids = sorted(a.patient_id for a in base.assignments if a.split != SplitName.TEST)
    if len(dev_pids) < n_folds:
        raise SplitLeakageError(
            f"Only {len(dev_pids)} development patients available for {n_folds}-fold CV; reduce n_folds."
        )

    rng = random.Random(seed + 17)
    shuffled = list(dev_pids)
    rng.shuffle(shuffled)

    folds: List[SplitManifest] = []
    for k in range(n_folds):
        val_set = set(shuffled[k::n_folds])
        assigns: List[PatientSplitAssignment] = []
        for pid in dev_pids:
            sp = SplitName.VAL if pid in val_set else SplitName.TRAIN
            p_scans = scans_by_patient[pid]
            assigns.append(
                PatientSplitAssignment(
                    patient_id=pid,
                    split=sp,
                    scan_ids=tuple(s.scan_id for s in p_scans),
                    image_sha256s=tuple(s.image_sha256 for s in p_scans),
                    stratification_key=_patient_stratification_key(p_scans),
                    fold_index=k,
                )
            )
        for pid in test_pids:
            p_scans = scans_by_patient[pid]
            assigns.append(
                PatientSplitAssignment(
                    patient_id=pid,
                    split=SplitName.TEST,
                    scan_ids=tuple(s.scan_id for s in p_scans),
                    image_sha256s=tuple(s.image_sha256 for s in p_scans),
                    stratification_key=_patient_stratification_key(p_scans),
                    fold_index=k,
                )
            )
        dists = _compute_split_distributions(assigns, scans_by_patient)
        digest = hashlib.sha256(json.dumps([a.to_dict() for a in assigns], sort_keys=True).encode("utf-8")).hexdigest()
        fold_manifest = SplitManifest(
            dataset_key=dataset_manifest.dataset_key,
            seed=seed,
            ratios=(1.0 - test_ratio - 1.0 / n_folds, 1.0 / n_folds, test_ratio),
            assignments=tuple(assigns),
            distributions=dists,
            small_cohort_warning=base.small_cohort_warning,
            manifest_sha256=digest,
        )
        assert_no_patient_split_leakage(fold_manifest)
        folds.append(fold_manifest)

    return CrossValidationPlan(
        dataset_key=dataset_manifest.dataset_key,
        seed=seed,
        n_folds=n_folds,
        folds=tuple(folds),
        held_out_test_patients=test_pids,
    )


def write_split_manifest(split_manifest: SplitManifest, output_path: str, *, overwrite: bool = False) -> str:
    if os.path.exists(output_path) and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing split manifest: {output_path!r}")
    parent = os.path.dirname(os.path.abspath(output_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(split_manifest.to_dict(), f, indent=2, sort_keys=True)
    return output_path
