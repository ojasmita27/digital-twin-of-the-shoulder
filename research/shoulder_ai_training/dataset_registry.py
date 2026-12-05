"""
Dataset source registry and verified provenance records for P4 shoulder CT AI training.

Records only verified dataset facts:
- Source URL / DOI
- Verification date
- License terms and commercial/research permissions
- Exact number of subjects reported upstream vs actually obtained locally
- Annotation provenance (independent expert vs model-assisted refined vs STL mesh only)
- Honest eligibility decisions (`VERIFIED_ELIGIBLE`, `VERIFIED_RESTRICTED`,
  `ACCESS_UNAVAILABLE`, `LICENCE_UNCLEAR`, `LABELS_INSUFFICIENT`, `NOT_ELIGIBLE`).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, Optional, Tuple


class DatasetEligibilityStatus(str, Enum):
    VERIFIED_ELIGIBLE = "VERIFIED_ELIGIBLE"
    VERIFIED_RESTRICTED = "VERIFIED_RESTRICTED"
    ACCESS_UNAVAILABLE = "ACCESS_UNAVAILABLE"
    LICENCE_UNCLEAR = "LICENCE_UNCLEAR"
    LABELS_INSUFFICIENT = "LABELS_INSUFFICIENT"
    NOT_ELIGIBLE = "NOT_ELIGIBLE"


class AnnotationProvenance(str, Enum):
    INDEPENDENT_EXPERT_MANUAL = "INDEPENDENT_EXPERT_MANUAL"
    MODEL_ASSISTED_REFINED_REFERENCE = "MODEL_ASSISTED_REFINED_REFERENCE"
    PSEUDO_LABEL = "PSEUDO_LABEL"
    SURFACE_MESH_ONLY = "SURFACE_MESH_ONLY"
    SYNTHETIC_ANALYTICAL = "SYNTHETIC_ANALYTICAL"


class VolumetricFormat(str, Enum):
    NIFTI = "nifti"
    DICOM = "dicom"
    STL_SURFACE_ONLY = "stl_surface_only"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class DatasetSourceRecord:
    """Auditable metadata record for a public/research anatomical dataset source."""

    dataset_key: str
    display_name: str
    source_url: str
    doi: Optional[str]
    access_date: str
    version: str
    license_id: str
    commercial_use_permitted: Optional[bool]
    citation: str
    modality: str
    n_subjects_reported: Optional[int]
    n_subjects_obtained: int
    label_classes: Tuple[str, ...]
    annotation_provenance: AnnotationProvenance
    image_format: VolumetricFormat
    spacing_available: bool
    laterality_available: bool
    access_restrictions: str
    eligibility_decision: DatasetEligibilityStatus
    blocker_detail: Optional[str] = None
    expected_archive_filename: Optional[str] = None
    expected_archive_size_bytes: Optional[int] = None
    expected_archive_md5: Optional[str] = None
    supports_3d_ct_training: bool = False
    kaggle_download_supported: bool = False
    notes: Tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.dataset_key or not self.source_url:
            raise ValueError("dataset_key and source_url must be non-empty.")
        if isinstance(self.n_subjects_obtained, bool) or self.n_subjects_obtained < 0:
            raise ValueError("n_subjects_obtained must be a non-negative integer.")
        if not isinstance(self.eligibility_decision, DatasetEligibilityStatus):
            raise ValueError("eligibility_decision must be DatasetEligibilityStatus.")
        if not isinstance(self.annotation_provenance, AnnotationProvenance):
            raise ValueError("annotation_provenance must be AnnotationProvenance.")

    def to_dict(self) -> Dict[str, Any]:
        raw = asdict(self)
        raw["annotation_provenance"] = self.annotation_provenance.value
        raw["image_format"] = self.image_format.value
        raw["eligibility_decision"] = self.eligibility_decision.value
        raw["label_classes"] = list(self.label_classes)
        raw["notes"] = list(self.notes)
        return raw


def default_dataset_registry() -> Dict[str, DatasetSourceRecord]:
    """
    Return the audited P4 dataset registry verified against live HTTP/API metadata on 2026-12-05.
    """
    medshoulder = DatasetSourceRecord(
        dataset_key="medshoulder",
        display_name="MedShoulder (JSES International 2026)",
        source_url="https://www.sciencedirect.com/journal/jses-international",
        doi=None,
        access_date="2026-12-05",
        version="published_2026_unverified_archive",
        license_id="UNVERIFIED (journal publication; data repository URL not publicly resolved)",
        commercial_use_permitted=None,
        citation=(
            "Cremese R, Théo AV, Costantini I, Masson JB, Gauci MO. MedShoulder: A Large-Scale "
            "Expert-Labeled Publicly Available Dataset for Automated Arthritic Shoulder CT-scan "
            "Segmentation Using Active Learning and Neural Networks. JSES International (2026)."
        ),
        modality="CT",
        n_subjects_reported=180,
        n_subjects_obtained=0,
        label_classes=("scapula", "humerus", "clavicle"),
        annotation_provenance=AnnotationProvenance.INDEPENDENT_EXPERT_MANUAL,
        image_format=VolumetricFormat.UNVERIFIED,
        spacing_available=True,
        laterality_available=True,
        access_restrictions=(
            "No direct downloadable Zenodo/GitHub/OSF/Figshare archive resolved in public web or "
            "Zenodo API searches (zenodo.org/api/records?q=MedShoulder returned 0 hits on 2026-12-05). "
            "Requires locating author-supplied repository link inside publisher PDF/data-availability "
            "statement or direct author request."
        ),
        eligibility_decision=DatasetEligibilityStatus.ACCESS_UNAVAILABLE,
        blocker_detail=(
            "Primary shoulder-specific cohort is not directly downloadable from an open repository URL "
            "without institutional journal/author release verification."
        ),
        supports_3d_ct_training=True,
        kaggle_download_supported=False,
        notes=(
            "Do not fabricate or proxy MedShoulder labels.",
            "If future user-supplied access resolves an archive + license, add it via custom DatasetSourceRecord.",
        ),
    )

    totalseg_v2 = DatasetSourceRecord(
        dataset_key="totalsegmentator_v2",
        display_name="TotalSegmentator CT Dataset v2.0.1",
        source_url="https://zenodo.org/records/10047292",
        doi="10.5281/zenodo.10047292",
        access_date="2026-12-05",
        version="2.0.1",
        license_id="cc-by-4.0",
        commercial_use_permitted=True,
        citation=(
            "Wasserthal J, Breit HC, Meyer MT, Pradella M, Hinck D, Sauter AW, Heye T, Boll D, "
            "Cyriac J, Yang S, Bach M, Segeroth M. TotalSegmentator: Robust Segmentation of 104 "
            "Anatomic Structures in CT Images. Radiology: Artificial Intelligence (2023). "
            "Dataset DOI: 10.5281/zenodo.10047292."
        ),
        modality="CT",
        n_subjects_reported=1228,
        n_subjects_obtained=0,
        label_classes=(
            "scapula_left",
            "scapula_right",
            "humerus_left",
            "humerus_right",
            "clavicula_left",
            "clavicula_right",
        ),
        annotation_provenance=AnnotationProvenance.MODEL_ASSISTED_REFINED_REFERENCE,
        image_format=VolumetricFormat.NIFTI,
        spacing_available=True,
        laterality_available=True,
        access_restrictions=(
            "Open-access CC BY 4.0 archive (~21.96 GiB zip: 23,581,218,285 bytes). Requires "
            "explicit Kaggle/GPU download and clinical/model-assisted provenance disclosure; only "
            "the subset of CT scans covering upper-thorax/shoulder FOV contains usable scapula/humerus/clavicle masks."
        ),
        eligibility_decision=DatasetEligibilityStatus.VERIFIED_ELIGIBLE,
        blocker_detail=(
            "Archive verified upstream via Zenodo API (2026-12-05) but not downloaded locally (0 subjects obtained "
            "in sandbox; target download & execution environment is Kaggle GPU)."
        ),
        expected_archive_filename="Totalsegmentator_dataset_v201.zip",
        expected_archive_size_bytes=23581218285,
        expected_archive_md5="fe250e5718e0a3b5df4c4ea9d58a62fe",
        supports_3d_ct_training=True,
        kaggle_download_supported=True,
        notes=(
            "Masks were created via iterative nnU-Net active-learning seeding refined by radiologist QA.",
            "Must NOT be misrepresented as independent de novo shoulder-arthritis manual ground truth.",
        ),
    )

    totalseg_v3 = DatasetSourceRecord(
        dataset_key="totalsegmentator_v3",
        display_name="TotalSegmentator CT Dataset v3.0.0",
        source_url="https://zenodo.org/records/22688904",
        doi="10.5281/zenodo.22688904",
        access_date="2026-12-05",
        version="3.0.0",
        license_id="cc-by-4.0",
        commercial_use_permitted=True,
        citation=(
            "Wasserthal J et al. TotalSegmentator Dataset v3.0.0 (2026). "
            "Concept DOI: 10.5281/zenodo.6802613; Version DOI: 10.5281/zenodo.22688904."
        ),
        modality="CT",
        n_subjects_reported=1939,
        n_subjects_obtained=0,
        label_classes=(
            "scapula_left",
            "scapula_right",
            "humerus_left",
            "humerus_right",
            "clavicula_left",
            "clavicula_right",
        ),
        annotation_provenance=AnnotationProvenance.MODEL_ASSISTED_REFINED_REFERENCE,
        image_format=VolumetricFormat.NIFTI,
        spacing_available=True,
        laterality_available=True,
        access_restrictions=(
            "Open-access CC BY 4.0 archive (~34.85 GiB zip: 37,415,622,057 bytes). Exceeds Kaggle's "
            "20 GiB free /working disk if extracted unpruned at once; requires streaming ZIP extraction "
            "filtering shoulder ROI volumes + scapula/humerus/clavicula masks."
        ),
        eligibility_decision=DatasetEligibilityStatus.VERIFIED_ELIGIBLE,
        blocker_detail=(
            "Verified upstream via Zenodo API (2026-12-05); 0 subjects obtained locally."
        ),
        expected_archive_filename="Totalsegmentator_dataset_v300.zip",
        expected_archive_size_bytes=37415622057,
        expected_archive_md5="0728beea76475e92cdb3160e228265d1",
        supports_3d_ct_training=True,
        kaggle_download_supported=True,
        notes=(
            "Contains same shoulder anatomical labels as v2 plus expanded routine scans; prefer v2.0.1 for "
            "single-session Kaggle storage or stream-extract only shoulder-containing scans from v3.",
        ),
    )

    henninger_stl = DatasetSourceRecord(
        dataset_key="henninger_utah_shoulder_stl",
        display_name="3D Models of the Human Scapula and Humerus with Defined Anatomic Landmarks",
        source_url="https://zenodo.org/records/19077748",
        doi="10.5281/zenodo.19077748",
        access_date="2026-12-05",
        version="v1.11",
        license_id="cc-by-4.0",
        commercial_use_permitted=True,
        citation=(
            "Henninger Lab / Orthopaedic Research Laboratory, University of Utah. "
            "3D models of the human scapula and humerus with defined anatomic landmarks (v1.11, 2026). "
            "DOI: 10.5281/zenodo.19077748."
        ),
        modality="STL_SURFACE_MESH_FROM_CT",
        n_subjects_reported=None,
        n_subjects_obtained=0,
        label_classes=("scapula_surface_mesh", "humerus_surface_mesh", "anatomic_landmarks_csv"),
        annotation_provenance=AnnotationProvenance.SURFACE_MESH_ONLY,
        image_format=VolumetricFormat.STL_SURFACE_ONLY,
        spacing_available=False,
        laterality_available=True,
        access_restrictions="Open CC BY 4.0 (1.06 GB zip), but contains STL surface meshes + landmark CSVs without 3D CT voxel volumes.",
        eligibility_decision=DatasetEligibilityStatus.LABELS_INSUFFICIENT,
        blocker_detail=(
            "Does not provide paired 3D CT volumes (NIfTI/DICOM) or volumetric voxel masks required for 3D CT segmentation training."
        ),
        expected_archive_filename="database_v1.11.zip",
        expected_archive_size_bytes=1057429297,
        expected_archive_md5="fd87208ea7484b27b6ce0ebfba6711fb",
        supports_3d_ct_training=False,
        kaggle_download_supported=False,
        notes=(
            "Usable strictly as an external dry-bone morphometry comparison reference, NEVER as equivalent to a labelled 3D CT training cohort.",
        ),
    )

    return {
        rec.dataset_key: rec
        for rec in (medshoulder, totalseg_v2, totalseg_v3, henninger_stl)
    }
