/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

export type EvidenceStatus =
  | 'ASSESSABLE'
  | 'PARTIALLY_ASSESSABLE'
  | 'INSUFFICIENT_EVIDENCE'
  | 'NOT_CAPTURED'
  | 'NOT_SEGMENTED'
  | 'NEEDS_MANUAL_REVIEW'
  | 'VERIFIED';

export type AnatomicalStructureKey =
  | 'scapula'
  | 'glenoid'
  | 'humerus'
  | 'humeral_head'
  | 'acromion'
  | 'coracoid_process'
  | 'scapular_spine'
  | 'glenoid_rim';

export type CTCoverageStatus =
  | 'captured'
  | 'partially_captured'
  | 'not_captured'
  | 'no_imaging_data';

export type SegmentationCoverageStatus =
  | 'segmented_separated'
  | 'segmented_combined'
  | 'mask_only_no_mesh'
  | 'outdated_needs_rebuild'
  | 'not_segmented';

export type VerificationState =
  | 'unverified'
  | 'verified'
  | 'needs_manual_review'
  | 'rejected';

export type MeasurementComputability =
  | 'COMPUTABLE'
  | 'NEEDS_REVIEW'
  | 'NOT_COMPUTABLE';

export interface EvidenceQualityIndicators {
  hasCtVolume: boolean;
  isVolumetricSeries: boolean;
  sliceCount: number;
  sliceThicknessMm?: number | null;
  sliceSpacingMm?: number | null;
  zCoverageMm?: number | null;
  hasGaps: boolean;
  gapWarnings: string[];
  coordinateSystem?: string | null;
  orientationValid?: boolean | null;
  spacingValid?: boolean | null;
  unitVerified?: boolean | null;
  coordinateUnit?: string | null;
  separationStatus?: string | null;
  overlapVoxelCount?: number | null;
  reconstructionStatus?: string | null;
  boneQualityCalibrated?: boolean | null;
  meanHu?: number | null;
  meshQualityNotes: string[];
}

export interface StructureLandmarkAvailability {
  requiredCount: number;
  presentCount: number;
  missingLandmarks: string[];
  staleCount: number;
  activeLandmarks: Array<{
    id?: string;
    name?: string;
    verificationStatus?: string;
    provenance?: string;
  }>;
}

export interface StructureMeasurementAvailability {
  totalDependent: number;
  computable: string[];
  needsReview: string[];
  notComputable: string[];
}

export interface StructureSliceRangeHint {
  estimatedStartSlice: number;
  estimatedEndSlice: number;
  totalSlices: number;
}

export interface StructureEvidenceRecord {
  caseId: string;
  structureKey: AnatomicalStructureKey;
  structureLabel: string;
  parentGroup: string;
  parentStructureKey?: AnatomicalStructureKey | string | null;
  childStructureKeys?: string[];
  isSubstructure?: boolean;
  anatomyRole?: string;
  dependsOnStructures?: string[];
  sharedSegmentationWith?: string | null;
  segmentationSharingNote?: string | null;
  status: EvidenceStatus;
  statusRationale: string;
  ctCoverageStatus: CTCoverageStatus;
  segmentationStatus: SegmentationCoverageStatus;
  landmarkAvailability: StructureLandmarkAvailability;
  qualityIndicators: EvidenceQualityIndicators;
  measurementAvailability: StructureMeasurementAvailability;
  evidenceSource: string[];
  sourceVersionSummary?: Record<string, unknown>;
  verificationStatus: VerificationState;
  verifiedBy?: string | null;
  verifiedAt?: string | null;
  verificationStaleReason?: string | null;
  reviewNotes?: string | null;
  missingRequirements: string[];
  recommendedNextAction?: string | null;
  sliceRangeHint?: StructureSliceRangeHint | null;
  isManuallyOverridden: boolean;
  evaluatedAt: string;
  processingVersion: string;
}

export interface MeasurementDependencyStatus {
  measurementKey: string;
  measurementLabel: string;
  category: string;
  computability: MeasurementComputability;
  currentValue?: number | string | null;
  unit?: string | null;
  requiredStructures: AnatomicalStructureKey[];
  requiredLandmarks: string[];
  requiredReferenceFrame: string;
  structureStatuses: Record<string, string>;
  missingRequirements: string[];
  reviewWarnings: string[];
  explanation: string;
}

export interface EvidenceAlert {
  severity: 'critical' | 'warning' | 'info' | string;
  code: string;
  structureKey?: string | null;
  message: string;
}

export interface EvidenceSummaryCounts {
  totalStructures: number;
  assessableCount: number;
  verifiedCount: number;
  partiallyAssessableCount: number;
  needsManualReviewCount: number;
  notSegmentedCount: number;
  notCapturedCount: number;
  insufficientEvidenceCount: number;
  computableMeasurementsCount: number;
  reviewMeasurementsCount: number;
  notComputableMeasurementsCount: number;
}

export interface EvidenceAuditEntry {
  id: string;
  caseId: string;
  structureKey: string;
  previousStatus?: string | null;
  newStatus: string;
  action: string;
  reviewerId?: string | null;
  reviewerEmail?: string | null;
  notes?: string | null;
  details: Record<string, unknown>;
  caseDeleted?: boolean;
  retentionPolicy?: string;
  createdAt: string;
}

export interface EvidenceIntelligenceReport {
  caseId: string;
  caseName: string;
  affectedSide: string;
  isDemoCase: boolean;
  evaluatedAt: string;
  processingVersion: string;
  overallReadiness: string;
  summary: EvidenceSummaryCounts;
  structures: StructureEvidenceRecord[];
  measurementDependencies: MeasurementDependencyStatus[];
  alerts: EvidenceAlert[];
  auditHistoryCount: number;
  limitationsNotice: string;
}

export interface StructureVerificationRequest {
  action: 'verify' | 'flag_manual_review' | 'reject' | 'mark_not_captured' | 'reset_auto';
  notes?: string;
  ctCoverageOverride?: CTCoverageStatus;
}
