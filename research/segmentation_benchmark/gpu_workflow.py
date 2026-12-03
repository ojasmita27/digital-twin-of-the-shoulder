"""
Isolated external GPU research workflow for Colab / Kaggle / Workstation GPU execution.

Provides:
- Reproducible environment install commands & TotalSegmentator task license governance.
- Strict de-identified NIfTI input checks (zero PHI permitted).
- Explicit RAS -> DICOM_LPS verification rules & artifact manifest schemas.
- Post-transfer local artifact verification (SHA-256 checksums, unit/frame checks, label mapping)
  prior to ingesting GPU outputs into `research.segmentation_benchmark`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any, Dict, Mapping, Optional, Tuple

from research.clinical_validation import (
    validate_deidentified_research_id,
    validate_no_phi_mapping,
    validate_relative_reference_path,
)
from research.ct_segmentation import (
    COORDINATE_SYSTEM,
    DEFAULT_SHOULDER_ROI_SUBSET,
    LENGTH_UNIT,
    TOTALSEGMENTATOR_TASK_LICENSES,
    compute_file_sha256,
)

from .benchmark_schema import BenchmarkValidationError, serialize_benchmark_obj


@dataclass(frozen=True)
class GpuWorkflowPlan:
    """Self-contained GPU execution recipe (Colab/Kaggle/Workstation) without touching local 6 GB laptop deps."""

    workflow_name: str
    target_method: str
    task_name: str
    license_id: str
    commercial_use_permitted: bool
    deidentified_input_requirements: Tuple[str, ...]
    install_commands: Tuple[str, ...]
    inference_commands: Tuple[str, ...]
    expected_coordinate_convention: str
    expected_unit: str
    label_mapping: Dict[str, str]
    notes: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)

    def to_markdown(self) -> str:
        lines = [
            f"### {self.workflow_name} (`{self.target_method}`)",
            f"- **Task / Mode:** `{self.task_name}`",
            f"- **License Governance:** {self.license_id} (`commercial_use_permitted={self.commercial_use_permitted}`)",
            f"- **Canonical Output Export Frame:** `{self.expected_coordinate_convention}` in `{self.expected_unit}`",
            "- **De-identified Input Requirements:**",
        ]
        for req in self.deidentified_input_requirements:
            lines.append(f"  - {req}")
        lines.append("- **GPU Environment Installation:**")
        lines.append("```bash")
        lines.extend(self.install_commands)
        lines.append("```")
        lines.append("- **De-identified Inference Commands:**")
        lines.append("```bash")
        lines.extend(self.inference_commands)
        lines.append("```")
        lines.append("- **Label Mapping:** `" + json.dumps(self.label_mapping, sort_keys=True) + "`")
        for n in self.notes:
            lines.append(f"- Note: {n}")
        return "\n".join(lines)


@dataclass(frozen=True)
class ReturnedGpuArtifactManifest:
    """Manifest describing an artifact exported from an isolated GPU session back to local ShoulderTwin."""

    research_case_id: str
    method_key: str
    task_or_architecture: str
    license_id: str
    coordinate_system: str
    length_unit: str
    unit_verified: bool
    ras_to_lps_verified: bool
    checkpoint_sha256: str
    relative_mask_artifact_path: str
    artifact_file_sha256: str
    device_used: str
    label_map: Dict[str, str] = field(default_factory=dict)
    reproducibility_seed: int = 0

    def __post_init__(self) -> None:
        try:
            cid = validate_deidentified_research_id(self.research_case_id, "research_case_id")
            rel = validate_relative_reference_path(
                self.relative_mask_artifact_path, "relative_mask_artifact_path"
            )
            validate_no_phi_mapping({"label_map": self.label_map}, context="ReturnedGpuArtifactManifest")
        except Exception as exc:
            raise BenchmarkValidationError(str(exc)) from exc
        if self.coordinate_system != COORDINATE_SYSTEM:
            raise BenchmarkValidationError(
                f"GPU artifact coordinate_system must be '{COORDINATE_SYSTEM}', got '{self.coordinate_system}'."
            )
        if self.length_unit != LENGTH_UNIT or not self.unit_verified:
            raise BenchmarkValidationError("Fail-closed: returned GPU artifact requires verified mm units.")
        if not self.ras_to_lps_verified:
            raise BenchmarkValidationError(
                "Fail-closed: NIfTI RAS -> DICOM_LPS affine conversion must be verified before ingestion."
            )
        object.__setattr__(self, "research_case_id", cid)
        object.__setattr__(self, "relative_mask_artifact_path", rel)


@dataclass(frozen=True)
class GpuArtifactVerificationResult:
    verified: bool
    issues: Tuple[str, ...]
    computed_artifact_sha256: Optional[str]


def build_totalsegmentator_gpu_workflow(*, task: str = "total", commercial_use: bool = False) -> GpuWorkflowPlan:
    """Generate a license-checked TotalSegmentator GPU execution workflow."""
    if task not in TOTALSEGMENTATOR_TASK_LICENSES:
        raise BenchmarkValidationError(f"Unknown TotalSegmentator task '{task}'.")
    lic_str, comm_ok = TOTALSEGMENTATOR_TASK_LICENSES[task]
    if commercial_use and not comm_ok:
        raise BenchmarkValidationError(
            f"Task '{task}' is '{lic_str}' and cannot be scheduled for commercial workflows."
        )
    roi_flags = " ".join(DEFAULT_SHOULDER_ROI_SUBSET)
    return GpuWorkflowPlan(
        workflow_name="TotalSegmentator De-identified Shoulder CT GPU Workflow",
        target_method="totalsegmentator_optional",
        task_name=task,
        license_id=lic_str,
        commercial_use_permitted=comm_ok,
        deidentified_input_requirements=(
            "Convert CT DICOM locally using de-identified research_case_id (strip PatientName, PatientID, DOB, StudyDate, AccessionNumber).",
            "Upload ONLY de-identified NIfTI (.nii.gz) with explicit voxel spacing in millimetres; never upload raw clinical PHI.",
        ),
        install_commands=(
            "pip install --upgrade pip",
            "pip install TotalSegmentator nibabel torch",
        ),
        inference_commands=(
            f"TotalSegmentator -i input_deidentified_ct.nii.gz -o ts_output/ --task {task} --roi_subset {roi_flags}",
            "# Save nnUNet weight sha256 manifest alongside predicted NIfTI masks before downloading back to local Windows workstation.",
        ),
        expected_coordinate_convention=COORDINATE_SYSTEM,
        expected_unit=LENGTH_UNIT,
        label_mapping={
            "scapula_left": "scapula",
            "scapula_right": "scapula",
            "humerus_left": "humerus",
            "humerus_right": "humerus",
            "clavicula_left": "clavicle",
            "clavicula_right": "clavicle",
        },
        notes=(
            "TotalSegmentator NIfTI outputs reside in RAS (+X R, +Y A, +Z S); local ShoulderTwin `load_nifti_volume` applies diag(-1,-1,1) to DICOM_LPS.",
            "Record exact `TotalSegmentator` package version and weight checksum inside `ReturnedGpuArtifactManifest`.",
        ),
    )


def build_monai_gpu_workflow(*, architecture_name: str = "SegResNet") -> GpuWorkflowPlan:
    """Generate an isolated MONAI 3D sliding-window GPU workflow specification."""
    return GpuWorkflowPlan(
        workflow_name=f"MONAI ({architecture_name}) De-identified Shoulder CT GPU Workflow",
        target_method="monai_sliding_window_optional",
        task_name=architecture_name,
        license_id="Apache-2.0 (MONAI Framework; checkpoint license follows trained weights)",
        commercial_use_permitted=True,
        deidentified_input_requirements=(
            "Use de-identified NIfTI CT volumes with verified physical millimetre spacing and recorded HU windowing.",
            "Supply explicit SHA-256 checksum for any fine-tuned/pretrained checkpoint file.",
        ),
        install_commands=(
            "pip install monai[nibabel] torch",
        ),
        inference_commands=(
            f"# Run 3D sliding-window inference (roi_size=(96,96,96), sw_batch_size=1, overlap=0.25, amp=True) for {architecture_name}.",
            "# Export discrete label NIfTI (1=scapula, 2=humerus, 3=clavicle) + JSON manifest with checkpoint SHA-256.",
        ),
        expected_coordinate_convention=COORDINATE_SYSTEM,
        expected_unit=LENGTH_UNIT,
        label_mapping={"1": "scapula", "2": "humerus", "3": "clavicle"},
        notes=(
            "Do not install MONAI or PyTorch on the 6 GB CPU Windows laptop; run inference only in the GPU session and transfer verified manifests back.",
        ),
    )


def verify_returned_gpu_artifact(
    manifest_payload: Mapping[str, Any],
    *,
    local_artifact_path: Optional[str] = None,
) -> GpuArtifactVerificationResult:
    """
    Validate a returned GPU execution manifest (PHI absence, DICOM_LPS, verified mm,
    RAS->LPS verification, and optional local file SHA-256 match).
    """
    issues = []
    try:
        validate_no_phi_mapping(manifest_payload, context="gpu_manifest")
        manifest = ReturnedGpuArtifactManifest(
            research_case_id=str(manifest_payload["research_case_id"]),
            method_key=str(manifest_payload["method_key"]),
            task_or_architecture=str(manifest_payload["task_or_architecture"]),
            license_id=str(manifest_payload["license_id"]),
            coordinate_system=str(manifest_payload["coordinate_system"]),
            length_unit=str(manifest_payload["length_unit"]),
            unit_verified=bool(manifest_payload["unit_verified"]),
            ras_to_lps_verified=bool(manifest_payload["ras_to_lps_verified"]),
            checkpoint_sha256=str(manifest_payload["checkpoint_sha256"]),
            relative_mask_artifact_path=str(manifest_payload["relative_mask_artifact_path"]),
            artifact_file_sha256=str(manifest_payload["artifact_file_sha256"]),
            device_used=str(manifest_payload["device_used"]),
            label_map=dict(manifest_payload.get("label_map", {})),
            reproducibility_seed=int(manifest_payload.get("reproducibility_seed", 0)),
        )
    except Exception as exc:
        return GpuArtifactVerificationResult(verified=False, issues=(str(exc),), computed_artifact_sha256=None)

    computed_sha: Optional[str] = None
    if local_artifact_path is not None:
        try:
            computed_sha = compute_file_sha256(local_artifact_path)
            if computed_sha.lower() != manifest.artifact_file_sha256.lower():
                issues.append(
                    f"Artifact SHA-256 mismatch: manifest={manifest.artifact_file_sha256}, local={computed_sha}."
                )
        except Exception as exc:
            issues.append(f"Could not hash local_artifact_path: {exc}")

    return GpuArtifactVerificationResult(
        verified=(len(issues) == 0),
        issues=tuple(issues),
        computed_artifact_sha256=computed_sha,
    )
