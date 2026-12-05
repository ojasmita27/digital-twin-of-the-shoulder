"""
Pydantic Models & Enums for Patient-Specific Anatomy-Aware Evidence Intelligence.

Module 1 — Deterministic, rule-based anatomical evidence & measurement
dependency evaluation. Does NOT emit uncalibrated confidence scores or
clinical diagnostic claims.
"""

from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class EvidenceStatus(str, Enum):
    ASSESSABLE = "ASSESSABLE"
    PARTIALLY_ASSESSABLE = "PARTIALLY_ASSESSABLE"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    NOT_CAPTURED = "NOT_CAPTURED"
    NOT_SEGMENTED = "NOT_SEGMENTED"
    NEEDS_MANUAL_REVIEW = "NEEDS_MANUAL_REVIEW"
    VERIFIED = "VERIFIED"


class AnatomicalStructureKey(str, Enum):
    SCAPULA = "scapula"
    GLENOID = "glenoid"
    HUMERUS = "humerus"
    HUMERAL_HEAD = "humeral_head"
    ACROMION = "acromion"
    CORACOID_PROCESS = "coracoid_process"
    SCAPULAR_SPINE = "scapular_spine"
    GLENOID_RIM = "glenoid_rim"


class CTCoverageStatus(str, Enum):
    CAPTURED = "captured"
    PARTIALLY_CAPTURED = "partially_captured"
    NOT_CAPTURED = "not_captured"
    NO_IMAGING_DATA = "no_imaging_data"


class SegmentationCoverageStatus(str, Enum):
    SEGMENTED_SEPARATED = "segmented_separated"
    SEGMENTED_COMBINED = "segmented_combined"
    MASK_ONLY_NO_MESH = "mask_only_no_mesh"
    OUTDATED_NEEDS_REBUILD = "outdated_needs_rebuild"
    NOT_SEGMENTED = "not_segmented"


class VerificationState(str, Enum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    NEEDS_MANUAL_REVIEW = "needs_manual_review"
    REJECTED = "rejected"


class MeasurementComputability(str, Enum):
    COMPUTABLE = "COMPUTABLE"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    NOT_COMPUTABLE = "NOT_COMPUTABLE"


class EvidenceQualityIndicators(BaseModel):
    hasCtVolume: bool = False
    isVolumetricSeries: bool = False
    sliceCount: int = 0
    sliceThicknessMm: Optional[float] = None
    sliceSpacingMm: Optional[float] = None
    zCoverageMm: Optional[float] = None
    hasGaps: bool = False
    gapWarnings: List[str] = Field(default_factory=list)
    coordinateSystem: Optional[str] = None
    orientationValid: Optional[bool] = None
    spacingValid: Optional[bool] = None
    unitVerified: Optional[bool] = None
    coordinateUnit: Optional[str] = None
    separationStatus: Optional[str] = None
    overlapVoxelCount: Optional[int] = None
    reconstructionStatus: Optional[str] = None
    boneQualityCalibrated: Optional[bool] = None
    meanHu: Optional[float] = None
    meshQualityNotes: List[str] = Field(default_factory=list)


class StructureEvidenceRecord(BaseModel):
    caseId: str
    structureKey: AnatomicalStructureKey
    structureLabel: str
    parentGroup: str
    parentStructureKey: Optional[str] = None
    childStructureKeys: List[str] = Field(default_factory=list)
    isSubstructure: bool = False
    anatomyRole: str = "primary_bone"
    dependsOnStructures: List[str] = Field(default_factory=list)
    sharedSegmentationWith: Optional[str] = None
    segmentationSharingNote: Optional[str] = None
    status: EvidenceStatus
    statusRationale: str
    ctCoverageStatus: CTCoverageStatus
    segmentationStatus: SegmentationCoverageStatus
    landmarkAvailability: Dict[str, Any] = Field(default_factory=dict)
    qualityIndicators: EvidenceQualityIndicators = Field(default_factory=EvidenceQualityIndicators)
    measurementAvailability: Dict[str, Any] = Field(default_factory=dict)
    evidenceSource: List[str] = Field(default_factory=list)
    sourceVersionSummary: Dict[str, Any] = Field(default_factory=dict)
    verificationStatus: VerificationState = VerificationState.UNVERIFIED
    verifiedBy: Optional[str] = None
    verifiedAt: Optional[str] = None
    verificationStaleReason: Optional[str] = None
    reviewNotes: Optional[str] = None
    missingRequirements: List[str] = Field(default_factory=list)
    recommendedNextAction: Optional[str] = None
    sliceRangeHint: Optional[Dict[str, Any]] = None
    isManuallyOverridden: bool = False
    evaluatedAt: str
    processingVersion: str


class MeasurementDependencyStatus(BaseModel):
    measurementKey: str
    measurementLabel: str
    category: str
    computability: MeasurementComputability
    currentValue: Optional[Any] = None
    unit: Optional[str] = None
    requiredStructures: List[AnatomicalStructureKey] = Field(default_factory=list)
    requiredLandmarks: List[str] = Field(default_factory=list)
    requiredReferenceFrame: str
    structureStatuses: Dict[str, str] = Field(default_factory=dict)
    missingRequirements: List[str] = Field(default_factory=list)
    reviewWarnings: List[str] = Field(default_factory=list)
    explanation: str


class EvidenceAlert(BaseModel):
    severity: str  # "critical" | "warning" | "info"
    code: str
    structureKey: Optional[str] = None
    message: str


class EvidenceSummaryCounts(BaseModel):
    totalStructures: int = 8
    assessableCount: int = 0
    verifiedCount: int = 0
    partiallyAssessableCount: int = 0
    needsManualReviewCount: int = 0
    notSegmentedCount: int = 0
    notCapturedCount: int = 0
    insufficientEvidenceCount: int = 0
    computableMeasurementsCount: int = 0
    reviewMeasurementsCount: int = 0
    notComputableMeasurementsCount: int = 0


class EvidenceAuditEntry(BaseModel):
    id: str
    caseId: str
    structureKey: str
    previousStatus: Optional[str] = None
    newStatus: str
    action: str
    reviewerId: Optional[str] = None
    reviewerEmail: Optional[str] = None
    notes: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)
    caseDeleted: bool = False
    retentionPolicy: str = "retained_no_phi"
    createdAt: str


class EvidenceIntelligenceReport(BaseModel):
    caseId: str
    caseName: str
    affectedSide: str
    isDemoCase: bool = False
    evaluatedAt: str
    processingVersion: str
    overallReadiness: str
    summary: EvidenceSummaryCounts
    structures: List[StructureEvidenceRecord] = Field(default_factory=list)
    measurementDependencies: List[MeasurementDependencyStatus] = Field(default_factory=list)
    alerts: List[EvidenceAlert] = Field(default_factory=list)
    auditHistoryCount: int = 0
    limitationsNotice: str


class StructureVerificationRequest(BaseModel):
    action: str = Field(..., description="One of: verify, flag_manual_review, reject, mark_not_captured, reset_auto")
    notes: Optional[str] = None
    ctCoverageOverride: Optional[CTCoverageStatus] = None


class EvidenceEvaluateRequest(BaseModel):
    triggerReason: Optional[str] = "manual_refresh"
