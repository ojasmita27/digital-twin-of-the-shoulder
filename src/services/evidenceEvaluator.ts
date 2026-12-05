/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import { AnatomicalLandmark, CTSliceMetadata, MeshArtifact, ResearchCase } from '../types/case';
import {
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
  StructureSliceRangeHint,
  VerificationState,
} from '../types/evidence';

export const CLIENT_EVIDENCE_ENGINE_VERSION = 'module1-evidence-client-v1.1.0';

interface StructureSpec {
  key: AnatomicalStructureKey;
  label: string;
  parentGroup: string;
  parentStructureKey: AnatomicalStructureKey | null;
  childStructureKeys: string[];
  isSubstructure: boolean;
  anatomyRole: string;
  dependsOnStructures: string[];
  sharedMaskHost: string | null;
  meshStructures: string[];
  segTarget: string;
  requiredLandmarks: string[];
  minZCoverageMm: number;
  sliceFractionHint: [number, number];
}

export const STRUCTURE_DEFINITIONS: StructureSpec[] = [
  {
    key: 'scapula',
    label: 'Scapula',
    parentGroup: 'scapula',
    parentStructureKey: null,
    childStructureKeys: ['glenoid', 'acromion', 'coracoid_process', 'scapular_spine'],
    isSubstructure: false,
    anatomyRole: 'primary_bone',
    dependsOnStructures: [],
    sharedMaskHost: null,
    meshStructures: ['scapula', 'combined'],
    segTarget: 'scapula',
    requiredLandmarks: ['Scapular spine', 'Glenoid center'],
    minZCoverageMm: 85,
    sliceFractionHint: [0.15, 0.85],
  },
  {
    key: 'glenoid',
    label: 'Glenoid',
    parentGroup: 'scapula',
    parentStructureKey: 'scapula',
    childStructureKeys: ['glenoid_rim'],
    isSubstructure: true,
    anatomyRole: 'derived_subregion',
    dependsOnStructures: ['scapula'],
    sharedMaskHost: 'scapula',
    meshStructures: ['glenoid', 'scapula', 'combined'],
    segTarget: 'glenoid',
    requiredLandmarks: ['Glenoid center', 'Glenoid superior point', 'Glenoid inferior point'],
    minZCoverageMm: 45,
    sliceFractionHint: [0.35, 0.7],
  },
  {
    key: 'humerus',
    label: 'Humerus',
    parentGroup: 'humerus',
    parentStructureKey: null,
    childStructureKeys: ['humeral_head'],
    isSubstructure: false,
    anatomyRole: 'primary_bone',
    dependsOnStructures: [],
    sharedMaskHost: null,
    meshStructures: ['humerus', 'combined'],
    segTarget: 'humerus',
    requiredLandmarks: ['Humeral head center', 'Humeral shaft axis'],
    minZCoverageMm: 95,
    sliceFractionHint: [0.1, 0.85],
  },
  {
    key: 'humeral_head',
    label: 'Humeral head',
    parentGroup: 'humerus',
    parentStructureKey: 'humerus',
    childStructureKeys: [],
    isSubstructure: true,
    anatomyRole: 'subregion_of_parent_bone',
    dependsOnStructures: ['humerus'],
    sharedMaskHost: 'humerus',
    meshStructures: ['humerus', 'combined'],
    segTarget: 'humerus',
    requiredLandmarks: ['Humeral head center'],
    minZCoverageMm: 45,
    sliceFractionHint: [0.4, 0.78],
  },
  {
    key: 'acromion',
    label: 'Acromion',
    parentGroup: 'scapula',
    parentStructureKey: 'scapula',
    childStructureKeys: [],
    isSubstructure: true,
    anatomyRole: 'subregion_of_parent_bone',
    dependsOnStructures: ['scapula'],
    sharedMaskHost: 'scapula',
    meshStructures: ['scapula', 'combined'],
    segTarget: 'scapula',
    requiredLandmarks: ['Acromion'],
    minZCoverageMm: 45,
    sliceFractionHint: [0.65, 0.95],
  },
  {
    key: 'coracoid_process',
    label: 'Coracoid process',
    parentGroup: 'scapula',
    parentStructureKey: 'scapula',
    childStructureKeys: [],
    isSubstructure: true,
    anatomyRole: 'subregion_of_parent_bone',
    dependsOnStructures: ['scapula'],
    sharedMaskHost: 'scapula',
    meshStructures: ['scapula', 'combined'],
    segTarget: 'scapula',
    requiredLandmarks: ['Coracoid process'],
    minZCoverageMm: 45,
    sliceFractionHint: [0.5, 0.82],
  },
  {
    key: 'scapular_spine',
    label: 'Scapular spine',
    parentGroup: 'scapula',
    parentStructureKey: 'scapula',
    childStructureKeys: [],
    isSubstructure: true,
    anatomyRole: 'subregion_of_parent_bone',
    dependsOnStructures: ['scapula'],
    sharedMaskHost: 'scapula',
    meshStructures: ['scapula', 'combined'],
    segTarget: 'scapula',
    requiredLandmarks: ['Scapular spine'],
    minZCoverageMm: 65,
    sliceFractionHint: [0.45, 0.85],
  },
  {
    key: 'glenoid_rim',
    label: 'Glenoid rim',
    parentGroup: 'scapula',
    parentStructureKey: 'glenoid',
    childStructureKeys: [],
    isSubstructure: true,
    anatomyRole: 'subregion_of_parent_bone',
    dependsOnStructures: ['glenoid', 'scapula'],
    sharedMaskHost: 'glenoid',
    meshStructures: ['glenoid', 'scapula'],
    segTarget: 'glenoid',
    requiredLandmarks: ['Glenoid superior point', 'Glenoid inferior point'],
    minZCoverageMm: 45,
    sliceFractionHint: [0.35, 0.7],
  },
];

interface MeasurementSpec {
  key: string;
  label: string;
  category: string;
  valueField: string;
  unit: string;
  requiredStructures: AnatomicalStructureKey[];
  requiredLandmarks: string[];
  requiresDistalHumerusFov?: boolean;
  alwaysNeedsReview?: boolean;
  experimentalProtocolNote?: string;
  algorithmicGated?: boolean;
  requiredReferenceFrame: string;
}

const MEASUREMENT_SPECS: MeasurementSpec[] = [
  {
    key: 'glenoid_version',
    label: 'Glenoid Version (Friedman Axis)',
    category: 'glenoid',
    valueField: 'glenoidVersionDeg',
    unit: 'deg',
    requiredStructures: ['glenoid', 'scapula'],
    requiredLandmarks: [
      'Glenoid center',
      'Trigonum scapulae',
      'Glenoid anterior point',
      'Glenoid posterior point',
    ],
    requiredReferenceFrame:
      'Mid-glenoid axial plane + Friedman scapular body axis (Trigonum Scapulae -> Glenoid Center + Anterior/Posterior rim, DICOM LPS / verified mm mesh)',
  },
  {
    key: 'glenoid_inclination',
    label: 'Glenoid Inclination (Beta Angle)',
    category: 'glenoid',
    valueField: 'glenoidInclinationDeg',
    unit: 'deg',
    requiredStructures: ['glenoid', 'glenoid_rim', 'scapular_spine'],
    requiredLandmarks: ['Glenoid superior point', 'Glenoid inferior point', 'Supraspinatus fossa'],
    alwaysNeedsReview: true,
    experimentalProtocolNote:
      'Maurer beta inclination is an experimental 3D surrogate requiring validated supraspinatus fossa landmarks and clinician review.',
    requiredReferenceFrame: 'Reformatted scapular coronal plane + supraspinatus fossa floor line (Maurer beta)',
  },
  {
    key: 'glenoid_height',
    label: 'Glenoid Height (S-I)',
    category: 'glenoid',
    valueField: 'glenoidHeightMm',
    unit: 'mm',
    requiredStructures: ['glenoid', 'glenoid_rim'],
    requiredLandmarks: ['Glenoid superior point', 'Glenoid inferior point'],
    requiredReferenceFrame: 'Verified metric scale (mm)',
  },
  {
    key: 'glenoid_width',
    label: 'Glenoid Width (A-P)',
    category: 'glenoid',
    valueField: 'glenoidWidthMm',
    unit: 'mm',
    requiredStructures: ['glenoid', 'glenoid_rim'],
    requiredLandmarks: ['Glenoid center', 'Glenoid anterior point', 'Glenoid posterior point'],
    requiredReferenceFrame: 'Mid-glenoid axial equator + verified metric scale (mm)',
  },
  {
    key: 'glenoid_subchondral_depth',
    label: 'Glenoid Subchondral Vault Depth',
    category: 'glenoid',
    valueField: 'glenoidSubchondralDepthMm',
    unit: 'mm',
    requiredStructures: ['glenoid', 'scapula'],
    requiredLandmarks: ['Glenoid center', 'Glenoid superior point', 'Glenoid inferior point'],
    requiredReferenceFrame: '3D glenoid cortical surface + verified metric scale (mm)',
  },
  {
    key: 'walch_classification',
    label: 'Walch Glenoid Morphology',
    category: 'glenoid',
    valueField: 'walchClassification',
    unit: 'class',
    requiredStructures: ['glenoid', 'glenoid_rim', 'scapula', 'humeral_head'],
    requiredLandmarks: ['Glenoid center', 'Trigonum scapulae', 'Humeral head center'],
    algorithmicGated: true,
    requiredReferenceFrame: 'Axial mid-glenoid plane + paleoglenoid/neoglenoid facet & native joint-line erosion review',
  },
  {
    key: 'humeral_head_diameter',
    label: 'Humeral Head Diameter',
    category: 'humerus',
    valueField: 'humeralHeadDiameterMm',
    unit: 'mm',
    requiredStructures: ['humerus', 'humeral_head'],
    requiredLandmarks: ['Humeral head center'],
    requiredReferenceFrame: '3D articular surface sphere fit + verified metric scale (mm)',
  },
  {
    key: 'humeral_neck_shaft_angle',
    label: 'Humeral Neck-Shaft Angle',
    category: 'humerus',
    valueField: 'humeralNeckShaftAngleDeg',
    unit: 'deg',
    requiredStructures: ['humerus', 'humeral_head'],
    requiredLandmarks: ['Humeral head center', 'Humeral shaft axis'],
    requiredReferenceFrame: 'Humeral anatomical neck plane + proximal diaphyseal shaft axis',
  },
  {
    key: 'humeral_retroversion',
    label: 'Humeral Retroversion',
    category: 'humerus',
    valueField: 'humeralRetroversionDeg',
    unit: 'deg',
    requiredStructures: ['humerus', 'humeral_head'],
    requiredLandmarks: ['Humeral head center', 'Humeral shaft axis', 'Distal transepicondylar axis'],
    requiresDistalHumerusFov: true,
    requiredReferenceFrame: 'Humeral head axis relative to distal transepicondylar elbow axis',
  },
  {
    key: 'humeral_head_offset',
    label: 'Humeral Head Offset',
    category: 'humerus',
    valueField: 'humeralHeadOffsetMm',
    unit: 'mm',
    requiredStructures: ['humerus', 'humeral_head'],
    requiredLandmarks: ['Humeral head center', 'Humeral shaft axis'],
    requiredReferenceFrame: 'Proximal diaphyseal intramedullary axis + verified metric scale (mm)',
  },
];

const LANDMARK_SYNONYMS: Record<string, string[]> = {
  'glenoid center': ['glenoid center', 'glenoid_center', 'glenoid centroid'],
  'glenoid superior point': ['glenoid superior point', 'superior glenoid', 'glenoid superior', 'supraglenoid tubercle'],
  'glenoid inferior point': ['glenoid inferior point', 'inferior glenoid', 'glenoid inferior', 'infraglenoid tubercle'],
  'glenoid anterior point': ['glenoid anterior point', 'glenoid_anterior', 'anterior glenoid', 'glenoid anterior', 'anterior rim'],
  'glenoid posterior point': ['glenoid posterior point', 'glenoid_posterior', 'posterior glenoid', 'glenoid posterior', 'posterior rim'],
  acromion: ['acromion', 'acromion lateral edge', 'acromial angle', 'acromion tip'],
  'coracoid process': ['coracoid process', 'coracoid process apex', 'coracoid tip', 'coracoid'],
  'scapular spine': ['scapular spine', 'medial scapular spine'],
  'trigonum scapulae': ['trigonum scapulae', 'trigonum_scapulae', 'trigonum spinae'],
  'supraspinatus fossa': ['supraspinatus fossa', 'supraspinatus_fossa', 'supraspinatus fossa medial', 'supraspinatus fossa lateral'],
  'humeral head center': ['humeral head center', 'humeral_head_center', 'head center'],
  'humeral shaft axis': ['humeral shaft axis', 'humeral diaphysis', 'shaft axis'],
  'distal transepicondylar axis': ['transepicondylar', 'epicondylar axis', 'medial epicondyle', 'lateral epicondyle'],
};

type MatchedLandmark = AnatomicalLandmark & { _isStale: boolean };

type ExtendedSegJob = NonNullable<ResearchCase['segmentationJob']> & {
  version?: number;
  isManuallyCorrected?: boolean;
  reconstructionStatus?: string;
  separationStatus?: string;
  overlapVoxelCount?: number;
  glenoidStatus?: string;
  scapulaVoxelCount?: number;
  humerusVoxelCount?: number;
  glenoidVoxelCount?: number;
  voxelCount?: number;
};

function latestMeshesById(meshes: MeshArtifact[]): Map<string, MeshArtifact> {
  const patientMeshes = meshes.filter((m) => !m.isDemoMesh);
  const source = patientMeshes.length > 0 ? patientMeshes : meshes;
  const byStructure = new Map<string, MeshArtifact>();
  for (const m of source) {
    byStructure.set(m.structure || 'combined', m);
  }
  const byId = new Map<string, MeshArtifact>();
  for (const m of byStructure.values()) {
    if (m.id) byId.set(m.id, m);
  }
  return byId;
}

function matchLandmarks(
  landmarks: AnatomicalLandmark[],
  expectedName: string,
  activeById: Map<string, MeshArtifact>,
): MatchedLandmark[] {
  const key = expectedName.trim().toLowerCase();
  const synonyms = LANDMARK_SYNONYMS[key] || [key];
  const hits: MatchedLandmark[] = [];
  for (const lm of landmarks) {
    const lmName = (lm.name || '').trim().toLowerCase();
    if (synonyms.some((syn) => lmName.includes(syn))) {
      let isStale = false;
      if (activeById.size > 0 && lm.modelId) {
        const currentMesh = activeById.get(lm.modelId);
        if (!currentMesh || (lm.modelVersion || 1) !== (currentMesh.version || 1)) {
          isStale = true;
        }
      }
      hits.push({ ...lm, _isStale: isStale });
    }
  }
  return hits;
}

function selectActiveMesh(meshes: MeshArtifact[]): MeshArtifact | undefined {
  const patientMeshes = meshes.filter((m) => !m.isDemoMesh);
  if (patientMeshes.length > 0) return patientMeshes[patientMeshes.length - 1];
  return meshes.length > 0 ? meshes[meshes.length - 1] : undefined;
}

function computeCtCoverage(
  spec: StructureSpec,
  imaging: CTSliceMetadata | undefined,
  override: Record<string, unknown>,
  hasPatientMesh: boolean,
  hasActiveLandmarks: boolean,
): {
  status: CTCoverageStatus;
  warnings: string[];
  sources: string[];
  sliceRangeHint: StructureSliceRangeHint | null;
} {
  const warnings: string[] = [];
  const sources: string[] = [];
  const sliceCount = imaging?.sliceCount || 0;
  const zCov = typeof imaging?.zCoverageMm === 'number' ? imaging.zCoverageMm : null;
  const isVolumetric = imaging?.isVolumetricSeries === undefined ? sliceCount > 1 : Boolean(imaging.isVolumetricSeries);
  const hasGaps = Boolean(imaging?.hasGaps);
  const gapWarnings = imaging?.gapWarnings || [];

  let sliceRangeHint: StructureSliceRangeHint | null = null;
  if (sliceCount > 1) {
    sliceRangeHint = {
      estimatedStartSlice: Math.max(1, Math.round(spec.sliceFractionHint[0] * sliceCount)),
      estimatedEndSlice: Math.max(1, Math.min(sliceCount, Math.round(spec.sliceFractionHint[1] * sliceCount))),
      totalSlices: sliceCount,
    };
  }

  const overrideCov = override.ctCoverageOverride as string | undefined;
  if (overrideCov === 'not_captured') {
    warnings.push('Structure explicitly marked as outside CT field of view / not captured in scan.');
    return { status: 'not_captured', warnings, sources, sliceRangeHint };
  }
  if (overrideCov === 'partially_captured') {
    warnings.push('Structure marked as partially captured near CT scan field-of-view boundary.');
    return { status: 'partially_captured', warnings, sources, sliceRangeHint };
  }

  if (!imaging || sliceCount <= 0) {
    warnings.push('No CT DICOM series uploaded for this patient case.');
    return { status: 'no_imaging_data', warnings, sources, sliceRangeHint };
  }

  sources.push(`CT Series (${sliceCount} slice${sliceCount === 1 ? '' : 's'})`);

  if (sliceCount <= 1 || !isVolumetric) {
    warnings.push('Single-slice / non-volumetric CT acquisition cannot capture full 3D anatomical extent.');
    return { status: 'partially_captured', warnings, sources, sliceRangeHint };
  }

  if (zCov !== null && zCov < 20 && !hasPatientMesh && !hasActiveLandmarks) {
    warnings.push(`CT Z-coverage (${zCov.toFixed(1)} mm) is severely truncated for ${spec.label}.`);
    return { status: 'not_captured', warnings, sources, sliceRangeHint };
  }

  if (zCov !== null && zCov < spec.minZCoverageMm) {
    warnings.push(`CT Z-coverage (${zCov.toFixed(1)} mm) is below recommended ${spec.minZCoverageMm} mm span for ${spec.label}.`);
    return { status: 'partially_captured', warnings, sources, sliceRangeHint };
  }

  if (hasGaps) {
    warnings.push(`CT series contains inter-slice spacing gaps: ${gapWarnings.slice(0, 2).join('; ') || 'check slice continuity.'}`);
    return { status: 'partially_captured', warnings, sources, sliceRangeHint };
  }

  return { status: 'captured', warnings, sources, sliceRangeHint };
}

function computeSegmentationCoverage(
  spec: StructureSpec,
  researchCase: ResearchCase,
  meshes: MeshArtifact[],
): {
  status: SegmentationCoverageStatus;
  issues: string[];
  sources: string[];
  needsReview: boolean;
  sharedSegmentationWith: string | null;
  segmentationSharingNote: string | null;
  resolvedMesh: MeshArtifact | null;
} {
  const segJob = researchCase.segmentationJob as ExtendedSegJob | undefined;
  const issues: string[] = [];
  const sources: string[] = [];
  let needsReview = false;
  let sharedWith: string | null = null;
  let sharingNote: string | null = null;
  let resolvedMesh: MeshArtifact | null = null;

  const patientMeshes = meshes.filter((m) => !m.isDemoMesh);
  const demoMeshes = meshes.filter((m) => m.isDemoMesh);
  const meshTargets = new Set(spec.meshStructures);

  const matchingPatientMeshes = patientMeshes.filter((m) => meshTargets.has(m.structure));
  const separatedMeshes = patientMeshes.filter((m) => {
    const matchesTarget =
      spec.key === 'glenoid' || spec.key === 'glenoid_rim'
        ? m.structure === 'glenoid'
        : meshTargets.has(m.structure);
    return matchesTarget && m.structure !== 'combined';
  });

  const segStatus = segJob?.status || '';
  const targetsRequested = new Set<string>(segJob?.targetStructures || []);
  const reconStatus = segJob?.reconstructionStatus || '';

  const scapulaVox = segJob?.scapulaVoxelCount || 0;
  const humerusVox = segJob?.humerusVoxelCount || 0;
  const glenoidVox = segJob?.glenoidVoxelCount || 0;
  const totalVox = segJob?.voxelCount || 0;

  let hasTargetVoxels = false;
  if (spec.segTarget === 'scapula') {
    hasTargetVoxels = scapulaVox > 0 || (totalVox > 0 && targetsRequested.has('scapula'));
  } else if (spec.segTarget === 'humerus') {
    hasTargetVoxels = humerusVox > 0 || (totalVox > 0 && targetsRequested.has('humerus'));
  } else if (spec.segTarget === 'glenoid') {
    hasTargetVoxels = glenoidVox > 0 || (spec.key === 'glenoid' && (targetsRequested.has('glenoid') || scapulaVox > 0));
  }

  if (segJob && segStatus === 'completed') {
    sources.push(`Segmentation v${segJob.version || 1} (${segJob.modelName || 'threshold-hu'})`);
    if (segJob.isManuallyCorrected) sources.push('Manually corrected mask');
    if (reconStatus === 'outdated') {
      needsReview = true;
      issues.push('Segmentation mask was edited after the 3D mesh was built; rebuild mesh before relying on geometry.');
      return {
        status: 'outdated_needs_rebuild',
        issues,
        sources,
        needsReview,
        sharedSegmentationWith: spec.sharedMaskHost,
        segmentationSharingNote: spec.sharedMaskHost
          ? `Sub-region shares ${spec.sharedMaskHost} mask (pending mesh rebuild).`
          : null,
        resolvedMesh: separatedMeshes[separatedMeshes.length - 1] || matchingPatientMeshes[matchingPatientMeshes.length - 1] || null,
      };
    }
  }

  if (segJob) {
    const overlapVox = segJob.overlapVoxelCount || 0;
    if (segJob.separationStatus === 'manual_review_required' || overlapVox > 0) {
      if (spec.parentGroup === 'scapula' || spec.parentGroup === 'humerus') {
        needsReview = true;
        issues.push(`Bone separation requires manual review (overlap voxels: ${overlapVox}).`);
      }
    }
    if ((spec.key === 'glenoid' || spec.key === 'glenoid_rim') && segJob.glenoidStatus === 'manual_review_required') {
      needsReview = true;
      issues.push('Glenoid subregion is heuristically derived from scapular CT geometry and requires manual verification.');
    }
  }

  if (separatedMeshes.length > 0) {
    const latest = separatedMeshes[separatedMeshes.length - 1];
    resolvedMesh = latest;
    const meshStruct = latest.structure || spec.segTarget;
    if (spec.anatomyRole === 'subregion_of_parent_bone' && meshStruct !== spec.key) {
      sharedWith = meshStruct;
      sharingNote = `No dedicated standalone ${spec.label.toLowerCase()} mask exists; assessed on the separated ${meshStruct} surface mesh paired with anatomical landmarks.`;
      sources.push(
        `Shared ${meshStruct} surface mesh (v${latest.version || 1}, ${latest.vertexCount || 0} verts; sub-region not independently masked)`,
      );
    } else {
      sources.push(`Mesh (${meshStruct}, v${latest.version || 1}, ${latest.vertexCount || 0} verts)`);
    }
    if (latest.unitVerified === false || latest.unit === undefined || latest.unit === 'unknown') {
      needsReview = true;
      issues.push(`Mesh metric unit is unverified (${latest.unit || 'unknown'}).`);
    }
    return {
      status: 'segmented_separated',
      issues,
      sources,
      needsReview,
      sharedSegmentationWith: sharedWith,
      segmentationSharingNote: sharingNote,
      resolvedMesh,
    };
  }

  if (matchingPatientMeshes.length > 0) {
    const latest = matchingPatientMeshes[matchingPatientMeshes.length - 1];
    resolvedMesh = latest;
    const meshStruct = latest.structure || 'combined';
    sharedWith = meshStruct !== spec.key ? meshStruct : null;
    sharingNote = sharedWith
      ? `Derived from ${meshStruct} surface mesh without standalone ${spec.label.toLowerCase()} separation.`
      : null;
    sources.push(`Parent/combined patient mesh (${latest.filename}, v${latest.version || 1})`);
    if (latest.unitVerified === false || latest.unit === undefined || latest.unit === 'unknown') {
      needsReview = true;
      issues.push(`Mesh metric unit is unverified (${latest.unit || 'unknown'}).`);
    }
    if (spec.segTarget !== 'combined') {
      needsReview = true;
      issues.push(`No dedicated separated ${spec.label.toLowerCase()} mesh exists; derived from ${meshStruct} surface.`);
    }
    return {
      status: 'segmented_combined',
      issues,
      sources,
      needsReview,
      sharedSegmentationWith: sharedWith,
      segmentationSharingNote: sharingNote,
      resolvedMesh,
    };
  }

  if (hasTargetVoxels && segStatus === 'completed') {
    if (spec.sharedMaskHost) {
      sharedWith = spec.sharedMaskHost;
      sharingNote = `Relies on ${spec.sharedMaskHost} voxel mask pending 3D surface reconstruction.`;
    }
    issues.push(`${spec.label} voxel mask exists, but a 3D surface mesh has not been reconstructed yet.`);
    return {
      status: 'mask_only_no_mesh',
      issues,
      sources,
      needsReview,
      sharedSegmentationWith: sharedWith,
      segmentationSharingNote: sharingNote,
      resolvedMesh: null,
    };
  }

  if (researchCase.isDemo && demoMeshes.length > 0) {
    const matchingDemo = demoMeshes.filter((m) => meshTargets.has(m.structure) || m.structure === 'scapula');
    if (matchingDemo.length > 0) {
      sources.push(`DEMO Reference Mesh (${matchingDemo[0].filename})`);
      needsReview = true;
      issues.push('Uses synthetic DEMO baseline geometry rather than segmented patient DICOM voxels.');
      return {
        status: 'segmented_combined',
        issues,
        sources,
        needsReview,
        sharedSegmentationWith: matchingDemo[0].structure || 'demo',
        segmentationSharingNote: 'Synthetic DEMO reference mesh (not derived from patient CT voxels).',
        resolvedMesh: matchingDemo[0],
      };
    }
  }

  issues.push(`${spec.label} has not been segmented or meshed.`);
  return {
    status: 'not_segmented',
    issues,
    sources,
    needsReview,
    sharedSegmentationWith: null,
    segmentationSharingNote: null,
    resolvedMesh: null,
  };
}

function buildSnapshot(
  spec: StructureSpec,
  imaging: CTSliceMetadata | undefined,
  segJob: ExtendedSegJob | undefined,
  structMesh: MeshArtifact | undefined,
  activeLandmarks: AnatomicalLandmark[],
  registration: Record<string, unknown>,
  ctCoverageOverride: unknown,
): Record<string, unknown> {
  return {
    structureKey: spec.key,
    seriesInstanceUid: imaging?.seriesInstanceUid ?? null,
    sliceCount: imaging?.sliceCount || 0,
    zCoverageMm: imaging?.zCoverageMm ?? null,
    orientationValid: imaging?.orientationValidation ? Boolean(imaging.orientationValidation.valid) : null,
    spacingValid: imaging?.spacingValidation ? Boolean(imaging.spacingValidation.valid) : null,
    segJobId: segJob?.jobId ?? null,
    segVersion: segJob?.version ?? null,
    segReconStatus: segJob?.reconstructionStatus ?? null,
    meshId: structMesh?.id ?? null,
    meshVersion: structMesh?.version ?? null,
    meshSha256: structMesh?.sha256 ?? null,
    meshUnitVerified: structMesh?.unitVerified ?? null,
    landmarks: [...activeLandmarks]
      .sort((a, b) => (a.id || '').localeCompare(b.id || ''))
      .map((lm) => [
        lm.id || '',
        lm.name || '',
        lm.updatedAt || lm.createdAt || '',
        String(lm.modelVersion || 1),
        (lm as AnatomicalLandmark & { verificationStatus?: string }).verificationStatus || 'unverified',
        (lm.coordinatesMm || []).map((c) => Number(c).toFixed(3)),
      ]),
    registrationStatus: (registration.status as string) ?? null,
    ctCoverageOverride: (ctCoverageOverride as string) ?? null,
  };
}

function describeSnapshotDrift(
  verifiedSnapshot: Record<string, unknown>,
  currentSnapshot: Record<string, unknown>,
): string | null {
  const changed: string[] = [];
  if (
    verifiedSnapshot.seriesInstanceUid !== currentSnapshot.seriesInstanceUid ||
    verifiedSnapshot.sliceCount !== currentSnapshot.sliceCount
  ) {
    changed.push('CT series updated');
  }
  if (verifiedSnapshot.segJobId !== currentSnapshot.segJobId || verifiedSnapshot.segVersion !== currentSnapshot.segVersion) {
    changed.push('segmentation updated');
  }
  if (
    verifiedSnapshot.meshId !== currentSnapshot.meshId ||
    verifiedSnapshot.meshVersion !== currentSnapshot.meshVersion ||
    verifiedSnapshot.meshSha256 !== currentSnapshot.meshSha256
  ) {
    changed.push('3D mesh updated');
  }
  if (JSON.stringify(verifiedSnapshot.landmarks || []) !== JSON.stringify(currentSnapshot.landmarks || [])) {
    changed.push('anatomical landmarks modified');
  }
  if (verifiedSnapshot.registrationStatus !== currentSnapshot.registrationStatus) {
    changed.push('coordinate registration changed');
  }
  if (
    verifiedSnapshot.orientationValid !== currentSnapshot.orientationValid ||
    verifiedSnapshot.spacingValid !== currentSnapshot.spacingValid
  ) {
    changed.push('CT geometry validation changed');
  }
  if (changed.length === 0) return null;
  return `Previously verified evidence became stale after ${changed.join(', ')}. Re-verification required.`;
}

/**
 * Deterministic client-side evidence intelligence evaluator used ONLY for synthetic DEMO cases
 * or offline preview when the FastAPI backend is disconnected.
 */
export function evaluateCaseEvidenceClient(researchCase: ResearchCase): EvidenceIntelligenceReport {
  const nowIso = new Date().toISOString();
  const imaging = researchCase.imaging;
  const segJob = researchCase.segmentationJob as ExtendedSegJob | undefined;
  const meshes = researchCase.meshes || [];
  const landmarks = researchCase.landmarks || [];
  const measurements = (researchCase.measurements || {}) as Record<string, unknown>;
  const boneQuality = (researchCase.boneQualityMetrics || {}) as Record<string, Record<string, unknown> | boolean | undefined>;
  const registration = (researchCase.registration || {}) as Record<string, unknown>;
  const persisted = (researchCase.evidenceIntelligence || {}) as Record<string, unknown>;
  const overridesByKey = (persisted.structureOverrides || {}) as Record<string, Record<string, unknown>>;

  const activeMesh = selectActiveMesh(meshes);
  const activeById = latestMeshesById(meshes);
  const patientMeshes = meshes.filter((m) => !m.isDemoMesh);
  const hasAnyPatientMesh = patientMeshes.length > 0;

  const ctOrientationValid = imaging?.orientationValidation
    ? Boolean(imaging.orientationValidation.valid)
    : null;
  const ctSpacingValid = imaging?.spacingValidation
    ? Boolean(imaging.spacingValidation.valid)
    : null;
  const ctGeometryInvalid = Boolean(
    imaging && (imaging.sliceCount || 0) > 0 && (ctOrientationValid === false || ctSpacingValid === false),
  );

  const structureRecords: StructureEvidenceRecord[] = [];
  const alerts: EvidenceAlert[] = [];

  if (ctGeometryInvalid) {
    const geomProblems: string[] = [];
    if (ctOrientationValid === false) geomProblems.push('invalid DICOM orientation cosines');
    if (ctSpacingValid === false) geomProblems.push('invalid pixel/slice spacing');
    alerts.push({
      severity: 'critical',
      code: 'INVALID_CT_GEOMETRY',
      message: `DICOM CT geometry validation failed (${geomProblems.join(' and ')}). Anatomical verification and quantitative measurements are blocked until imaging headers are repaired.`,
    });
  }

  for (const spec of STRUCTURE_DEFINITIONS) {
    const override = overridesByKey[spec.key] || {};
    const matchedLandmarks: MatchedLandmark[] = [];
    const missingLandmarks: string[] = [];
    const activeMatched: MatchedLandmark[] = [];
    const staleMatched: MatchedLandmark[] = [];
    const unverifiedLandmarks: string[] = [];

    for (const reqLm of spec.requiredLandmarks) {
      const hits = matchLandmarks(landmarks, reqLm, activeById);
      if (hits.length === 0) {
        missingLandmarks.push(reqLm);
      } else {
        matchedLandmarks.push(...hits);
        for (const h of hits) {
          if (h._isStale) {
            staleMatched.push(h);
          } else {
            activeMatched.push(h);
            if ((h as AnatomicalLandmark & { verificationStatus?: string }).verificationStatus !== 'verified') {
              unverifiedLandmarks.push(h.name || reqLm);
            }
          }
        }
      }
    }

    if (['scapula', 'glenoid', 'humerus', 'humeral_head'].includes(spec.key)) {
      for (const lm of landmarks) {
        if (lm.structure === spec.parentGroup && !matchedLandmarks.some((m) => m.id === lm.id)) {
          const currentMesh = lm.modelId ? activeById.get(lm.modelId) : undefined;
          const isStale = Boolean(
            activeById.size > 0 &&
              lm.modelId &&
              (!currentMesh || (lm.modelVersion || 1) !== (currentMesh.version || 1)),
          );
          if (!isStale && !activeMatched.some((a) => a.name === lm.name)) {
            activeMatched.push({ ...lm, _isStale: false });
          }
        }
      }
    }

    const ctRes = computeCtCoverage(spec, imaging, override, hasAnyPatientMesh, activeMatched.length > 0);
    const segRes = computeSegmentationCoverage(spec, researchCase, meshes);

    const structMesh =
      segRes.resolvedMesh ||
      [...patientMeshes].reverse().find((m) => spec.meshStructures.includes(m.structure)) ||
      activeMesh;
    const unitVerified = structMesh?.unitVerified ?? null;
    const coordUnit = structMesh?.unit ?? null;
    const bqGroup = (boneQuality[spec.parentGroup] || {}) as Record<string, unknown>;
    const meshQualityNotes: string[] = [];
    if (structMesh?.qualityChecks && structMesh.qualityChecks.watertight === false) {
      meshQualityNotes.push(`Non-watertight surface (${structMesh.qualityChecks.boundaryEdgeCount ?? '?'} boundary edges)`);
    }
    if (registration.status === 'invalidated') {
      meshQualityNotes.push('Coordinate registration invalidated after model update.');
    }

    const qualityIndicators: EvidenceQualityIndicators = {
      hasCtVolume: Boolean(imaging && (imaging.sliceCount || 0) > 0),
      isVolumetricSeries: imaging
        ? imaging.isVolumetricSeries === undefined
          ? (imaging.sliceCount || 0) > 1
          : Boolean(imaging.isVolumetricSeries)
        : false,
      sliceCount: imaging?.sliceCount || 0,
      sliceThicknessMm: imaging?.sliceThicknessMm ?? null,
      sliceSpacingMm: imaging?.sliceSpacingMm ?? null,
      zCoverageMm: imaging?.zCoverageMm ?? null,
      hasGaps: Boolean(imaging?.hasGaps),
      gapWarnings: imaging?.gapWarnings || [],
      coordinateSystem: imaging?.coordinateSystem ?? null,
      orientationValid: ctOrientationValid,
      spacingValid: ctSpacingValid,
      unitVerified,
      coordinateUnit: coordUnit,
      separationStatus: segJob?.separationStatus ?? null,
      overlapVoxelCount: segJob?.overlapVoxelCount ?? null,
      reconstructionStatus: segJob?.reconstructionStatus ?? null,
      boneQualityCalibrated: typeof boneQuality.calibrated === 'boolean' ? boneQuality.calibrated : null,
      meanHu: typeof bqGroup.meanHu === 'number' ? bqGroup.meanHu : null,
      meshQualityNotes,
    };

    const currentSnapshot = buildSnapshot(
      spec,
      imaging,
      segJob,
      structMesh,
      activeMatched,
      registration,
      override.ctCoverageOverride,
    );
    const sourceVersionSummary: Record<string, unknown> = {
      seriesInstanceUid: currentSnapshot.seriesInstanceUid,
      segmentationVersion: currentSnapshot.segVersion,
      meshId: currentSnapshot.meshId,
      meshVersion: currentSnapshot.meshVersion,
      meshStructure: structMesh?.structure ?? null,
      activeLandmarkCount: activeMatched.length,
    };

    const evidenceSources = Array.from(new Set([...ctRes.sources, ...segRes.sources]));
    if (activeMatched.length > 0) evidenceSources.push(`${activeMatched.length} active anatomical landmark(s)`);
    if (Object.keys(bqGroup).length > 0) evidenceSources.push('Regional CT attenuation (HU) profile');

    const missingRequirements: string[] = [];
    if (ctGeometryInvalid) {
      if (ctOrientationValid === false) missingRequirements.push('Valid DICOM orientation cosines (ImageOrientationPatient).');
      if (ctSpacingValid === false) missingRequirements.push('Valid positive DICOM pixel/slice spacing metadata.');
    }
    if (ctRes.status === 'no_imaging_data' && !hasAnyPatientMesh && !researchCase.isDemo) {
      missingRequirements.push('Patient CT DICOM series has not been imported.');
    } else if (ctRes.status === 'not_captured') {
      missingRequirements.push(`${spec.label} lies outside the captured CT field of view.`);
    } else if (ctRes.status === 'partially_captured') {
      missingRequirements.push(...ctRes.warnings);
    }

    if (segRes.status === 'not_segmented' && ctRes.status !== 'not_captured') {
      missingRequirements.push(`No segmentation mask or 3D surface mesh exists for ${spec.label}.`);
    } else if (segRes.status === 'mask_only_no_mesh' || segRes.status === 'outdated_needs_rebuild' || segRes.needsReview) {
      missingRequirements.push(...segRes.issues);
    }

    for (const mLm of missingLandmarks) missingRequirements.push(`Missing landmark: ${mLm}`);
    if (staleMatched.length > 0) missingRequirements.push(`${staleMatched.length} landmark(s) belong to an outdated model version.`);

    const manualAction = override.verificationStatus as string | undefined;
    let verificationStaleReason = (override.staleReason as string) || null;
    if (manualAction === 'verified') {
      const verifiedSnapshot = override.verifiedSnapshot as Record<string, unknown> | undefined;
      if (verifiedSnapshot) {
        const drift = describeSnapshotDrift(verifiedSnapshot, currentSnapshot);
        if (drift) verificationStaleReason = drift;
      } else if (persisted.invalidatedByMutation) {
        verificationStaleReason = `Previously verified evidence invalidated after update: ${(persisted.lastMutationReason as string) || 'case geometry updated'}.`;
      }
    }

    let verificationStatus: VerificationState = 'unverified';
    if (manualAction === 'verified' && !verificationStaleReason && !ctGeometryInvalid) {
      verificationStatus = 'verified';
    } else if (manualAction === 'verified' && (verificationStaleReason || ctGeometryInvalid)) {
      verificationStatus = 'needs_manual_review';
    } else if (manualAction === 'needs_manual_review') {
      verificationStatus = 'needs_manual_review';
    } else if (manualAction === 'rejected') {
      verificationStatus = 'rejected';
    } else if (segRes.needsReview || researchCase.isDemo) {
      verificationStatus = 'needs_manual_review';
    }

    let status: EvidenceStatus;
    let rationale: string;
    let nextAction: string | null = null;

    if (ctGeometryInvalid) {
      status = 'INSUFFICIENT_EVIDENCE';
      rationale = `CT imaging geometry metadata is invalid for ${spec.label} (orientation or voxel spacing validation failed).`;
      nextAction = 'Re-export and re-upload valid DICOM CT series with intact orientation and spacing headers.';
    } else if (ctRes.status === 'not_captured') {
      status = 'NOT_CAPTURED';
      rationale = `${spec.label} was not captured within the scanned CT field of view (distinct from failed segmentation or anatomical absence).`;
      nextAction = 'Acquire wider-FOV CT scan or confirm anatomical exclusion in manual review.';
    } else if (verificationStatus === 'rejected') {
      status = 'INSUFFICIENT_EVIDENCE';
      rationale = `Evidence for ${spec.label} was explicitly rejected during manual verification.`;
      nextAction = 'Re-segment structure or upload corrected CT/mesh geometry.';
    } else if (ctRes.status === 'no_imaging_data' && !hasAnyPatientMesh && activeMatched.length === 0 && !researchCase.isDemo) {
      status = 'INSUFFICIENT_EVIDENCE';
      rationale = `No CT imaging series, 3D mesh, or anatomical landmarks exist for ${spec.label}.`;
      nextAction = 'Import multi-slice shoulder CT DICOM series in CT Imaging.';
    } else if (segRes.status === 'not_segmented' && !researchCase.isDemo) {
      if (ctRes.status === 'partially_captured' && (imaging?.sliceCount || 0) <= 1 && !hasAnyPatientMesh) {
        status = 'INSUFFICIENT_EVIDENCE';
        rationale = `Only a single 2D CT slice is available; 3D ${spec.label} geometry cannot be reconstructed.`;
        nextAction = 'Upload a volumetric multi-slice CT series or patient STL mesh.';
      } else {
        status = 'NOT_SEGMENTED';
        rationale = `CT imaging is available, but ${spec.label} has not been segmented or meshed yet.`;
        nextAction = 'Run CT bone segmentation and reconstruct the 3D surface mesh.';
      }
    } else if (segRes.status === 'outdated_needs_rebuild' || segRes.status === 'mask_only_no_mesh') {
      status = segRes.status === 'outdated_needs_rebuild' ? 'NEEDS_MANUAL_REVIEW' : 'PARTIALLY_ASSESSABLE';
      rationale = segRes.issues[0] || `${spec.label} requires surface reconstruction or review.`;
      nextAction = 'Rebuild 3D mesh from saved segmentation mask and verify contour alignment.';
    } else if (verificationStaleReason) {
      status = 'NEEDS_MANUAL_REVIEW';
      rationale = verificationStaleReason;
      nextAction = 'Inspect updated CT/mask/landmarks and re-verify anatomical evidence.';
    } else if (manualAction === 'needs_manual_review') {
      status = 'NEEDS_MANUAL_REVIEW';
      rationale = (override.reviewNotes as string) || `${spec.label} was flagged for manual review.`;
      nextAction = 'Inspect CT/mask overlay and 3D landmarks, then verify or correct.';
    } else if (
      manualAction === 'verified' &&
      !researchCase.isDemo &&
      missingLandmarks.length === 0 &&
      staleMatched.length === 0 &&
      unitVerified !== false &&
      ctRes.status !== ('not_captured' as CTCoverageStatus) &&
      segRes.status !== ('not_segmented' as SegmentationCoverageStatus)
    ) {
      status = 'VERIFIED';
      rationale = `Structure evidence manually verified by ${(override.verifiedBy as string) || 'reviewer'}.`;
    } else if (
      segRes.needsReview ||
      (ctRes.status === 'partially_captured' && segRes.status !== ('not_segmented' as SegmentationCoverageStatus)) ||
      researchCase.isDemo
    ) {
      if (researchCase.isDemo && missingLandmarks.length === 0 && segRes.status !== ('not_segmented' as SegmentationCoverageStatus)) {
        status = 'NEEDS_MANUAL_REVIEW';
        rationale = 'Synthetic DEMO reference dataset — not derived from a real patient CT segmentation.';
        nextAction = 'Upload a patient DICOM series for real patient-specific evidence.';
      } else if (ctRes.status === 'partially_captured' && missingLandmarks.length === 0) {
        status = 'PARTIALLY_ASSESSABLE';
        rationale = `${spec.label} is segmented, but CT series coverage or continuity is partial.`;
        nextAction = 'Review CT slice coverage bounds and verify landmarks before morphometry.';
      } else {
        status = 'NEEDS_MANUAL_REVIEW';
        rationale = segRes.issues[0] || ctRes.warnings[0] || `${spec.label} segmentation/landmarks require manual review.`;
        nextAction = 'Inspect segmentation contours and verify landmark placement.';
      }
    } else if (missingLandmarks.length > 0 || staleMatched.length > 0 || segRes.status === 'segmented_combined' || unitVerified === false) {
      status = 'PARTIALLY_ASSESSABLE';
      if (missingLandmarks.length > 0) {
        rationale = `${spec.label} surface is present, but landmark(s) missing: ${missingLandmarks.join(', ')}.`;
        nextAction = `Detect or manually place: ${missingLandmarks.join(', ')}.`;
      } else if (staleMatched.length > 0) {
        rationale = `${staleMatched.length} landmark(s) for ${spec.label} belong to an outdated 3D mesh version and require re-detection or re-placement.`;
        nextAction = 'Re-run landmark detection or update landmarks against the current mesh version.';
      } else if (unitVerified === false) {
        rationale = `${spec.label} mesh units are unverified; geometric scale requires verification.`;
        nextAction = 'Verify mesh coordinate units (mm) in 3D Reconstruction.';
      } else {
        rationale = `${spec.label} is part of a combined mesh without independent structure separation.`;
        nextAction = 'Separate bone components or verify structure boundaries manually.';
      }
    } else {
      status = 'ASSESSABLE';
      rationale = `${spec.label} has complete CT coverage, segmented geometry, and required landmarks ready for verification.`;
      nextAction = 'Confirm anatomical contours and sign off as Verified.';
    }

    structureRecords.push({
      caseId: researchCase.id,
      structureKey: spec.key,
      structureLabel: spec.label,
      parentGroup: spec.parentGroup,
      parentStructureKey: spec.parentStructureKey,
      childStructureKeys: spec.childStructureKeys,
      isSubstructure: spec.isSubstructure,
      anatomyRole: spec.anatomyRole,
      dependsOnStructures: spec.dependsOnStructures,
      sharedSegmentationWith: segRes.sharedSegmentationWith,
      segmentationSharingNote: segRes.segmentationSharingNote,
      status,
      statusRationale: rationale,
      ctCoverageStatus: ctRes.status,
      segmentationStatus: segRes.status,
      landmarkAvailability: {
        requiredCount: spec.requiredLandmarks.length,
        presentCount: spec.requiredLandmarks.length - missingLandmarks.length,
        missingLandmarks,
        staleCount: staleMatched.length,
        activeLandmarks: activeMatched.map((lm) => ({
          id: lm.id,
          name: lm.name,
          verificationStatus: (lm as AnatomicalLandmark & { verificationStatus?: string }).verificationStatus || 'unverified',
          provenance: lm.provenance,
        })),
      },
      qualityIndicators,
      measurementAvailability: { totalDependent: 0, computable: [], needsReview: [], notComputable: [] },
      evidenceSource: evidenceSources.length > 0 ? evidenceSources : ['No persisted artifacts'],
      sourceVersionSummary,
      verificationStatus,
      verifiedBy: (override.verifiedBy as string) || null,
      verifiedAt: (override.verifiedAt as string) || null,
      verificationStaleReason,
      reviewNotes: (override.reviewNotes as string) || null,
      missingRequirements: Array.from(new Set(missingRequirements)),
      recommendedNextAction: nextAction,
      sliceRangeHint: ctRes.sliceRangeHint,
      isManuallyOverridden: Object.keys(override).length > 0,
      evaluatedAt: nowIso,
      processingVersion: CLIENT_EVIDENCE_ENGINE_VERSION,
    });
  }

  const byKey = new Map<AnatomicalStructureKey, StructureEvidenceRecord>(
    structureRecords.map((r) => [r.structureKey, r]),
  );

  const measurementDependencies: MeasurementDependencyStatus[] = MEASUREMENT_SPECS.map((mSpec) => {
    const rawVal = measurements[mSpec.valueField] as number | string | null | undefined;
    const currentVal = rawVal === undefined ? null : rawVal;
    const structureStatuses: Record<string, string> = {};
    const missingRequirements: string[] = [];
    const reviewWarnings: string[] = [];
    let hasPartialOrReview = false;

    if (ctGeometryInvalid) {
      missingRequirements.push('CT orientation or spacing validation failed; spatial measurements are unreliable.');
    }

    for (const reqKey of mSpec.requiredStructures) {
      const rec = byKey.get(reqKey)!;
      structureStatuses[reqKey] = rec.status;
      if (rec.status === 'NOT_CAPTURED' || rec.status === 'NOT_SEGMENTED' || rec.status === 'INSUFFICIENT_EVIDENCE') {
        missingRequirements.push(`${rec.structureLabel} is ${rec.status}`);
      } else if (rec.status === 'PARTIALLY_ASSESSABLE' || rec.status === 'NEEDS_MANUAL_REVIEW') {
        hasPartialOrReview = true;
        reviewWarnings.push(`${rec.structureLabel} status is ${rec.status}`);
      }
    }

    for (const lmName of mSpec.requiredLandmarks) {
      const hits = matchLandmarks(landmarks, lmName, activeById).filter((h) => !h._isStale);
      if (hits.length === 0) {
        missingRequirements.push(`Required landmark '${lmName}' is not present`);
      } else if (hits.some((h) => (h as AnatomicalLandmark & { verificationStatus?: string }).verificationStatus !== 'verified')) {
        reviewWarnings.push(`Landmark '${lmName}' is unverified`);
      }
    }

    if (mSpec.requiresDistalHumerusFov) {
      const zCov = imaging?.zCoverageMm;
      if (zCov === undefined || zCov === null || zCov < 280) {
        missingRequirements.push('Distal humerus transepicondylar axis is outside typical proximal shoulder CT FOV (< 280 mm z-coverage).');
      }
    }

    if (mSpec.unit === 'mm' || mSpec.unit === 'deg') {
      const relevantMeshVerified = mSpec.requiredStructures
        .map((rk) => byKey.get(rk)?.qualityIndicators.unitVerified)
        .filter((uv): uv is boolean => typeof uv === 'boolean');
      if (mSpec.unit === 'mm' && relevantMeshVerified.some((uv) => uv === false)) {
        missingRequirements.push('Metric scale (mm) cannot be verified because mesh units are unverified.');
      } else if (activeMesh && activeMesh.unitVerified === false) {
        if (mSpec.unit === 'mm') {
          missingRequirements.push('Metric scale (mm) cannot be verified because active 3D mesh units are unverified.');
        } else {
          hasPartialOrReview = true;
          reviewWarnings.push('Active 3D mesh coordinate units are unverified.');
        }
      }
    }

    if (registration.status === 'invalidated') {
      hasPartialOrReview = true;
      reviewWarnings.push('Coordinate registration between CT and 3D model is invalidated.');
    }

    if (mSpec.algorithmicGated) {
      const expertWalchOk = measurements.walchExpertConfirmed === true;
      if (!expertWalchOk) {
        missingRequirements.push(
          'Automated Walch staging is gated pending paleoglenoid/neoglenoid facet segmentation, native joint-line erosion depth, and developmental dysplasia review.',
        );
      } else {
        hasPartialOrReview = true;
        reviewWarnings.push('Clinician-confirmed Walch annotation (algorithmic Walch staging remains gated).');
      }
    }

    if (mSpec.alwaysNeedsReview && mSpec.experimentalProtocolNote) {
      hasPartialOrReview = true;
      reviewWarnings.push(mSpec.experimentalProtocolNote);
    }

    if (researchCase.isDemo && currentVal !== null) {
      reviewWarnings.push('Value comes from synthetic DEMO baseline data rather than patient DICOM measurements.');
    }

    let computability: MeasurementComputability;
    let reportedVal: number | string | null;
    let explanation: string;

    if (missingRequirements.length > 0) {
      if (researchCase.isDemo && currentVal !== null) {
        computability = 'NEEDS_REVIEW';
        reportedVal = currentVal;
        explanation = `NEEDS_REVIEW (DEMO REFERENCE): Reference template value (${currentVal} ${mSpec.unit}) displayed; ${missingRequirements.join('; ')}`;
      } else {
        computability = 'NOT_COMPUTABLE';
        reportedVal = null;
        explanation = `NOT_COMPUTABLE: ${mSpec.label} cannot be reliably computed because: ${missingRequirements.join('; ')}`;
      }
    } else if (hasPartialOrReview || reviewWarnings.length > 0 || measurements.validationStatus === 'provisional_unvalidated' || currentVal === null) {
      computability = 'NEEDS_REVIEW';
      reportedVal = currentVal;
      explanation =
        currentVal === null
          ? 'NEEDS_REVIEW: Required anatomical evidence is ready or provisional, awaiting computation and clinician verification.'
          : `NEEDS_REVIEW: Value (${currentVal} ${mSpec.unit}) requires review — ${reviewWarnings.length > 0 ? reviewWarnings.join('; ') : 'provisional unvalidated status.'}`;
    } else {
      computability = 'COMPUTABLE';
      reportedVal = currentVal;
      explanation = `COMPUTABLE: All structural, landmark, coordinate frame, and unit dependencies satisfied (${currentVal} ${mSpec.unit}).`;
    }

    return {
      measurementKey: mSpec.key,
      measurementLabel: mSpec.label,
      category: mSpec.category,
      computability,
      currentValue: reportedVal,
      unit: mSpec.unit,
      requiredStructures: mSpec.requiredStructures,
      requiredLandmarks: mSpec.requiredLandmarks,
      requiredReferenceFrame: mSpec.requiredReferenceFrame,
      structureStatuses,
      missingRequirements: Array.from(new Set(missingRequirements)),
      reviewWarnings: Array.from(new Set(reviewWarnings)),
      explanation,
    };
  });

  for (const rec of structureRecords) {
    const deps = measurementDependencies.filter((m) => m.requiredStructures.includes(rec.structureKey));
    rec.measurementAvailability = {
      totalDependent: deps.length,
      computable: deps.filter((m) => m.computability === 'COMPUTABLE').map((m) => m.measurementKey),
      needsReview: deps.filter((m) => m.computability === 'NEEDS_REVIEW').map((m) => m.measurementKey),
      notComputable: deps.filter((m) => m.computability === 'NOT_COMPUTABLE').map((m) => m.measurementKey),
    };
  }

  if (!imaging && !hasAnyPatientMesh) {
    alerts.push({
      severity: 'critical',
      code: 'NO_PATIENT_IMAGING',
      message: 'No CT DICOM series uploaded. Patient-specific anatomical structures cannot be segmented or verified.',
    });
  } else if (imaging && (imaging.sliceCount || 0) <= 1) {
    alerts.push({
      severity: 'critical',
      code: 'NON_VOLUMETRIC_CT',
      message: 'Single-slice CT series uploaded. 3D shoulder bone segmentation and morphometry require multi-slice volumetric coverage.',
    });
  }
  if (imaging?.hasGaps) {
    alerts.push({
      severity: 'warning',
      code: 'CT_SLICE_GAPS',
      message: 'Uploaded CT series has inter-slice spacing gaps that may affect glenoid or humeral surface accuracy.',
    });
  }
  if (segJob?.reconstructionStatus === 'outdated') {
    alerts.push({
      severity: 'warning',
      code: 'MESH_OUTDATED_AFTER_MASK_EDIT',
      message: 'Segmentation mask was manually corrected after mesh generation. Rebuild the 3D patient mesh before taking measurements.',
    });
  }
  if (segJob?.separationStatus === 'manual_review_required') {
    alerts.push({
      severity: 'warning',
      code: 'BONE_SEPARATION_REVIEW_REQUIRED',
      message: `Scapula/humerus separation flagged for manual review (overlap voxels: ${segJob.overlapVoxelCount ?? 0}).`,
    });
  }
  for (const rec of structureRecords) {
    if (rec.status === 'NOT_CAPTURED') {
      alerts.push({
        severity: 'warning',
        code: 'STRUCTURE_NOT_CAPTURED',
        structureKey: rec.structureKey,
        message: `${rec.structureLabel} is NOT_CAPTURED in the CT field of view; dependent measurements are marked NOT_COMPUTABLE.`,
      });
    } else if (rec.status === 'NOT_SEGMENTED' && rec.ctCoverageStatus !== 'no_imaging_data') {
      alerts.push({
        severity: 'info',
        code: 'STRUCTURE_NOT_SEGMENTED',
        structureKey: rec.structureKey,
        message: `${rec.structureLabel} is present in CT coverage but not yet segmented.`,
      });
    }
  }

  const summary: EvidenceSummaryCounts = {
    totalStructures: structureRecords.length,
    assessableCount: structureRecords.filter((r) => r.status === 'ASSESSABLE').length,
    verifiedCount: structureRecords.filter((r) => r.status === 'VERIFIED').length,
    partiallyAssessableCount: structureRecords.filter((r) => r.status === 'PARTIALLY_ASSESSABLE').length,
    needsManualReviewCount: structureRecords.filter((r) => r.status === 'NEEDS_MANUAL_REVIEW').length,
    notSegmentedCount: structureRecords.filter((r) => r.status === 'NOT_SEGMENTED').length,
    notCapturedCount: structureRecords.filter((r) => r.status === 'NOT_CAPTURED').length,
    insufficientEvidenceCount: structureRecords.filter((r) => r.status === 'INSUFFICIENT_EVIDENCE').length,
    computableMeasurementsCount: measurementDependencies.filter((m) => m.computability === 'COMPUTABLE').length,
    reviewMeasurementsCount: measurementDependencies.filter((m) => m.computability === 'NEEDS_REVIEW').length,
    notComputableMeasurementsCount: measurementDependencies.filter((m) => m.computability === 'NOT_COMPUTABLE').length,
  };

  let overallReadiness = 'INSUFFICIENT_EVIDENCE';
  if (summary.verifiedCount === summary.totalStructures) {
    overallReadiness = 'FULLY_VERIFIED';
  } else if (summary.verifiedCount + summary.assessableCount >= 6 && summary.insufficientEvidenceCount === 0) {
    overallReadiness = 'ASSESSABLE_PENDING_VERIFICATION';
  } else if (
    summary.verifiedCount + summary.assessableCount + summary.partiallyAssessableCount + summary.needsManualReviewCount >
    0
  ) {
    overallReadiness = 'PARTIAL_EVIDENCE_REVIEW_REQUIRED';
  }

  return {
    caseId: researchCase.id,
    caseName: researchCase.name,
    affectedSide: researchCase.demographics.affectedSide,
    isDemoCase: Boolean(researchCase.isDemo),
    evaluatedAt: nowIso,
    processingVersion: CLIENT_EVIDENCE_ENGINE_VERSION,
    overallReadiness,
    summary,
    structures: structureRecords,
    measurementDependencies,
    alerts,
    auditHistoryCount: 0,
    limitationsNotice: researchCase.isDemo
      ? 'DEMO DATA / Client Preview: Evaluation derived from synthetic reference dataset. Upload a real patient CT case for backend-verified evidence.'
      : 'Offline client preview only. Connect to the FastAPI backend to persist clinician verification and audit records.',
  };
}
