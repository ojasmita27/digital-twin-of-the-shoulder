"""
Deterministic Patient-Specific Anatomy-Aware Evidence Intelligence Engine.

Analyzes persisted patient case artifacts (CT series metadata, segmentation job,
meshes, anatomical landmarks, coordinate registration, bone quality metrics,
morphometric/manual measurements, and clinician verification records) using
strict, rule-based domain logic.

Design principles:
- NEVER fabricates CT findings, anatomical structures, or uncalibrated confidence scores.
- Explicitly distinguishes NOT_CAPTURED (outside CT FOV / missing anatomical extent)
  from NOT_SEGMENTED (captured in CT, no mask/mesh generated) and INSUFFICIENT_EVIDENCE.
- Maps mandatory structural, landmark, scale, and reference-frame dependencies
  for quantitative shoulder morphometry without modifying validated math formulas.
- Fails closed when verifying structures with missing foundational imaging or segmentation.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..models.case import ResearchCase
from ..models.evidence import (
    AnatomicalStructureKey,
    CTCoverageStatus,
    EvidenceAlert,
    EvidenceIntelligenceReport,
    EvidenceQualityIndicators,
    EvidenceStatus,
    EvidenceSummaryCounts,
    MeasurementComputability,
    MeasurementDependencyStatus,
    SegmentationCoverageStatus,
    StructureEvidenceRecord,
    StructureVerificationRequest,
    VerificationState,
)

EVIDENCE_ENGINE_VERSION = "module1-evidence-v1.1.0"
MAX_REVIEW_NOTES_LENGTH = 1000
MAX_TRIGGER_REASON_LENGTH = 120


def sanitize_clinical_text(
    raw: Optional[str],
    *,
    field_name: str = "notes",
    max_length: int = MAX_REVIEW_NOTES_LENGTH,
) -> Optional[str]:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"{field_name} must be a text string.")
    for ch in raw:
        code = ord(ch)
        if code < 32 and ch not in ("\n", "\r", "\t"):
            raise ValueError(f"{field_name} contains unsupported control characters.")
    cleaned = raw.strip()
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} exceeds maximum allowed length of {max_length} characters.")
    return cleaned or None


STRUCTURE_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "key": AnatomicalStructureKey.SCAPULA,
        "label": "Scapula",
        "parentGroup": "scapula",
        "parentStructureKey": None,
        "childStructureKeys": ["glenoid", "acromion", "coracoid_process", "scapular_spine"],
        "isSubstructure": False,
        "anatomyRole": "primary_bone",
        "dependsOnStructures": [],
        "sharedMaskHost": None,
        "meshStructures": ["scapula", "combined"],
        "segTarget": "scapula",
        "requiredLandmarks": ["Scapular spine", "Glenoid center"],
        "preferredLandmarks": ["Acromion", "Coracoid process", "Scapular spine", "Trigonum scapulae"],
        "minZCoverageMm": 85.0,
        "sliceFractionHint": [0.15, 0.85],
    },
    {
        "key": AnatomicalStructureKey.GLENOID,
        "label": "Glenoid",
        "parentGroup": "scapula",
        "parentStructureKey": "scapula",
        "childStructureKeys": ["glenoid_rim"],
        "isSubstructure": True,
        "anatomyRole": "derived_subregion",
        "dependsOnStructures": ["scapula"],
        "sharedMaskHost": "scapula",
        "meshStructures": ["glenoid", "scapula", "combined"],
        "segTarget": "glenoid",
        "requiredLandmarks": ["Glenoid center", "Glenoid superior point", "Glenoid inferior point"],
        "preferredLandmarks": [
            "Glenoid center",
            "Glenoid superior point",
            "Glenoid inferior point",
            "Glenoid anterior point",
            "Glenoid posterior point",
        ],
        "minZCoverageMm": 45.0,
        "sliceFractionHint": [0.35, 0.70],
    },
    {
        "key": AnatomicalStructureKey.HUMERUS,
        "label": "Humerus",
        "parentGroup": "humerus",
        "parentStructureKey": None,
        "childStructureKeys": ["humeral_head"],
        "isSubstructure": False,
        "anatomyRole": "primary_bone",
        "dependsOnStructures": [],
        "sharedMaskHost": None,
        "meshStructures": ["humerus", "combined"],
        "segTarget": "humerus",
        "requiredLandmarks": ["Humeral head center", "Humeral shaft axis"],
        "preferredLandmarks": ["Humeral head center", "Humeral shaft axis"],
        "minZCoverageMm": 95.0,
        "sliceFractionHint": [0.10, 0.85],
    },
    {
        "key": AnatomicalStructureKey.HUMERAL_HEAD,
        "label": "Humeral head",
        "parentGroup": "humerus",
        "parentStructureKey": "humerus",
        "childStructureKeys": [],
        "isSubstructure": True,
        "anatomyRole": "subregion_of_parent_bone",
        "dependsOnStructures": ["humerus"],
        "sharedMaskHost": "humerus",
        "meshStructures": ["humerus", "combined"],
        "segTarget": "humerus",
        "requiredLandmarks": ["Humeral head center"],
        "preferredLandmarks": ["Humeral head center"],
        "minZCoverageMm": 45.0,
        "sliceFractionHint": [0.40, 0.78],
    },
    {
        "key": AnatomicalStructureKey.ACROMION,
        "label": "Acromion",
        "parentGroup": "scapula",
        "parentStructureKey": "scapula",
        "childStructureKeys": [],
        "isSubstructure": True,
        "anatomyRole": "subregion_of_parent_bone",
        "dependsOnStructures": ["scapula"],
        "sharedMaskHost": "scapula",
        "meshStructures": ["scapula", "combined"],
        "segTarget": "scapula",
        "requiredLandmarks": ["Acromion"],
        "preferredLandmarks": ["Acromion", "Scapular spine"],
        "minZCoverageMm": 45.0,
        "sliceFractionHint": [0.65, 0.95],
    },
    {
        "key": AnatomicalStructureKey.CORACOID_PROCESS,
        "label": "Coracoid process",
        "parentGroup": "scapula",
        "parentStructureKey": "scapula",
        "childStructureKeys": [],
        "isSubstructure": True,
        "anatomyRole": "subregion_of_parent_bone",
        "dependsOnStructures": ["scapula"],
        "sharedMaskHost": "scapula",
        "meshStructures": ["scapula", "combined"],
        "segTarget": "scapula",
        "requiredLandmarks": ["Coracoid process"],
        "preferredLandmarks": ["Coracoid process"],
        "minZCoverageMm": 45.0,
        "sliceFractionHint": [0.50, 0.82],
    },
    {
        "key": AnatomicalStructureKey.SCAPULAR_SPINE,
        "label": "Scapular spine",
        "parentGroup": "scapula",
        "parentStructureKey": "scapula",
        "childStructureKeys": [],
        "isSubstructure": True,
        "anatomyRole": "subregion_of_parent_bone",
        "dependsOnStructures": ["scapula"],
        "sharedMaskHost": "scapula",
        "meshStructures": ["scapula", "combined"],
        "segTarget": "scapula",
        "requiredLandmarks": ["Scapular spine"],
        "preferredLandmarks": ["Scapular spine", "Acromion"],
        "minZCoverageMm": 65.0,
        "sliceFractionHint": [0.45, 0.85],
    },
    {
        "key": AnatomicalStructureKey.GLENOID_RIM,
        "label": "Glenoid rim",
        "parentGroup": "scapula",
        "parentStructureKey": "glenoid",
        "childStructureKeys": [],
        "isSubstructure": True,
        "anatomyRole": "subregion_of_parent_bone",
        "dependsOnStructures": ["glenoid", "scapula"],
        "sharedMaskHost": "glenoid",
        "meshStructures": ["glenoid", "scapula"],
        "segTarget": "glenoid",
        "requiredLandmarks": ["Glenoid superior point", "Glenoid inferior point"],
        "preferredLandmarks": [
            "Glenoid center",
            "Glenoid superior point",
            "Glenoid inferior point",
            "Glenoid anterior point",
            "Glenoid posterior point",
        ],
        "minZCoverageMm": 45.0,
        "sliceFractionHint": [0.35, 0.70],
    },
]

MEASUREMENT_SPECS: List[Dict[str, Any]] = [
    {
        "key": "glenoid_version",
        "label": "Glenoid Version (Friedman Axis)",
        "category": "glenoid",
        "valueField": "glenoidVersionDeg",
        "unit": "deg",
        "requiredStructures": [AnatomicalStructureKey.GLENOID, AnatomicalStructureKey.SCAPULA],
        "requiredLandmarks": [
            "Glenoid center",
            "Trigonum scapulae",
            "Glenoid anterior point",
            "Glenoid posterior point",
        ],
        "requiredReferenceFrame": "Mid-glenoid axial plane + Friedman scapular body axis (Trigonum Scapulae -> Glenoid Center + Anterior/Posterior rim, DICOM LPS / verified mm mesh)",
    },
    {
        "key": "glenoid_inclination",
        "label": "Glenoid Inclination (Beta Angle)",
        "category": "glenoid",
        "valueField": "glenoidInclinationDeg",
        "unit": "deg",
        "requiredStructures": [
            AnatomicalStructureKey.GLENOID,
            AnatomicalStructureKey.GLENOID_RIM,
            AnatomicalStructureKey.SCAPULAR_SPINE,
        ],
        "requiredLandmarks": ["Glenoid superior point", "Glenoid inferior point", "Supraspinatus fossa"],
        "alwaysNeedsReview": True,
        "experimentalProtocolNote": "Maurer beta inclination is an experimental 3D surrogate requiring validated supraspinatus fossa landmarks and clinician review.",
        "requiredReferenceFrame": "Reformatted scapular coronal plane + supraspinatus fossa floor line (Maurer beta)",
    },
    {
        "key": "glenoid_height",
        "label": "Glenoid Height (S-I)",
        "category": "glenoid",
        "valueField": "glenoidHeightMm",
        "unit": "mm",
        "requiredStructures": [AnatomicalStructureKey.GLENOID, AnatomicalStructureKey.GLENOID_RIM],
        "requiredLandmarks": ["Glenoid superior point", "Glenoid inferior point"],
        "requiredReferenceFrame": "Verified metric scale (mm)",
    },
    {
        "key": "glenoid_width",
        "label": "Glenoid Width (A-P)",
        "category": "glenoid",
        "valueField": "glenoidWidthMm",
        "unit": "mm",
        "requiredStructures": [AnatomicalStructureKey.GLENOID, AnatomicalStructureKey.GLENOID_RIM],
        "requiredLandmarks": ["Glenoid center", "Glenoid anterior point", "Glenoid posterior point"],
        "requiredReferenceFrame": "Mid-glenoid axial equator + verified metric scale (mm)",
    },
    {
        "key": "glenoid_subchondral_depth",
        "label": "Glenoid Subchondral Vault Depth",
        "category": "glenoid",
        "valueField": "glenoidSubchondralDepthMm",
        "unit": "mm",
        "requiredStructures": [AnatomicalStructureKey.GLENOID, AnatomicalStructureKey.SCAPULA],
        "requiredLandmarks": ["Glenoid center", "Glenoid superior point", "Glenoid inferior point"],
        "requiredReferenceFrame": "3D glenoid cortical surface + verified metric scale (mm)",
    },
    {
        "key": "walch_classification",
        "label": "Walch Glenoid Morphology",
        "category": "glenoid",
        "valueField": "walchClassification",
        "unit": "class",
        "requiredStructures": [
            AnatomicalStructureKey.GLENOID,
            AnatomicalStructureKey.GLENOID_RIM,
            AnatomicalStructureKey.SCAPULA,
            AnatomicalStructureKey.HUMERAL_HEAD,
        ],
        "requiredLandmarks": ["Glenoid center", "Trigonum scapulae", "Humeral head center"],
        "algorithmicGated": True,
        "requiredReferenceFrame": "Axial mid-glenoid plane + paleoglenoid/neoglenoid facet & native joint-line erosion review",
    },
    {
        "key": "humeral_head_diameter",
        "label": "Humeral Head Diameter",
        "category": "humerus",
        "valueField": "humeralHeadDiameterMm",
        "unit": "mm",
        "requiredStructures": [AnatomicalStructureKey.HUMERUS, AnatomicalStructureKey.HUMERAL_HEAD],
        "requiredLandmarks": ["Humeral head center"],
        "requiredReferenceFrame": "3D articular surface sphere fit + verified metric scale (mm)",
    },
    {
        "key": "humeral_neck_shaft_angle",
        "label": "Humeral Neck-Shaft Angle",
        "category": "humerus",
        "valueField": "humeralNeckShaftAngleDeg",
        "unit": "deg",
        "requiredStructures": [AnatomicalStructureKey.HUMERUS, AnatomicalStructureKey.HUMERAL_HEAD],
        "requiredLandmarks": ["Humeral head center", "Humeral shaft axis"],
        "requiredReferenceFrame": "Humeral anatomical neck plane + proximal diaphyseal shaft axis",
    },
    {
        "key": "humeral_retroversion",
        "label": "Humeral Retroversion",
        "category": "humerus",
        "valueField": "humeralRetroversionDeg",
        "unit": "deg",
        "requiredStructures": [AnatomicalStructureKey.HUMERUS, AnatomicalStructureKey.HUMERAL_HEAD],
        "requiredLandmarks": ["Humeral head center", "Humeral shaft axis", "Distal transepicondylar axis"],
        "requiresDistalHumerusFov": True,
        "requiredReferenceFrame": "Humeral head axis relative to distal transepicondylar elbow axis",
    },
    {
        "key": "humeral_head_offset",
        "label": "Humeral Head Offset",
        "category": "humerus",
        "valueField": "humeralHeadOffsetMm",
        "unit": "mm",
        "requiredStructures": [AnatomicalStructureKey.HUMERUS, AnatomicalStructureKey.HUMERAL_HEAD],
        "requiredLandmarks": ["Humeral head center", "Humeral shaft axis"],
        "requiredReferenceFrame": "Proximal diaphyseal intramedullary axis + verified metric scale (mm)",
    },
]

_LANDMARK_SYNONYMS: Dict[str, List[str]] = {
    "glenoid center": ["glenoid center", "glenoid_center", "glenoid centroid"],
    "glenoid superior point": ["glenoid superior point", "superior glenoid", "glenoid superior", "supraglenoid tubercle"],
    "glenoid inferior point": ["glenoid inferior point", "inferior glenoid", "glenoid inferior", "infraglenoid tubercle"],
    "glenoid anterior point": ["glenoid anterior point", "glenoid_anterior", "anterior glenoid", "glenoid anterior", "anterior rim"],
    "glenoid posterior point": ["glenoid posterior point", "glenoid_posterior", "posterior glenoid", "glenoid posterior", "posterior rim"],
    "acromion": ["acromion", "acromion lateral edge", "acromial angle", "acromion tip"],
    "coracoid process": ["coracoid process", "coracoid process apex", "coracoid tip", "coracoid"],
    "scapular spine": ["scapular spine", "medial scapular spine"],
    "trigonum scapulae": ["trigonum scapulae", "trigonum_scapulae", "trigonum spinae"],
    "supraspinatus fossa": ["supraspinatus fossa", "supraspinatus_fossa", "supraspinatus fossa medial", "supraspinatus fossa lateral"],
    "humeral head center": ["humeral head center", "humeral_head_center", "head center"],
    "humeral shaft axis": ["humeral shaft axis", "humeral diaphysis", "shaft axis"],
    "distal transepicondylar axis": ["transepicondylar", "epicondylar axis", "medial epicondyle", "lateral epicondyle"],
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_dict(value: Any) -> Dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if hasattr(value, "dict"):
        return value.dict()
    return dict(value)


def _latest_meshes_by_id(meshes: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Map the current (latest) mesh id per bone structure so multi-bone landmarks stay valid."""
    patient_meshes = [m for m in meshes if isinstance(m, dict) and not m.get("isDemoMesh")]
    source = patient_meshes if patient_meshes else [m for m in meshes if isinstance(m, dict)]
    by_structure: Dict[str, Dict[str, Any]] = {}
    for m in source:
        struct_key = str(m.get("structure") or "combined")
        by_structure[struct_key] = m
    return {
        str(m.get("id")): m
        for m in by_structure.values()
        if m.get("id")
    }


def _match_landmark(
    landmarks: List[Dict[str, Any]],
    expected_name: str,
    active_meshes_by_id: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    key = expected_name.strip().lower()
    synonyms = _LANDMARK_SYNONYMS.get(key, [key])
    matched: List[Dict[str, Any]] = []
    for lm in landmarks:
        if not isinstance(lm, dict):
            continue
        lm_name = str(lm.get("name") or "").strip().lower()
        if any(syn in lm_name for syn in synonyms):
            is_stale = False
            lm_model_id = lm.get("modelId")
            if active_meshes_by_id and lm_model_id:
                current_mesh = active_meshes_by_id.get(str(lm_model_id))
                if current_mesh is None or lm.get("modelVersion", 1) != current_mesh.get("version", 1):
                    is_stale = True
            lm_copy = dict(lm)
            lm_copy["_isStale"] = is_stale
            matched.append(lm_copy)
    return matched


def _select_active_mesh(meshes: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    patient_meshes = [m for m in meshes if isinstance(m, dict) and not m.get("isDemoMesh")]
    if patient_meshes:
        return patient_meshes[-1]
    return meshes[-1] if meshes and isinstance(meshes[-1], dict) else None


def _compute_ct_coverage(
    spec: Dict[str, Any],
    imaging: Dict[str, Any],
    override: Dict[str, Any],
    has_patient_mesh: bool,
    has_active_landmarks: bool,
) -> Tuple[CTCoverageStatus, List[str], List[str], Optional[Dict[str, Any]]]:
    """Determine CT capture & coverage status for one anatomical structure."""
    override_cov = override.get("ctCoverageOverride")
    notes: List[str] = []
    warnings: List[str] = []

    slice_count = int(imaging.get("sliceCount") or 0) if imaging else 0
    z_cov = imaging.get("zCoverageMm")
    z_cov_f = float(z_cov) if isinstance(z_cov, (int, float)) else None
    raw_vol = imaging.get("isVolumetricSeries") if imaging else None
    is_volumetric = (slice_count > 1) if raw_vol is None else bool(raw_vol)
    has_gaps = bool(imaging.get("hasGaps")) if imaging else False
    gap_warnings = [str(w) for w in (imaging.get("gapWarnings") or [])] if imaging else []

    lo_frac, hi_frac = spec.get("sliceFractionHint", [0.1, 0.9])
    slice_range_hint = None
    if slice_count > 1:
        slice_range_hint = {
            "estimatedStartSlice": max(1, int(round(lo_frac * slice_count))),
            "estimatedEndSlice": max(1, min(slice_count, int(round(hi_frac * slice_count)))),
            "totalSlices": slice_count,
        }

    # Explicit user / QC annotation of FOV truncation
    if override_cov == CTCoverageStatus.NOT_CAPTURED.value:
        warnings.append("Structure explicitly marked as outside CT field of view / not captured in scan.")
        return CTCoverageStatus.NOT_CAPTURED, warnings, notes, slice_range_hint
    if override_cov == CTCoverageStatus.PARTIALLY_CAPTURED.value:
        warnings.append("Structure marked as partially captured near CT scan field-of-view boundary.")
        return CTCoverageStatus.PARTIALLY_CAPTURED, warnings, notes, slice_range_hint

    if not imaging or slice_count <= 0:
        warnings.append("No CT DICOM series uploaded for this patient case.")
        return CTCoverageStatus.NO_IMAGING_DATA, warnings, notes, slice_range_hint

    notes.append(f"CT Series ({slice_count} slice{'s' if slice_count != 1 else ''})")

    # Explicit FOV bounds check if zCoverageMm is recorded
    min_z = float(spec.get("minZCoverageMm") or 45.0)
    if slice_count <= 1 or not is_volumetric:
        warnings.append("Single-slice / non-volumetric CT acquisition cannot capture full 3D anatomical extent.")
        return CTCoverageStatus.PARTIALLY_CAPTURED, warnings, notes, slice_range_hint

    if z_cov_f is not None and z_cov_f < 20.0 and not has_patient_mesh and not has_active_landmarks:
        warnings.append(
            f"CT Z-coverage ({z_cov_f:.1f} mm) is severely truncated and lacks sufficient volumetric FOV for {spec['label']}."
        )
        return CTCoverageStatus.NOT_CAPTURED, warnings, notes, slice_range_hint

    if z_cov_f is not None and z_cov_f < min_z:
        warnings.append(
            f"CT Z-coverage ({z_cov_f:.1f} mm) is below recommended {min_z:.0f} mm span for complete {spec['label']} coverage."
        )
        return CTCoverageStatus.PARTIALLY_CAPTURED, warnings, notes, slice_range_hint

    if has_gaps:
        warnings.append("CT series contains inter-slice spacing gaps: " + ("; ".join(gap_warnings[:2]) or "check slice continuity."))
        return CTCoverageStatus.PARTIALLY_CAPTURED, warnings, notes, slice_range_hint

    return CTCoverageStatus.CAPTURED, warnings, notes, slice_range_hint


def _compute_segmentation_coverage(
    spec: Dict[str, Any],
    case: ResearchCase,
    seg_job: Dict[str, Any],
    meshes: List[Dict[str, Any]],
) -> Tuple[SegmentationCoverageStatus, List[str], List[str], bool, Optional[str], Optional[str], Optional[Dict[str, Any]]]:
    """Evaluate persisted segmentation mask & mesh evidence for a structure."""
    key = spec["key"]
    seg_target = spec["segTarget"]
    anatomy_role = spec.get("anatomyRole", "primary_bone")
    shared_host = spec.get("sharedMaskHost")
    mesh_targets = set(spec["meshStructures"])
    issues: List[str] = []
    sources: List[str] = []
    needs_review = False
    shared_with: Optional[str] = None
    sharing_note: Optional[str] = None
    resolved_mesh: Optional[Dict[str, Any]] = None

    patient_meshes = [m for m in meshes if isinstance(m, dict) and not m.get("isDemoMesh")]
    demo_meshes = [m for m in meshes if isinstance(m, dict) and m.get("isDemoMesh")]

    matching_patient_meshes = [m for m in patient_meshes if m.get("structure") in mesh_targets]
    separated_meshes = [
        m for m in patient_meshes
        if (
            (m.get("structure") == "glenoid" if key in (AnatomicalStructureKey.GLENOID, AnatomicalStructureKey.GLENOID_RIM) else m.get("structure") in mesh_targets)
            and m.get("structure") != "combined"
        )
    ]

    seg_status = str(seg_job.get("status") or "") if seg_job else ""
    targets_requested = set(seg_job.get("targetStructures") or []) if seg_job else set()
    recon_status = str(seg_job.get("reconstructionStatus") or "") if seg_job else ""

    scapula_vox = int(seg_job.get("scapulaVoxelCount") or 0) if seg_job else 0
    humerus_vox = int(seg_job.get("humerusVoxelCount") or 0) if seg_job else 0
    glenoid_vox = int(seg_job.get("glenoidVoxelCount") or 0) if seg_job else 0
    total_vox = int(seg_job.get("voxelCount") or 0) if seg_job else 0

    has_target_voxels = False
    if seg_target == "scapula":
        has_target_voxels = scapula_vox > 0 or (total_vox > 0 and "scapula" in targets_requested)
    elif seg_target == "humerus":
        has_target_voxels = humerus_vox > 0 or (total_vox > 0 and "humerus" in targets_requested)
    elif seg_target == "glenoid":
        has_target_voxels = glenoid_vox > 0 or (
            key == AnatomicalStructureKey.GLENOID and ("glenoid" in targets_requested or scapula_vox > 0)
        )

    if seg_job and seg_status == "completed":
        sources.append(f"Segmentation v{seg_job.get('version', 1)} ({seg_job.get('modelName', 'threshold-hu')})")
        if seg_job.get("isManuallyCorrected"):
            sources.append("Manually corrected mask")
        if recon_status == "outdated":
            needs_review = True
            issues.append("Segmentation mask was edited after the 3D mesh was built; rebuild mesh before relying on geometry.")
            return (
                SegmentationCoverageStatus.OUTDATED_NEEDS_REBUILD,
                issues,
                sources,
                needs_review,
                shared_host,
                f"Sub-region shares {shared_host} mask (pending mesh rebuild)." if shared_host else None,
                separated_meshes[-1] if separated_meshes else (matching_patient_meshes[-1] if matching_patient_meshes else None),
            )

    # Separation & glenoid review flags
    if seg_job:
        sep_status = seg_job.get("separationStatus")
        overlap_vox = int(seg_job.get("overlapVoxelCount") or 0)
        if sep_status == "manual_review_required" or overlap_vox > 0:
            if spec["parentGroup"] in ("scapula", "humerus"):
                needs_review = True
                issues.append(
                    f"Bone separation requires manual review (overlap voxels: {overlap_vox})."
                )
        if key in (AnatomicalStructureKey.GLENOID, AnatomicalStructureKey.GLENOID_RIM):
            if seg_job.get("glenoidStatus") == "manual_review_required":
                needs_review = True
                issues.append("Glenoid subregion is heuristically derived from scapular CT geometry and requires manual verification.")

    if separated_meshes:
        latest = separated_meshes[-1]
        resolved_mesh = latest
        mesh_struct = str(latest.get("structure") or spec["segTarget"])
        if anatomy_role == "subregion_of_parent_bone" and mesh_struct != key.value:
            shared_with = mesh_struct
            sharing_note = (
                f"No dedicated standalone {spec['label'].lower()} mask exists; "
                f"assessed on the separated {mesh_struct} surface mesh paired with anatomical landmarks."
            )
            sources.append(
                f"Shared {mesh_struct} surface mesh (v{latest.get('version', 1)}, {latest.get('vertexCount', 0)} verts; sub-region not independently masked)"
            )
        else:
            sources.append(f"Mesh ({mesh_struct}, v{latest.get('version', 1)}, {latest.get('vertexCount', 0)} verts)")
        if latest.get("unitVerified") is False or (latest.get("unit") in (None, "unknown")):
            needs_review = True
            issues.append(f"Mesh metric unit is unverified ({latest.get('unit') or 'unknown'}).")
        return SegmentationCoverageStatus.SEGMENTED_SEPARATED, issues, sources, needs_review, shared_with, sharing_note, resolved_mesh

    if matching_patient_meshes:
        latest = matching_patient_meshes[-1]
        resolved_mesh = latest
        mesh_struct = str(latest.get("structure") or "combined")
        shared_with = mesh_struct if mesh_struct != key.value else None
        sharing_note = (
            f"Derived from {mesh_struct} surface mesh without standalone {spec['label'].lower()} separation."
            if shared_with
            else None
        )
        sources.append(f"Parent/combined patient mesh ({latest.get('filename', 'mesh')}, v{latest.get('version', 1)})")
        if latest.get("unitVerified") is False or (latest.get("unit") in (None, "unknown")):
            needs_review = True
            issues.append(f"Mesh metric unit is unverified ({latest.get('unit') or 'unknown'}).")
        if seg_target != "combined":
            needs_review = True
            issues.append(f"No dedicated separated {spec['label'].lower()} mesh exists; derived from {mesh_struct} surface.")
        return SegmentationCoverageStatus.SEGMENTED_COMBINED, issues, sources, needs_review, shared_with, sharing_note, resolved_mesh

    if has_target_voxels and seg_status == "completed":
        if shared_host:
            shared_with = shared_host
            sharing_note = f"Relies on {shared_host} voxel mask pending 3D surface reconstruction."
        issues.append(f"{spec['label']} voxel mask exists, but a 3D surface mesh has not been reconstructed yet.")
        return SegmentationCoverageStatus.MASK_ONLY_NO_MESH, issues, sources, needs_review, shared_with, sharing_note, None

    if case.isDemo and demo_meshes:
        matching_demo = [m for m in demo_meshes if m.get("structure") in mesh_targets or m.get("structure") == "scapula"]
        if matching_demo:
            resolved_mesh = matching_demo[0]
            shared_with = str(matching_demo[0].get("structure") or "demo")
            sharing_note = "Synthetic DEMO reference mesh (not derived from patient CT voxels)."
            sources.append(f"DEMO Reference Mesh ({matching_demo[0].get('filename')})")
            needs_review = True
            issues.append("Uses synthetic DEMO baseline geometry rather than segmented patient DICOM voxels.")
            return SegmentationCoverageStatus.SEGMENTED_COMBINED, issues, sources, needs_review, shared_with, sharing_note, resolved_mesh

    issues.append(f"{spec['label']} has not been segmented or meshed.")
    return SegmentationCoverageStatus.NOT_SEGMENTED, issues, sources, needs_review, None, None, None


def _build_structure_evidence_snapshot(
    spec: Dict[str, Any],
    imaging: Dict[str, Any],
    seg_job: Dict[str, Any],
    struct_mesh: Optional[Dict[str, Any]],
    active_landmarks: List[Dict[str, Any]],
    registration: Dict[str, Any],
    ct_coverage_override: Optional[str],
) -> Dict[str, Any]:
    orientation_val = _as_dict(imaging.get("orientationValidation")) if imaging else {}
    spacing_val = _as_dict(imaging.get("spacingValidation")) if imaging else {}
    return {
        "structureKey": spec["key"].value,
        "seriesInstanceUid": imaging.get("seriesInstanceUid") if imaging else None,
        "sliceCount": int(imaging.get("sliceCount") or 0) if imaging else 0,
        "zCoverageMm": imaging.get("zCoverageMm") if imaging else None,
        "orientationValid": orientation_val.get("valid") if "valid" in orientation_val else None,
        "spacingValid": spacing_val.get("valid") if "valid" in spacing_val else None,
        "segJobId": seg_job.get("jobId") if seg_job else None,
        "segVersion": seg_job.get("version") if seg_job else None,
        "segReconStatus": seg_job.get("reconstructionStatus") if seg_job else None,
        "meshId": struct_mesh.get("id") if struct_mesh else None,
        "meshVersion": struct_mesh.get("version") if struct_mesh else None,
        "meshSha256": struct_mesh.get("sha256") if struct_mesh else None,
        "meshUnitVerified": struct_mesh.get("unitVerified") if struct_mesh else None,
        "landmarks": sorted(
            [
                [
                    str(lm.get("id") or ""),
                    str(lm.get("name") or ""),
                    str(lm.get("updatedAt") or lm.get("createdAt") or ""),
                    str(lm.get("modelVersion") or 1),
                    str(lm.get("verificationStatus") or "unverified"),
                    [round(float(c), 3) for c in (lm.get("coordinatesMm") or []) if isinstance(c, (int, float))],
                ]
                for lm in active_landmarks
            ]
        ),
        "registrationStatus": registration.get("status") if registration else None,
        "ctCoverageOverride": ct_coverage_override,
    }


def _describe_snapshot_drift(
    verified_snapshot: Dict[str, Any],
    current_snapshot: Dict[str, Any],
) -> Optional[str]:
    def _norm_lms(items: Any) -> List[List[Any]]:
        out: List[List[Any]] = []
        for it in (items or []):
            row = list(it)
            if len(row) > 5 and isinstance(row[5], tuple):
                row[5] = list(row[5])
            out.append(row)
        return out

    changed: List[str] = []
    if verified_snapshot.get("seriesInstanceUid") != current_snapshot.get("seriesInstanceUid") or verified_snapshot.get("sliceCount") != current_snapshot.get("sliceCount"):
        changed.append("CT series updated")
    if verified_snapshot.get("segJobId") != current_snapshot.get("segJobId") or verified_snapshot.get("segVersion") != current_snapshot.get("segVersion"):
        changed.append("segmentation updated")
    if verified_snapshot.get("meshId") != current_snapshot.get("meshId") or verified_snapshot.get("meshVersion") != current_snapshot.get("meshVersion") or verified_snapshot.get("meshSha256") != current_snapshot.get("meshSha256"):
        changed.append("3D mesh updated")
    if _norm_lms(verified_snapshot.get("landmarks")) != _norm_lms(current_snapshot.get("landmarks")):
        changed.append("anatomical landmarks modified")
    if verified_snapshot.get("registrationStatus") != current_snapshot.get("registrationStatus"):
        changed.append("coordinate registration changed")
    if verified_snapshot.get("orientationValid") != current_snapshot.get("orientationValid") or verified_snapshot.get("spacingValid") != current_snapshot.get("spacingValid"):
        changed.append("CT geometry validation changed")
    if not changed:
        return None
    return "Previously verified evidence became stale after " + ", ".join(changed) + ". Re-verification required."


def mark_evidence_stale_on_mutation(
    case: Any,
    reason: str,
) -> Dict[str, Any]:
    """
    Preserve clinician audit history while invalidating prior VERIFIED sign-offs
    after CT, segmentation, mesh, landmark, or registration mutations.
    """
    now_iso = _utc_now_iso()
    existing_state = _as_dict(getattr(case, "evidenceIntelligence", None))
    overrides = _as_dict(existing_state.get("structureOverrides"))
    updated_overrides: Dict[str, Any] = {}
    for key, raw_ov in overrides.items():
        ov = dict(_as_dict(raw_ov))
        if ov.get("verificationStatus") == VerificationState.VERIFIED.value:
            ov["verificationStatus"] = VerificationState.NEEDS_MANUAL_REVIEW.value
            ov["staleReason"] = reason
            ov["invalidatedAt"] = now_iso
        updated_overrides[key] = ov

    return {
        **existing_state,
        "processingVersion": EVIDENCE_ENGINE_VERSION,
        "overallReadiness": "STALE_NEEDS_REEVALUATION",
        "invalidatedByMutation": True,
        "lastMutationReason": reason,
        "lastMutationAt": now_iso,
        "structureOverrides": updated_overrides,
    }


def evaluate_case_evidence(
    case: ResearchCase,
    audit_history_count: int = 0,
) -> EvidenceIntelligenceReport:
    """
    Deterministically evaluate patient-specific anatomical evidence across
    all 8 core shoulder structures and map morphometric measurement dependencies.
    """
    now_iso = _utc_now_iso()
    imaging = _as_dict(getattr(case, "imaging", None))
    seg_job = _as_dict(getattr(case, "segmentationJob", None))
    meshes = [m if isinstance(m, dict) else _as_dict(m) for m in (getattr(case, "meshes", None) or [])]
    landmarks = [lm if isinstance(lm, dict) else _as_dict(lm) for lm in (getattr(case, "landmarks", None) or [])]
    measurements = _as_dict(getattr(case, "measurements", None))
    bone_quality = _as_dict(getattr(case, "boneQualityMetrics", None))
    registration = _as_dict(getattr(case, "registration", None))
    persisted_state = _as_dict(getattr(case, "evidenceIntelligence", None))
    overrides_by_key: Dict[str, Dict[str, Any]] = _as_dict(persisted_state.get("structureOverrides"))

    active_mesh = _select_active_mesh(meshes)
    active_meshes_by_id = _latest_meshes_by_id(meshes)
    patient_meshes = [m for m in meshes if isinstance(m, dict) and not m.get("isDemoMesh")]
    has_any_patient_mesh = len(patient_meshes) > 0

    orientation_val = _as_dict(imaging.get("orientationValidation"))
    spacing_val = _as_dict(imaging.get("spacingValidation"))
    ct_orientation_valid: Optional[bool] = (
        bool(orientation_val.get("valid"))
        if orientation_val and "valid" in orientation_val
        else None
    )
    ct_spacing_valid: Optional[bool] = (
        bool(spacing_val.get("valid"))
        if spacing_val and "valid" in spacing_val
        else None
    )
    ct_geometry_invalid = bool(
        imaging
        and int(imaging.get("sliceCount") or 0) > 0
        and (ct_orientation_valid is False or ct_spacing_valid is False)
    )

    structure_records: List[StructureEvidenceRecord] = []
    alerts: List[EvidenceAlert] = []
    if ct_geometry_invalid:
        geom_problems: List[str] = []
        if ct_orientation_valid is False:
            geom_problems.append("invalid DICOM orientation cosines")
        if ct_spacing_valid is False:
            geom_problems.append("invalid pixel/slice spacing")
        alerts.append(
            EvidenceAlert(
                severity="critical",
                code="INVALID_CT_GEOMETRY",
                message=(
                    "DICOM CT geometry validation failed ("
                    + " and ".join(geom_problems)
                    + "). Anatomical verification and quantitative measurements are blocked until imaging headers are repaired."
                ),
            )
        )

    for spec in STRUCTURE_DEFINITIONS:
        key: AnatomicalStructureKey = spec["key"]
        key_str = key.value
        override = _as_dict(overrides_by_key.get(key_str))

        # Match landmarks for this structure
        matched_landmarks: List[Dict[str, Any]] = []
        missing_landmarks: List[str] = []
        active_matched: List[Dict[str, Any]] = []
        stale_matched: List[Dict[str, Any]] = []
        unverified_landmarks: List[str] = []

        for req_lm in spec["requiredLandmarks"]:
            hits = _match_landmark(landmarks, req_lm, active_meshes_by_id)
            if not hits:
                missing_landmarks.append(req_lm)
            else:
                matched_landmarks.extend(hits)
                for h in hits:
                    if h.get("_isStale"):
                        stale_matched.append(h)
                    else:
                        active_matched.append(h)
                        if h.get("verificationStatus") != "verified":
                            unverified_landmarks.append(str(h.get("name") or req_lm))

        # Additional landmarks associated via parent structure label
        if key_str in ("scapula", "glenoid", "humerus", "humeral_head"):
            for lm in landmarks:
                if lm.get("structure") == spec["parentGroup"] and lm not in matched_landmarks:
                    lm_model_id = lm.get("modelId")
                    current_mesh = active_meshes_by_id.get(str(lm_model_id)) if lm_model_id else None
                    is_stale = bool(
                        active_meshes_by_id
                        and lm_model_id
                        and (current_mesh is None or lm.get("modelVersion", 1) != current_mesh.get("version", 1))
                    )
                    if not is_stale and lm.get("name") not in [a.get("name") for a in active_matched]:
                        active_matched.append(lm)

        # Evaluate CT coverage & Segmentation coverage
        ct_status, ct_warnings, ct_sources, slice_range_hint = _compute_ct_coverage(
            spec=spec,
            imaging=imaging,
            override=override,
            has_patient_mesh=has_any_patient_mesh,
            has_active_landmarks=len(active_matched) > 0,
        )
        seg_status, seg_issues, seg_sources, seg_review_flag, shared_with, sharing_note, resolved_struct_mesh = _compute_segmentation_coverage(
            spec=spec,
            case=case,
            seg_job=seg_job,
            meshes=meshes,
        )

        # Quality indicators
        struct_mesh = resolved_struct_mesh or next(
            (m for m in reversed(patient_meshes) if m.get("structure") in spec["meshStructures"]),
            active_mesh,
        )
        unit_verified = struct_mesh.get("unitVerified") if struct_mesh else None
        coord_unit = struct_mesh.get("unit") if struct_mesh else None
        bq_group = _as_dict(bone_quality.get(spec["parentGroup"])) if bone_quality else {}
        mesh_quality_notes: List[str] = []
        if struct_mesh and isinstance(struct_mesh.get("qualityChecks"), dict):
            qc = struct_mesh["qualityChecks"]
            if qc.get("watertight") is False:
                mesh_quality_notes.append(f"Non-watertight surface ({qc.get('boundaryEdgeCount', '?')} boundary edges)")
        if registration and registration.get("status") == "invalidated":
            mesh_quality_notes.append("Coordinate registration invalidated after model update.")

        quality_indicators = EvidenceQualityIndicators(
            hasCtVolume=bool(imaging and int(imaging.get("sliceCount") or 0) > 0),
            isVolumetricSeries=((int(imaging.get("sliceCount") or 0) > 1) if imaging.get("isVolumetricSeries") is None else bool(imaging.get("isVolumetricSeries"))) if imaging else False,
            sliceCount=int(imaging.get("sliceCount") or 0) if imaging else 0,
            sliceThicknessMm=imaging.get("sliceThicknessMm") if imaging else None,
            sliceSpacingMm=imaging.get("sliceSpacingMm") if imaging else None,
            zCoverageMm=imaging.get("zCoverageMm") if imaging else None,
            hasGaps=bool(imaging.get("hasGaps")) if imaging else False,
            gapWarnings=[str(w) for w in (imaging.get("gapWarnings") or [])] if imaging else [],
            coordinateSystem=imaging.get("coordinateSystem") if imaging else None,
            orientationValid=ct_orientation_valid,
            spacingValid=ct_spacing_valid,
            unitVerified=unit_verified,
            coordinateUnit=coord_unit,
            separationStatus=seg_job.get("separationStatus") if seg_job else None,
            overlapVoxelCount=seg_job.get("overlapVoxelCount") if seg_job else None,
            reconstructionStatus=seg_job.get("reconstructionStatus") if seg_job else None,
            boneQualityCalibrated=bone_quality.get("calibrated") if bone_quality else None,
            meanHu=bq_group.get("meanHu") if bq_group else None,
            meshQualityNotes=mesh_quality_notes,
        )

        current_snapshot = _build_structure_evidence_snapshot(
            spec=spec,
            imaging=imaging,
            seg_job=seg_job,
            struct_mesh=struct_mesh,
            active_landmarks=active_matched,
            registration=registration,
            ct_coverage_override=override.get("ctCoverageOverride"),
        )
        source_version_summary = {
            "seriesInstanceUid": current_snapshot.get("seriesInstanceUid"),
            "segmentationVersion": current_snapshot.get("segVersion"),
            "meshId": current_snapshot.get("meshId"),
            "meshVersion": current_snapshot.get("meshVersion"),
            "meshStructure": struct_mesh.get("structure") if struct_mesh else None,
            "activeLandmarkCount": len(active_matched),
        }

        # Combine evidence provenance sources & missing requirements
        evidence_sources = list(dict.fromkeys(ct_sources + seg_sources))
        if active_matched:
            evidence_sources.append(f"{len(active_matched)} active anatomical landmark(s)")
        if bq_group:
            evidence_sources.append("Regional CT attenuation (HU) profile")

        missing_requirements: List[str] = []
        if ct_geometry_invalid:
            if ct_orientation_valid is False:
                missing_requirements.append("Valid DICOM orientation cosines (ImageOrientationPatient).")
            if ct_spacing_valid is False:
                missing_requirements.append("Valid positive DICOM pixel/slice spacing metadata.")
        if ct_status == CTCoverageStatus.NO_IMAGING_DATA and not has_any_patient_mesh and not case.isDemo:
            missing_requirements.append("Patient CT DICOM series has not been imported.")
        elif ct_status == CTCoverageStatus.NOT_CAPTURED:
            missing_requirements.append(f"{spec['label']} lies outside the captured CT field of view.")
        elif ct_status == CTCoverageStatus.PARTIALLY_CAPTURED:
            missing_requirements.extend(ct_warnings)

        if seg_status == SegmentationCoverageStatus.NOT_SEGMENTED and ct_status != CTCoverageStatus.NOT_CAPTURED:
            missing_requirements.append(f"No segmentation mask or 3D surface mesh exists for {spec['label']}.")
        elif seg_status in (SegmentationCoverageStatus.MASK_ONLY_NO_MESH, SegmentationCoverageStatus.OUTDATED_NEEDS_REBUILD):
            missing_requirements.extend(seg_issues)
        elif seg_review_flag:
            missing_requirements.extend(seg_issues)

        for m_lm in missing_landmarks:
            missing_requirements.append(f"Missing landmark: {m_lm}")
        if stale_matched:
            missing_requirements.append(f"{len(stale_matched)} landmark(s) belong to an outdated model version.")

        # Determine verification state and check snapshot drift
        manual_action = override.get("verificationStatus")
        verification_stale_reason: Optional[str] = override.get("staleReason")
        if manual_action == VerificationState.VERIFIED.value:
            verified_snapshot = _as_dict(override.get("verifiedSnapshot"))
            if verified_snapshot:
                drift = _describe_snapshot_drift(verified_snapshot, current_snapshot)
                if drift:
                    verification_stale_reason = drift
            elif persisted_state.get("invalidatedByMutation"):
                verification_stale_reason = (
                    f"Previously verified evidence invalidated after update: "
                    f"{persisted_state.get('lastMutationReason') or 'case geometry updated'}."
                )

        if manual_action == VerificationState.VERIFIED.value and not verification_stale_reason and not ct_geometry_invalid:
            verification_state = VerificationState.VERIFIED
        elif manual_action == VerificationState.VERIFIED.value and (verification_stale_reason or ct_geometry_invalid):
            verification_state = VerificationState.NEEDS_MANUAL_REVIEW
        elif manual_action == VerificationState.NEEDS_MANUAL_REVIEW.value:
            verification_state = VerificationState.NEEDS_MANUAL_REVIEW
        elif manual_action == VerificationState.REJECTED.value:
            verification_state = VerificationState.REJECTED
        elif unverified_landmarks or seg_review_flag or case.isDemo:
            verification_state = VerificationState.NEEDS_MANUAL_REVIEW if (seg_review_flag or case.isDemo) else VerificationState.UNVERIFIED
        else:
            verification_state = VerificationState.UNVERIFIED

        # Deterministic 7-status evaluation rules
        status: EvidenceStatus
        rationale: str
        next_action: Optional[str] = None

        if ct_geometry_invalid:
            status = EvidenceStatus.INSUFFICIENT_EVIDENCE
            rationale = (
                f"CT imaging geometry metadata is invalid for {spec['label']} "
                "(orientation or voxel spacing validation failed)."
            )
            next_action = "Re-export and re-upload valid DICOM CT series with intact orientation and spacing headers."
        elif ct_status == CTCoverageStatus.NOT_CAPTURED:
            status = EvidenceStatus.NOT_CAPTURED
            rationale = (
                f"{spec['label']} was not captured within the scanned CT field of view "
                "(distinct from failed segmentation or anatomical absence)."
            )
            next_action = "Acquire wider-FOV CT scan or confirm anatomical exclusion in manual review."
        elif verification_state == VerificationState.REJECTED:
            status = EvidenceStatus.INSUFFICIENT_EVIDENCE
            rationale = f"Evidence for {spec['label']} was explicitly rejected during manual verification."
            next_action = "Re-segment structure or upload corrected CT/mesh geometry."
        elif ct_status == CTCoverageStatus.NO_IMAGING_DATA and not has_any_patient_mesh and not active_matched and not case.isDemo:
            status = EvidenceStatus.INSUFFICIENT_EVIDENCE
            rationale = f"No CT imaging series, 3D mesh, or anatomical landmarks exist for {spec['label']}."
            next_action = "Import multi-slice shoulder CT DICOM series in CT Imaging."
        elif (
            ct_status in (CTCoverageStatus.CAPTURED, CTCoverageStatus.PARTIALLY_CAPTURED, CTCoverageStatus.NO_IMAGING_DATA)
            and seg_status == SegmentationCoverageStatus.NOT_SEGMENTED
            and not case.isDemo
        ):
            if ct_status == CTCoverageStatus.PARTIALLY_CAPTURED and int(imaging.get("sliceCount") or 0) <= 1 and not has_any_patient_mesh:
                status = EvidenceStatus.INSUFFICIENT_EVIDENCE
                rationale = f"Only a single 2D CT slice is available; 3D {spec['label']} geometry cannot be reconstructed."
                next_action = "Upload a volumetric multi-slice CT series or patient STL mesh."
            else:
                status = EvidenceStatus.NOT_SEGMENTED
                rationale = f"CT imaging is available, but {spec['label']} has not been segmented or meshed yet."
                next_action = "Run CT bone segmentation and reconstruct the 3D surface mesh."
        elif seg_status in (SegmentationCoverageStatus.OUTDATED_NEEDS_REBUILD, SegmentationCoverageStatus.MASK_ONLY_NO_MESH):
            status = EvidenceStatus.NEEDS_MANUAL_REVIEW if seg_status == SegmentationCoverageStatus.OUTDATED_NEEDS_REBUILD else EvidenceStatus.PARTIALLY_ASSESSABLE
            rationale = seg_issues[0] if seg_issues else f"{spec['label']} requires surface reconstruction or review."
            next_action = "Rebuild 3D mesh from saved segmentation mask and verify contour alignment."
        elif verification_stale_reason:
            status = EvidenceStatus.NEEDS_MANUAL_REVIEW
            rationale = verification_stale_reason
            next_action = "Inspect updated CT/mask/landmarks and re-verify anatomical evidence."
        elif manual_action == VerificationState.NEEDS_MANUAL_REVIEW.value:
            status = EvidenceStatus.NEEDS_MANUAL_REVIEW
            rationale = override.get("reviewNotes") or f"{spec['label']} was flagged for manual review."
            next_action = "Inspect CT/mask overlay and 3D landmarks, then verify or correct."
        elif (
            manual_action == VerificationState.VERIFIED.value
            and not case.isDemo
            and not missing_landmarks
            and not stale_matched
            and unit_verified is not False
            and ct_status != CTCoverageStatus.NOT_CAPTURED
            and seg_status != SegmentationCoverageStatus.NOT_SEGMENTED
        ):
            status = EvidenceStatus.VERIFIED
            rationale = (
                f"Structure evidence manually verified by {override.get('verifiedBy') or 'reviewer'}."
            )
            next_action = None
        elif seg_review_flag or (ct_status == CTCoverageStatus.PARTIALLY_CAPTURED and seg_status != SegmentationCoverageStatus.NOT_SEGMENTED) or case.isDemo:
            if case.isDemo and not missing_landmarks and seg_status != SegmentationCoverageStatus.NOT_SEGMENTED:
                status = EvidenceStatus.NEEDS_MANUAL_REVIEW
                rationale = "Synthetic DEMO reference dataset — not derived from a real patient CT segmentation."
                next_action = "Upload a patient DICOM series for real patient-specific evidence."
            elif ct_status == CTCoverageStatus.PARTIALLY_CAPTURED and not missing_landmarks:
                status = EvidenceStatus.PARTIALLY_ASSESSABLE
                rationale = f"{spec['label']} is segmented, but CT series coverage or continuity is partial."
                next_action = "Review CT slice coverage bounds and verify landmarks before morphometry."
            else:
                status = EvidenceStatus.NEEDS_MANUAL_REVIEW
                rationale = (
                    (seg_issues[0] if seg_issues else "")
                    or (ct_warnings[0] if ct_warnings else "")
                    or f"{spec['label']} segmentation/landmarks require manual review."
                )
                next_action = "Inspect segmentation contours and verify landmark placement."
        elif missing_landmarks or stale_matched or (seg_status == SegmentationCoverageStatus.SEGMENTED_COMBINED) or (unit_verified is False):
            status = EvidenceStatus.PARTIALLY_ASSESSABLE
            if missing_landmarks:
                rationale = f"{spec['label']} surface is present, but landmark(s) missing: {', '.join(missing_landmarks)}."
                next_action = f"Detect or manually place: {', '.join(missing_landmarks)}."
            elif stale_matched:
                rationale = (
                    f"{len(stale_matched)} landmark(s) for {spec['label']} belong to an outdated 3D mesh version "
                    "and require re-detection or re-placement."
                )
                next_action = "Re-run landmark detection or update landmarks against the current mesh version."
            elif unit_verified is False:
                rationale = f"{spec['label']} mesh units are unverified; geometric scale requires verification."
                next_action = "Verify mesh coordinate units (mm) in 3D Reconstruction."
            else:
                rationale = f"{spec['label']} is part of a combined mesh without independent structure separation."
                next_action = "Separate bone components or verify structure boundaries manually."
        else:
            status = EvidenceStatus.ASSESSABLE
            rationale = f"{spec['label']} has complete CT coverage, segmented geometry, and required landmarks ready for verification."
            next_action = "Confirm anatomical contours and sign off as Verified."

        structure_records.append(
            StructureEvidenceRecord(
                caseId=case.id,
                structureKey=key,
                structureLabel=spec["label"],
                parentGroup=spec["parentGroup"],
                parentStructureKey=spec.get("parentStructureKey"),
                childStructureKeys=list(spec.get("childStructureKeys") or []),
                isSubstructure=bool(spec.get("isSubstructure")),
                anatomyRole=str(spec.get("anatomyRole") or "primary_bone"),
                dependsOnStructures=list(spec.get("dependsOnStructures") or []),
                sharedSegmentationWith=shared_with,
                segmentationSharingNote=sharing_note,
                status=status,
                statusRationale=rationale,
                ctCoverageStatus=ct_status,
                segmentationStatus=seg_status,
                landmarkAvailability={
                    "requiredCount": len(spec["requiredLandmarks"]),
                    "presentCount": len(spec["requiredLandmarks"]) - len(missing_landmarks),
                    "missingLandmarks": missing_landmarks,
                    "staleCount": len(stale_matched),
                    "activeLandmarks": [
                        {
                            "id": lm.get("id"),
                            "name": lm.get("name"),
                            "verificationStatus": lm.get("verificationStatus", "unverified"),
                            "provenance": lm.get("provenance") or lm.get("source"),
                        }
                        for lm in active_matched
                    ],
                },
                qualityIndicators=quality_indicators,
                measurementAvailability={},
                evidenceSource=evidence_sources or ["No persisted artifacts"],
                sourceVersionSummary=source_version_summary,
                verificationStatus=verification_state,
                verifiedBy=override.get("verifiedBy"),
                verifiedAt=override.get("verifiedAt"),
                verificationStaleReason=verification_stale_reason,
                reviewNotes=override.get("reviewNotes"),
                missingRequirements=list(dict.fromkeys(missing_requirements)),
                recommendedNextAction=next_action,
                sliceRangeHint=slice_range_hint,
                isManuallyOverridden=bool(override),
                evaluatedAt=now_iso,
                processingVersion=EVIDENCE_ENGINE_VERSION,
            )
        )

    status_by_key: Dict[AnatomicalStructureKey, StructureEvidenceRecord] = {
        rec.structureKey: rec for rec in structure_records
    }

    # Evaluate Measurement Dependency Mapping
    measurement_deps: List[MeasurementDependencyStatus] = []
    for m_spec in MEASUREMENT_SPECS:
        req_structs: List[AnatomicalStructureKey] = m_spec["requiredStructures"]
        req_lms: List[str] = m_spec["requiredLandmarks"]
        current_val = measurements.get(m_spec["valueField"]) if measurements else None
        struct_statuses: Dict[str, str] = {
            k.value: status_by_key[k].status.value for k in req_structs
        }

        missing_reqs: List[str] = []
        review_warns: List[str] = []

        if ct_geometry_invalid:
            missing_reqs.append("CT orientation or spacing validation failed; spatial measurements are unreliable.")

        has_partial_or_review = False
        for k in req_structs:
            rec = status_by_key[k]
            if rec.status in (
                EvidenceStatus.NOT_CAPTURED,
                EvidenceStatus.NOT_SEGMENTED,
                EvidenceStatus.INSUFFICIENT_EVIDENCE,
            ):
                missing_reqs.append(f"{rec.structureLabel} is {rec.status.value}")
            elif rec.status in (
                EvidenceStatus.PARTIALLY_ASSESSABLE,
                EvidenceStatus.NEEDS_MANUAL_REVIEW,
            ):
                has_partial_or_review = True
                review_warns.append(f"{rec.structureLabel} status is {rec.status.value}")

        for lm_name in req_lms:
            hits = _match_landmark(landmarks, lm_name, active_meshes_by_id)
            active_hits = [h for h in hits if not h.get("_isStale")]
            if not active_hits:
                missing_reqs.append(f"Required landmark '{lm_name}' is not present")
            elif any(h.get("verificationStatus") != "verified" for h in active_hits):
                review_warns.append(f"Landmark '{lm_name}' is unverified")

        if m_spec.get("requiresDistalHumerusFov"):
            z_cov = imaging.get("zCoverageMm") if imaging else None
            if z_cov is None or float(z_cov) < 280.0:
                missing_reqs.append(
                    "Distal humerus transepicondylar axis is outside typical proximal shoulder CT FOV (< 280 mm z-coverage)."
                )

        if m_spec["unit"] in ("mm", "deg"):
            relevant_meshes = [
                status_by_key[k].qualityIndicators.unitVerified
                for k in req_structs
                if status_by_key[k].qualityIndicators.unitVerified is not None
            ]
            if m_spec["unit"] == "mm" and any(uv is False for uv in relevant_meshes):
                missing_reqs.append("Metric scale (mm) cannot be verified because mesh units are unverified.")
            elif active_mesh and active_mesh.get("unitVerified") is False:
                if m_spec["unit"] == "mm":
                    missing_reqs.append("Metric scale (mm) cannot be verified because active 3D mesh units are unverified.")
                else:
                    has_partial_or_review = True
                    review_warns.append("Active 3D mesh coordinate units are unverified.")

        if registration and registration.get("status") == "invalidated":
            has_partial_or_review = True
            review_warns.append("Coordinate registration between CT and 3D model is invalidated.")

        if m_spec.get("algorithmicGated"):
            expert_walch_ok = bool(measurements and measurements.get("walchExpertConfirmed") is True)
            if not expert_walch_ok:
                missing_reqs.append(
                    "Automated Walch staging is gated pending paleoglenoid/neoglenoid facet segmentation, native joint-line erosion depth, and developmental dysplasia review."
                )
            else:
                has_partial_or_review = True
                review_warns.append("Clinician-confirmed Walch annotation (algorithmic Walch staging remains gated).")

        if m_spec.get("alwaysNeedsReview") and m_spec.get("experimentalProtocolNote"):
            has_partial_or_review = True
            review_warns.append(str(m_spec["experimentalProtocolNote"]))

        if case.isDemo and current_val is not None:
            review_warns.append("Value comes from synthetic DEMO baseline data rather than patient DICOM measurements.")

        if missing_reqs:
            if case.isDemo and current_val is not None:
                computability = MeasurementComputability.NEEDS_REVIEW
                reported_val = current_val
                explanation = (
                    f"NEEDS_REVIEW (DEMO REFERENCE): Reference template value ({current_val} {m_spec['unit']}) displayed; "
                    + "; ".join(missing_reqs)
                )
            else:
                computability = MeasurementComputability.NOT_COMPUTABLE
                reported_val = None
                explanation = (
                    f"NOT_COMPUTABLE: {m_spec['label']} cannot be reliably computed because: "
                    + "; ".join(missing_reqs)
                )
        elif has_partial_or_review or review_warns or (measurements.get("validationStatus") == "provisional_unvalidated") or (current_val is None):
            computability = MeasurementComputability.NEEDS_REVIEW
            if current_val is None:
                explanation = (
                    "NEEDS_REVIEW: Required anatomical evidence is ready or provisional, "
                    "awaiting computation and clinician verification."
                )
            else:
                explanation = (
                    f"NEEDS_REVIEW: Value ({current_val} {m_spec['unit']}) requires review — "
                    + ("; ".join(review_warns) if review_warns else "provisional unvalidated status.")
                )
            reported_val = current_val
        else:
            computability = MeasurementComputability.COMPUTABLE
            explanation = f"COMPUTABLE: All structural, landmark, coordinate frame, and unit dependencies satisfied ({current_val} {m_spec['unit']})."
            reported_val = current_val

        measurement_deps.append(
            MeasurementDependencyStatus(
                measurementKey=m_spec["key"],
                measurementLabel=m_spec["label"],
                category=m_spec["category"],
                computability=computability,
                currentValue=reported_val,
                unit=m_spec["unit"],
                requiredStructures=req_structs,
                requiredLandmarks=req_lms,
                requiredReferenceFrame=m_spec["requiredReferenceFrame"],
                structureStatuses=struct_statuses,
                missingRequirements=list(dict.fromkeys(missing_reqs)),
                reviewWarnings=list(dict.fromkeys(review_warns)),
                explanation=explanation,
            )
        )

    for rec in structure_records:
        dep_list = [
            m for m in measurement_deps if rec.structureKey in m.requiredStructures
        ]
        rec.measurementAvailability = {
            "totalDependent": len(dep_list),
            "computable": [m.measurementKey for m in dep_list if m.computability == MeasurementComputability.COMPUTABLE],
            "needsReview": [m.measurementKey for m in dep_list if m.computability == MeasurementComputability.NEEDS_REVIEW],
            "notComputable": [m.measurementKey for m in dep_list if m.computability == MeasurementComputability.NOT_COMPUTABLE],
        }

    if not imaging and not has_any_patient_mesh:
        alerts.append(
            EvidenceAlert(
                severity="critical",
                code="NO_PATIENT_IMAGING",
                message="No CT DICOM series uploaded. Patient-specific anatomical structures cannot be segmented or verified.",
            )
        )
    elif imaging and int(imaging.get("sliceCount") or 0) <= 1:
        alerts.append(
            EvidenceAlert(
                severity="critical",
                code="NON_VOLUMETRIC_CT",
                message="Single-slice CT series uploaded. 3D shoulder bone segmentation and morphometry require multi-slice volumetric coverage.",
            )
        )
    if imaging and imaging.get("hasGaps"):
        alerts.append(
            EvidenceAlert(
                severity="warning",
                code="CT_SLICE_GAPS",
                message="Uploaded CT series has inter-slice spacing gaps that may affect glenoid or humeral surface accuracy.",
            )
        )
    if seg_job and seg_job.get("reconstructionStatus") == "outdated":
        alerts.append(
            EvidenceAlert(
                severity="warning",
                code="MESH_OUTDATED_AFTER_MASK_EDIT",
                message="Segmentation mask was manually corrected after mesh generation. Rebuild the 3D patient mesh before taking measurements.",
            )
        )
    if seg_job and seg_job.get("separationStatus") == "manual_review_required":
        alerts.append(
            EvidenceAlert(
                severity="warning",
                code="BONE_SEPARATION_REVIEW_REQUIRED",
                message=f"Scapula/humerus separation flagged for manual review (overlap voxels: {seg_job.get('overlapVoxelCount', 0)}).",
            )
        )
    for rec in structure_records:
        if rec.status == EvidenceStatus.NOT_CAPTURED:
            alerts.append(
                EvidenceAlert(
                    severity="warning",
                    code="STRUCTURE_NOT_CAPTURED",
                    structureKey=rec.structureKey.value,
                    message=f"{rec.structureLabel} is NOT_CAPTURED in the CT field of view; dependent measurements are marked NOT_COMPUTABLE.",
                )
            )
        elif rec.status == EvidenceStatus.NOT_SEGMENTED and rec.ctCoverageStatus != CTCoverageStatus.NO_IMAGING_DATA:
            alerts.append(
                EvidenceAlert(
                    severity="info",
                    code="STRUCTURE_NOT_SEGMENTED",
                    structureKey=rec.structureKey.value,
                    message=f"{rec.structureLabel} is present in CT coverage but not yet segmented.",
                )
            )

    summary = EvidenceSummaryCounts(
        totalStructures=len(structure_records),
        assessableCount=sum(1 for r in structure_records if r.status == EvidenceStatus.ASSESSABLE),
        verifiedCount=sum(1 for r in structure_records if r.status == EvidenceStatus.VERIFIED),
        partiallyAssessableCount=sum(1 for r in structure_records if r.status == EvidenceStatus.PARTIALLY_ASSESSABLE),
        needsManualReviewCount=sum(1 for r in structure_records if r.status == EvidenceStatus.NEEDS_MANUAL_REVIEW),
        notSegmentedCount=sum(1 for r in structure_records if r.status == EvidenceStatus.NOT_SEGMENTED),
        notCapturedCount=sum(1 for r in structure_records if r.status == EvidenceStatus.NOT_CAPTURED),
        insufficientEvidenceCount=sum(1 for r in structure_records if r.status == EvidenceStatus.INSUFFICIENT_EVIDENCE),
        computableMeasurementsCount=sum(1 for m in measurement_deps if m.computability == MeasurementComputability.COMPUTABLE),
        reviewMeasurementsCount=sum(1 for m in measurement_deps if m.computability == MeasurementComputability.NEEDS_REVIEW),
        notComputableMeasurementsCount=sum(1 for m in measurement_deps if m.computability == MeasurementComputability.NOT_COMPUTABLE),
    )

    if summary.verifiedCount == summary.totalStructures:
        overall_readiness = "FULLY_VERIFIED"
    elif summary.verifiedCount + summary.assessableCount >= 6 and summary.insufficientEvidenceCount == 0:
        overall_readiness = "ASSESSABLE_PENDING_VERIFICATION"
    elif summary.verifiedCount + summary.assessableCount + summary.partiallyAssessableCount + summary.needsManualReviewCount > 0:
        overall_readiness = "PARTIAL_EVIDENCE_REVIEW_REQUIRED"
    else:
        overall_readiness = "INSUFFICIENT_EVIDENCE"

    affected_side = (
        case.demographics.affectedSide.value
        if hasattr(case.demographics.affectedSide, "value")
        else str(case.demographics.affectedSide)
    )

    return EvidenceIntelligenceReport(
        caseId=case.id,
        caseName=case.name,
        affectedSide=affected_side,
        isDemoCase=bool(case.isDemo),
        evaluatedAt=now_iso,
        processingVersion=EVIDENCE_ENGINE_VERSION,
        overallReadiness=overall_readiness,
        summary=summary,
        structures=structure_records,
        measurementDependencies=measurement_deps,
        alerts=alerts,
        auditHistoryCount=audit_history_count,
        limitationsNotice=(
            "Rule-based research evidence assessment derived strictly from persisted DICOM geometry, "
            "segmentation artifacts, landmarks, and reviewer sign-offs. Not for direct clinical diagnosis."
        ),
    )


def apply_structure_review(
    case: ResearchCase,
    structure_key: str,
    request: StructureVerificationRequest,
    reviewer_id: str,
    reviewer_email: str,
) -> Tuple[Dict[str, Any], str, str]:
    """
    Validate and apply a manual verification / review / CT coverage override to case evidence state.

    Fails closed when a reviewer attempts to mark `verify` on a structure that lacks
    foundational imaging, valid CT orientation/spacing geometry, segmentation/mesh, or required landmarks.

    Returns: (updated_evidence_state_dict, previous_status, new_status)
    """
    valid_keys = {spec["key"].value for spec in STRUCTURE_DEFINITIONS}
    if structure_key not in valid_keys:
        raise ValueError(f"Unsupported anatomical structure '{structure_key}'. Valid structures: {sorted(valid_keys)}")

    action = (request.action or "").strip().lower()
    valid_actions = {"verify", "flag_manual_review", "reject", "mark_not_captured", "reset_auto"}
    if action not in valid_actions:
        raise ValueError(f"Unsupported verification action '{request.action}'. Valid actions: {sorted(valid_actions)}")

    sanitized_notes = sanitize_clinical_text(
        getattr(request, "notes", None),
        field_name="notes",
        max_length=MAX_REVIEW_NOTES_LENGTH,
    )

    before_report = evaluate_case_evidence(case)
    before_rec = next(r for r in before_report.structures if r.structureKey.value == structure_key)
    previous_status = before_rec.status.value

    existing_state = _as_dict(getattr(case, "evidenceIntelligence", None))
    overrides = _as_dict(existing_state.get("structureOverrides"))
    current_override = _as_dict(overrides.get(structure_key))
    now_iso = _utc_now_iso()

    if action == "reset_auto":
        overrides.pop(structure_key, None)
    elif action == "verify":
        if case.isDemo:
            raise ValueError(
                "Synthetic DEMO baseline cases cannot be verified; upload a real patient CT case."
            )
        if before_rec.qualityIndicators.orientationValid is False or before_rec.qualityIndicators.spacingValid is False:
            raise ValueError(
                f"Cannot mark '{before_rec.structureLabel}' as VERIFIED while CT orientation or voxel spacing validation failed."
            )
        if before_rec.status in (
            EvidenceStatus.NOT_CAPTURED,
            EvidenceStatus.NOT_SEGMENTED,
            EvidenceStatus.INSUFFICIENT_EVIDENCE,
        ):
            raise ValueError(
                f"Cannot mark '{before_rec.structureLabel}' as VERIFIED while status is {before_rec.status.value}. "
                f"Missing requirements: {'; '.join(before_rec.missingRequirements) or 'foundational CT/segmentation evidence'}."
            )
        missing_lms = (before_rec.landmarkAvailability or {}).get("missingLandmarks") or []
        if missing_lms:
            raise ValueError(
                f"Cannot mark '{before_rec.structureLabel}' as VERIFIED while required landmark(s) are missing: {', '.join(missing_lms)}."
            )
        if int((before_rec.landmarkAvailability or {}).get("staleCount") or 0) > 0:
            raise ValueError(
                f"Cannot mark '{before_rec.structureLabel}' as VERIFIED while landmark(s) belong to an outdated mesh version."
            )
        if before_rec.qualityIndicators.unitVerified is False:
            raise ValueError(
                f"Cannot mark '{before_rec.structureLabel}' as VERIFIED while mesh coordinate units are unverified."
            )
        if before_rec.qualityIndicators.reconstructionStatus == "outdated":
            raise ValueError(
                f"Cannot mark '{before_rec.structureLabel}' as VERIFIED while segmentation mesh reconstruction is outdated."
            )

        spec = next(s for s in STRUCTURE_DEFINITIONS if s["key"].value == structure_key)
        imaging = _as_dict(getattr(case, "imaging", None))
        seg_job = _as_dict(getattr(case, "segmentationJob", None))
        meshes = [m if isinstance(m, dict) else _as_dict(m) for m in (getattr(case, "meshes", None) or [])]
        landmarks = [lm if isinstance(lm, dict) else _as_dict(lm) for lm in (getattr(case, "landmarks", None) or [])]
        registration = _as_dict(getattr(case, "registration", None))
        active_meshes_by_id = _latest_meshes_by_id(meshes)
        patient_meshes = [m for m in meshes if isinstance(m, dict) and not m.get("isDemoMesh")]
        active_mesh = _select_active_mesh(meshes)
        struct_mesh = next(
            (m for m in reversed(patient_meshes) if m.get("structure") in spec["meshStructures"]),
            active_mesh,
        )
        matched_lms: List[Dict[str, Any]] = []
        active_lms: List[Dict[str, Any]] = []
        for req_lm in spec["requiredLandmarks"]:
            for hit in _match_landmark(landmarks, req_lm, active_meshes_by_id):
                matched_lms.append(hit)
                if not hit.get("_isStale"):
                    active_lms.append(hit)
        if structure_key in ("scapula", "glenoid", "humerus", "humeral_head"):
            for lm in landmarks:
                if lm.get("structure") == spec["parentGroup"] and lm not in matched_lms:
                    lm_model_id = lm.get("modelId")
                    current_mesh = active_meshes_by_id.get(str(lm_model_id)) if lm_model_id else None
                    is_stale = bool(
                        active_meshes_by_id
                        and lm_model_id
                        and (current_mesh is None or lm.get("modelVersion", 1) != current_mesh.get("version", 1))
                    )
                    if not is_stale and lm.get("name") not in [a.get("name") for a in active_lms]:
                        active_lms.append(lm)

        ct_cov_override_val = (
            request.ctCoverageOverride.value
            if hasattr(request.ctCoverageOverride, "value")
            else request.ctCoverageOverride
        )
        next_cov_override = ct_cov_override_val if ct_cov_override_val else current_override.get("ctCoverageOverride")
        verified_snapshot = _build_structure_evidence_snapshot(
            spec=spec,
            imaging=imaging,
            seg_job=seg_job,
            struct_mesh=struct_mesh,
            active_landmarks=active_lms,
            registration=registration,
            ct_coverage_override=next_cov_override,
        )
        new_ov = {
            **current_override,
            "verificationStatus": VerificationState.VERIFIED.value,
            "verifiedBy": reviewer_email,
            "verifiedById": reviewer_id,
            "verifiedAt": now_iso,
            "verifiedSnapshot": verified_snapshot,
            "reviewNotes": sanitized_notes if sanitized_notes is not None else current_override.get("reviewNotes"),
            "ctCoverageOverride": next_cov_override,
        }
        new_ov.pop("staleReason", None)
        new_ov.pop("invalidatedAt", None)
        overrides[structure_key] = new_ov
    elif action == "flag_manual_review":
        ct_cov_override_val = (
            request.ctCoverageOverride.value
            if hasattr(request.ctCoverageOverride, "value")
            else request.ctCoverageOverride
        )
        new_ov = {
            **current_override,
            "verificationStatus": VerificationState.NEEDS_MANUAL_REVIEW.value,
            "verifiedBy": reviewer_email,
            "verifiedById": reviewer_id,
            "verifiedAt": now_iso,
            "reviewNotes": sanitized_notes or "Flagged for manual anatomical review.",
            "ctCoverageOverride": ct_cov_override_val if ct_cov_override_val else current_override.get("ctCoverageOverride"),
        }
        new_ov.pop("staleReason", None)
        overrides[structure_key] = new_ov
    elif action == "reject":
        ct_cov_override_val = (
            request.ctCoverageOverride.value
            if hasattr(request.ctCoverageOverride, "value")
            else request.ctCoverageOverride
        )
        new_ov = {
            **current_override,
            "verificationStatus": VerificationState.REJECTED.value,
            "verifiedBy": reviewer_email,
            "verifiedById": reviewer_id,
            "verifiedAt": now_iso,
            "reviewNotes": sanitized_notes or "Evidence rejected during review.",
            "ctCoverageOverride": ct_cov_override_val if ct_cov_override_val else current_override.get("ctCoverageOverride"),
        }
        new_ov.pop("staleReason", None)
        overrides[structure_key] = new_ov
    elif action == "mark_not_captured":
        new_ov = {
            **current_override,
            "verificationStatus": VerificationState.UNVERIFIED.value,
            "ctCoverageOverride": CTCoverageStatus.NOT_CAPTURED.value,
            "verifiedBy": reviewer_email,
            "verifiedById": reviewer_id,
            "verifiedAt": now_iso,
            "reviewNotes": sanitized_notes or "Marked outside CT scan field of view (NOT_CAPTURED).",
        }
        new_ov.pop("staleReason", None)
        overrides[structure_key] = new_ov

    updated_state = {
        **existing_state,
        "processingVersion": EVIDENCE_ENGINE_VERSION,
        "lastUpdatedAt": now_iso,
        "invalidatedByMutation": False,
        "structureOverrides": overrides,
    }

    case_kwargs = {**_as_dict(case), "demographics": case.demographics, "status": case.status, "evidenceIntelligence": updated_state}
    case_copy = ResearchCase(**case_kwargs)
    after_report = evaluate_case_evidence(case_copy)
    after_rec = next(r for r in after_report.structures if r.structureKey.value == structure_key)
    updated_state["lastEvaluatedAt"] = after_report.evaluatedAt
    updated_state["overallReadiness"] = after_report.overallReadiness
    updated_state["summary"] = _as_dict(after_report.summary)
    return updated_state, previous_status, after_rec.status.value
