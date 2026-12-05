"""
Dataset eligibility gates, provenance-separation checks, and licensing guardrails.

Fail-closed policy:
- Never permits ineligible, unverified-license, or 2D/STL-only collections to pass as 3D CT training cohorts.
- Separates independent expert manual annotations from model-assisted refined references and pseudo-labels.
- Tracks explicitly whether `n_subjects_obtained > 0` before authorizing training execution.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

from .dataset_registry import (
    AnnotationProvenance,
    DatasetEligibilityStatus,
    DatasetSourceRecord,
    VolumetricFormat,
)


class DatasetEligibilityError(ValueError):
    """Raised when a dataset fails licensing, provenance, format, or availability checks."""


@dataclass(frozen=True)
class EligibilityCheckReport:
    """Explicit gate evaluation result for one dataset source."""

    dataset_key: str
    status: DatasetEligibilityStatus
    eligible_for_metadata_planning: bool
    ready_for_local_training: bool
    commercial_allowed: Optional[bool]
    is_independent_expert_gt: bool
    reasons: Tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "dataset_key": self.dataset_key,
            "status": self.status.value,
            "eligible_for_metadata_planning": self.eligible_for_metadata_planning,
            "ready_for_local_training": self.ready_for_local_training,
            "commercial_allowed": self.commercial_allowed,
            "is_independent_expert_gt": self.is_independent_expert_gt,
            "reasons": list(self.reasons),
        }


def evaluate_dataset_eligibility(
    record: DatasetSourceRecord,
    *,
    require_commercial_use: bool = False,
    require_independent_expert_gt: bool = False,
    require_clavicle_labels: bool = False,
) -> EligibilityCheckReport:
    """
    Evaluate whether a registered dataset source is eligible for P4 3D shoulder CT training.
    Distinguishes upstream source eligibility from actually obtained local subject count.
    """
    reasons: List[str] = []

    if record.eligibility_decision in (
        DatasetEligibilityStatus.ACCESS_UNAVAILABLE,
        DatasetEligibilityStatus.LICENCE_UNCLEAR,
        DatasetEligibilityStatus.NOT_ELIGIBLE,
        DatasetEligibilityStatus.LABELS_INSUFFICIENT,
    ):
        if record.blocker_detail:
            reasons.append(record.blocker_detail)
        else:
            reasons.append(f"Eligibility decision is {record.eligibility_decision.value}.")
        return EligibilityCheckReport(
            dataset_key=record.dataset_key,
            status=record.eligibility_decision,
            eligible_for_metadata_planning=False,
            ready_for_local_training=False,
            commercial_allowed=record.commercial_use_permitted,
            is_independent_expert_gt=(
                record.annotation_provenance == AnnotationProvenance.INDEPENDENT_EXPERT_MANUAL
            ),
            reasons=tuple(reasons),
        )

    if record.image_format not in (VolumetricFormat.NIFTI, VolumetricFormat.DICOM):
        reasons.append(
            f"Format '{record.image_format.value}' is not volumetric 3D CT (NIfTI/DICOM); "
            "STL meshes or 2D images cannot serve as a 3D CT segmentation training cohort."
        )
        return EligibilityCheckReport(
            dataset_key=record.dataset_key,
            status=DatasetEligibilityStatus.LABELS_INSUFFICIENT,
            eligible_for_metadata_planning=False,
            ready_for_local_training=False,
            commercial_allowed=record.commercial_use_permitted,
            is_independent_expert_gt=False,
            reasons=tuple(reasons),
        )

    if not record.supports_3d_ct_training:
        reasons.append("Dataset record marks supports_3d_ct_training=False.")

    lower_labels = {lbl.lower() for lbl in record.label_classes}
    has_scap = any("scapula" in lbl for lbl in lower_labels)
    has_hum = any("humerus" in lbl for lbl in lower_labels)
    has_clav = any("clavic" in lbl for lbl in lower_labels)
    if not (has_scap and has_hum):
        reasons.append("Missing required scapula and/or humerus volumetric segmentation labels.")
        return EligibilityCheckReport(
            dataset_key=record.dataset_key,
            status=DatasetEligibilityStatus.LABELS_INSUFFICIENT,
            eligible_for_metadata_planning=False,
            ready_for_local_training=False,
            commercial_allowed=record.commercial_use_permitted,
            is_independent_expert_gt=False,
            reasons=tuple(reasons),
        )
    if require_clavicle_labels and not has_clav:
        reasons.append("Clavicle segmentation requested, but dataset lacks clavicle label definitions.")
        return EligibilityCheckReport(
            dataset_key=record.dataset_key,
            status=DatasetEligibilityStatus.LABELS_INSUFFICIENT,
            eligible_for_metadata_planning=False,
            ready_for_local_training=False,
            commercial_allowed=record.commercial_use_permitted,
            is_independent_expert_gt=False,
            reasons=tuple(reasons),
        )

    if require_commercial_use and record.commercial_use_permitted is not True:
        reasons.append(
            f"Commercial workflow requires explicit commercial_use_permitted=True (license={record.license_id})."
        )
        return EligibilityCheckReport(
            dataset_key=record.dataset_key,
            status=DatasetEligibilityStatus.VERIFIED_RESTRICTED,
            eligible_for_metadata_planning=False,
            ready_for_local_training=False,
            commercial_allowed=record.commercial_use_permitted,
            is_independent_expert_gt=(
                record.annotation_provenance == AnnotationProvenance.INDEPENDENT_EXPERT_MANUAL
            ),
            reasons=tuple(reasons),
        )

    is_indep_gt = record.annotation_provenance == AnnotationProvenance.INDEPENDENT_EXPERT_MANUAL
    if require_independent_expert_gt and not is_indep_gt:
        reasons.append(
            f"Cohort provenance is '{record.annotation_provenance.value}', not INDEPENDENT_EXPERT_MANUAL; "
            "cannot be used where strict independent expert ground truth is required."
        )
        return EligibilityCheckReport(
            dataset_key=record.dataset_key,
            status=DatasetEligibilityStatus.VERIFIED_RESTRICTED,
            eligible_for_metadata_planning=False,
            ready_for_local_training=False,
            commercial_allowed=record.commercial_use_permitted,
            is_independent_expert_gt=False,
            reasons=tuple(reasons),
        )

    ready_local = record.n_subjects_obtained > 0
    if not ready_local:
        reasons.append(
            "Upstream source metadata/license verified, but n_subjects_obtained == 0 locally; "
            "requires Kaggle/GPU dataset download before training can run."
        )
    else:
        reasons.append(f"Verified and obtained {record.n_subjects_obtained} local subjects.")

    return EligibilityCheckReport(
        dataset_key=record.dataset_key,
        status=record.eligibility_decision,
        eligible_for_metadata_planning=True,
        ready_for_local_training=ready_local,
        commercial_allowed=record.commercial_use_permitted,
        is_independent_expert_gt=is_indep_gt,
        reasons=tuple(reasons),
    )


def require_eligible_dataset(
    record: DatasetSourceRecord,
    *,
    require_downloaded: bool = True,
    require_commercial_use: bool = False,
    require_independent_expert_gt: bool = False,
) -> EligibilityCheckReport:
    """Fail-closed guard raising DatasetEligibilityError when criteria are unsatisfied."""
    report = evaluate_dataset_eligibility(
        record,
        require_commercial_use=require_commercial_use,
        require_independent_expert_gt=require_independent_expert_gt,
    )
    if not report.eligible_for_metadata_planning:
        raise DatasetEligibilityError(
            f"Dataset '{record.dataset_key}' rejected ({report.status.value}): {'; '.join(report.reasons)}"
        )
    if require_downloaded and not report.ready_for_local_training:
        raise DatasetEligibilityError(
            f"Dataset '{record.dataset_key}' has 0 obtained subjects locally: {'; '.join(report.reasons)}"
        )
    return report


def assert_provenance_not_mixed(records: Iterable[DatasetSourceRecord]) -> Optional[AnnotationProvenance]:
    """
    Prevent silently pooling independent expert ground truth with model-assisted / pseudo-label cohorts.
    """
    provs = {rec.annotation_provenance for rec in records}
    if len(provs) > 1:
        names = ", ".join(sorted(p.value for p in provs))
        raise DatasetEligibilityError(
            f"Cannot mix datasets with heterogeneous annotation provenance ({names}) inside a single cohort."
        )
    return next(iter(provs)) if provs else None
