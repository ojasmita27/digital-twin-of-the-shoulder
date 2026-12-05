/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { ResearchCase, MeshArtifact } from '../../types/case';
import {
  AnatomicalStructureKey,
  EvidenceAuditEntry,
  EvidenceIntelligenceReport,
  EvidenceStatus,
  MeasurementComputability,
  StructureEvidenceRecord,
  StructureVerificationRequest,
} from '../../types/evidence';
import { apiClient } from '../../services/apiClient';
import { evaluateCaseEvidenceClient } from '../../services/evidenceEvaluator';
import { ShoulderScene } from '../three/ShoulderScene';
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  Box,
  CheckCircle2,
  ClipboardCheck,
  Clock,
  Eye,
  EyeOff,
  FileSearch,
  History,
  Info,
  Layers,
  Loader2,
  RefreshCw,
  Ruler,
  Scan,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from 'lucide-react';

interface EvidenceIntelligenceViewProps {
  activeCase: ResearchCase | null;
  selectedStructure: AnatomicalStructureKey | null;
  onSelectStructure: (key: AnatomicalStructureKey | null) => void;
  onNavigateToWorkspace: (
    route: 'imaging' | 'segmentation' | 'anatomy3d' | 'measurements',
    opts?: { structure?: AnatomicalStructureKey; targetSlice?: number },
  ) => void;
  onCaseEvidenceUpdated?: (caseId: string) => void;
}

const STATUS_BADGE_MAP: Record<
  EvidenceStatus,
  { label: string; badgeClass: string; dotClass: string }
> = {
  VERIFIED: {
    label: 'Clinician verified',
    badgeClass:
      'bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800/60',
    dotClass: 'bg-emerald-500',
  },
  ASSESSABLE: {
    label: 'Ready for verification',
    badgeClass:
      'bg-teal-50 text-teal-800 border-teal-200 dark:bg-cyan-950/40 dark:text-cyan-300 dark:border-cyan-800/60',
    dotClass: 'bg-teal-500',
  },
  PARTIALLY_ASSESSABLE: {
    label: 'Partially assessable',
    badgeClass:
      'bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800/60',
    dotClass: 'bg-amber-500',
  },
  NEEDS_MANUAL_REVIEW: {
    label: 'Needs manual review',
    badgeClass:
      'bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800/60',
    dotClass: 'bg-amber-500',
  },
  NOT_SEGMENTED: {
    label: 'Segmentation missing',
    badgeClass:
      'bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800/70 dark:text-slate-300 dark:border-slate-700',
    dotClass: 'bg-slate-400',
  },
  NOT_CAPTURED: {
    label: 'Outside scan FOV',
    badgeClass:
      'bg-purple-50 text-purple-800 border-purple-200 dark:bg-purple-950/40 dark:text-purple-300 dark:border-purple-800/60',
    dotClass: 'bg-purple-500',
  },
  INSUFFICIENT_EVIDENCE: {
    label: 'Insufficient image / data',
    badgeClass:
      'bg-rose-50 text-rose-800 border-rose-200 dark:bg-rose-950/40 dark:text-rose-300 dark:border-rose-800/60',
    dotClass: 'bg-rose-500',
  },
};

const COMPUTABILITY_STYLE: Record<MeasurementComputability, string> = {
  COMPUTABLE:
    'bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800/60',
  NEEDS_REVIEW:
    'bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800/60',
  NOT_COMPUTABLE:
    'bg-rose-50 text-rose-800 border-rose-200 dark:bg-rose-950/40 dark:text-rose-300 dark:border-rose-800/60',
};

const COMPUTABILITY_LABEL: Record<MeasurementComputability, string> = {
  COMPUTABLE: 'Computable',
  NEEDS_REVIEW: 'Needs review',
  NOT_COMPUTABLE: 'Not computable',
};

const READINESS_LABEL_MAP: Record<string, string> = {
  FULLY_VERIFIED: 'All 8 structures clinician verified',
  ASSESSABLE_PENDING_VERIFICATION: 'Artifacts complete — ready for sign-off',
  PARTIAL_EVIDENCE_REVIEW_REQUIRED: 'Partial evidence — review required',
  INSUFFICIENT_EVIDENCE: 'Insufficient imaging or segmentation',
  STALE_NEEDS_REEVALUATION: 'Stale after upstream update',
};

function formatHumanSlug(val: string | null | undefined): string {
  if (!val) return 'Unknown';
  return val.replace(/_/g, ' ');
}

export const EvidenceIntelligenceView: React.FC<EvidenceIntelligenceViewProps> = ({
  activeCase,
  selectedStructure,
  onSelectStructure,
  onNavigateToWorkspace,
  onCaseEvidenceUpdated,
}) => {
  const [report, setReport] = useState<EvidenceIntelligenceReport | null>(null);
  const [auditEntries, setAuditEntries] = useState<EvidenceAuditEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [submittingAction, setSubmittingAction] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);
  const [isOfflinePreview, setIsOfflinePreview] = useState(false);
  const [reviewNotes, setReviewNotes] = useState('');
  const [auditScope, setAuditScope] = useState<'selected' | 'all'>('selected');
  const [guideOpen, setGuideOpen] = useState(false);

  // Optional patient 3D STL buffers for embedded anatomy focus viewport
  const [scapulaBuffer, setScapulaBuffer] = useState<ArrayBuffer | null>(null);
  const [humerusBuffer, setHumerusBuffer] = useState<ArrayBuffer | null>(null);
  const [glenoidBuffer, setGlenoidBuffer] = useState<ArrayBuffer | null>(null);
  const [combinedBuffer, setCombinedBuffer] = useState<ArrayBuffer | null>(null);

  const loadEvidence = useCallback(async () => {
    if (!activeCase) {
      setReport(null);
      setAuditEntries([]);
      return;
    }

    if (activeCase.isDemo) {
      setReport(evaluateCaseEvidenceClient(activeCase));
      setAuditEntries([]);
      setIsOfflinePreview(true);
      setErrorMsg(null);
      return;
    }

    setLoading(true);
    setErrorMsg(null);
    const [evRes, audRes] = await Promise.all([
      apiClient.getCaseEvidence(activeCase.id),
      apiClient.getEvidenceAudit(activeCase.id),
    ]);
    setLoading(false);

    if (evRes.data) {
      setReport(evRes.data);
      setIsOfflinePreview(false);
    } else {
      // Offline / backend unavailable fallback with explicit disclosure banner
      setReport(evaluateCaseEvidenceClient(activeCase));
      setIsOfflinePreview(true);
      if (evRes.error) {
        setErrorMsg(
          `Backend evidence endpoint unavailable (${evRes.error}). Showing local offline preview; verification actions require FastAPI connection.`,
        );
      }
    }

    if (audRes.data) {
      setAuditEntries(audRes.data);
    } else {
      setAuditEntries([]);
    }
  }, [activeCase]);

  useEffect(() => {
    void loadEvidence();
  }, [loadEvidence]);

  // Select default structure (glenoid or first structure) when report arrives
  useEffect(() => {
    if (!report || report.structures.length === 0) return;
    if (!selectedStructure || !report.structures.some((s) => s.structureKey === selectedStructure)) {
      onSelectStructure(report.structures.find((s) => s.structureKey === 'glenoid')?.structureKey || report.structures[0].structureKey);
    }
  }, [report, selectedStructure, onSelectStructure]);

  // Download patient 3D STL meshes for synchronized preview viewport
  useEffect(() => {
    let cancelled = false;
    if (!activeCase || activeCase.isDemo) {
      setScapulaBuffer(null);
      setHumerusBuffer(null);
      setGlenoidBuffer(null);
      setCombinedBuffer(null);
      return;
    }

    const patientMeshes = (activeCase.meshes || []).filter((m) => !m.isDemoMesh) as MeshArtifact[];
    const scap = [...patientMeshes].reverse().find((m) => m.structure === 'scapula');
    const hum = [...patientMeshes].reverse().find((m) => m.structure === 'humerus');
    const glen = [...patientMeshes].reverse().find((m) => m.structure === 'glenoid');
    const fallback = !scap || !hum ? patientMeshes[patientMeshes.length - 1] : undefined;

    if (scap && hum) {
      Promise.all([
        apiClient.downloadModel(activeCase.id, scap.id),
        apiClient.downloadModel(activeCase.id, hum.id),
        glen ? apiClient.downloadModel(activeCase.id, glen.id) : Promise.resolve({ data: null }),
      ]).then(([sRes, hRes, gRes]) => {
        if (cancelled) return;
        setScapulaBuffer(sRes.data || null);
        setHumerusBuffer(hRes.data || null);
        setGlenoidBuffer(gRes.data || null);
        setCombinedBuffer(null);
      });
    } else if (fallback) {
      apiClient.downloadModel(activeCase.id, fallback.id).then((res) => {
        if (cancelled) return;
        setScapulaBuffer(null);
        setHumerusBuffer(null);
        setGlenoidBuffer(null);
        setCombinedBuffer(res.data || null);
      });
    } else {
      setScapulaBuffer(null);
      setHumerusBuffer(null);
      setGlenoidBuffer(null);
      setCombinedBuffer(null);
    }

    return () => {
      cancelled = true;
    };
  }, [activeCase?.id, activeCase?.isDemo, activeCase?.meshes]);

  const activeRecord: StructureEvidenceRecord | null = useMemo(() => {
    if (!report) return null;
    return (
      report.structures.find((s) => s.structureKey === selectedStructure) ||
      report.structures[0] ||
      null
    );
  }, [report, selectedStructure]);

  useEffect(() => {
    setReviewNotes('');
  }, [activeCase?.id, activeRecord?.structureKey]);

  const handleRefreshEvaluate = async () => {
    if (!activeCase) return;
    if (activeCase.isDemo) {
      setReport(evaluateCaseEvidenceClient(activeCase));
      setActionSuccess('Re-evaluated synthetic DEMO baseline locally.');
      return;
    }
    setLoading(true);
    setErrorMsg(null);
    setActionSuccess(null);
    const res = await apiClient.evaluateCaseEvidence(activeCase.id, 'manual_refresh');
    setLoading(false);
    if (res.data) {
      setReport(res.data);
      setIsOfflinePreview(false);
      setActionSuccess('Evidence intelligence re-evaluated and persisted to case store.');
      const aud = await apiClient.getEvidenceAudit(activeCase.id);
      if (aud.data) setAuditEntries(aud.data);
      onCaseEvidenceUpdated?.(activeCase.id);
    } else {
      setErrorMsg(res.error || 'Failed to refresh evidence evaluation.');
    }
  };

  const handleStructureAction = async (action: StructureVerificationRequest['action']) => {
    if (!activeCase || !activeRecord) return;
    if (activeCase.isDemo || isOfflinePreview) {
      setErrorMsg(
        activeCase.isDemo
          ? 'Synthetic DEMO cases cannot be clinically verified. Create or open a real patient case.'
          : 'Connect to the FastAPI backend to submit structure verification actions.',
      );
      return;
    }

    setSubmittingAction(action);
    setErrorMsg(null);
    setActionSuccess(null);

    const payload: StructureVerificationRequest = {
      action,
      notes: reviewNotes.trim() || undefined,
    };

    const res = await apiClient.verifyEvidenceStructure(
      activeCase.id,
      activeRecord.structureKey,
      payload,
    );
    setSubmittingAction(null);

    if (res.data) {
      setReport(res.data);
      setReviewNotes('');
      setActionSuccess(`Recorded '${action}' for ${activeRecord.structureLabel}.`);
      const aud = await apiClient.getEvidenceAudit(activeCase.id);
      if (aud.data) setAuditEntries(aud.data);
      onCaseEvidenceUpdated?.(activeCase.id);
    } else {
      setErrorMsg(res.error || `Verification action '${action}' was rejected by backend.`);
    }
  };

  const filteredAudit = useMemo(() => {
    if (auditScope === 'all' || !activeRecord) return auditEntries;
    return auditEntries.filter(
      (entry) => entry.structureKey === activeRecord.structureKey || entry.structureKey === 'case',
    );
  }, [auditEntries, auditScope, activeRecord]);

  if (!activeCase) {
    return (
      <div className="max-w-4xl mx-auto p-8 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl text-center space-y-3">
        <FileSearch className="w-10 h-10 text-slate-400 mx-auto" />
        <h2 className="text-base font-semibold text-slate-800 dark:text-slate-100">
          No Research Case Selected
        </h2>
        <p className="text-xs text-slate-500 dark:text-slate-400">
          Select or create a patient research case to run Anatomy-Aware Evidence Intelligence.
        </p>
      </div>
    );
  }

  const verifyBlockReason = (() => {
    if (!activeRecord) return 'No structure selected.';
    if (activeCase.isDemo) return 'DEMO baseline cannot be verified.';
    if (isOfflinePreview) return 'Backend API unavailable.';
    if (
      activeRecord.qualityIndicators.orientationValid === false ||
      activeRecord.qualityIndicators.spacingValid === false
    ) {
      return 'CT orientation or voxel spacing validation failed.';
    }
    if (
      activeRecord.status === 'NOT_CAPTURED' ||
      activeRecord.status === 'NOT_SEGMENTED' ||
      activeRecord.status === 'INSUFFICIENT_EVIDENCE'
    ) {
      return `Blocked while status is '${STATUS_BADGE_MAP[activeRecord.status].label}'.`;
    }
    if (activeRecord.landmarkAvailability.missingLandmarks.length > 0) {
      return `Missing required landmarks: ${activeRecord.landmarkAvailability.missingLandmarks.join(', ')}.`;
    }
    if ((activeRecord.landmarkAvailability.staleCount || 0) > 0) {
      return `${activeRecord.landmarkAvailability.staleCount} landmark(s) belong to an outdated 3D mesh version.`;
    }
    if (activeRecord.qualityIndicators.unitVerified === false) {
      return 'Mesh metric units are unverified.';
    }
    if (activeRecord.qualityIndicators.reconstructionStatus === 'outdated') {
      return '3D mesh needs rebuild after mask edit.';
    }
    return null;
  })();

  return (
    <div className="space-y-6 pb-12 max-w-7xl mx-auto">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 border-b border-slate-200 dark:border-slate-800/80 pb-5">
        <div>
          <div className="flex items-center gap-2 mb-1">
            <span className="text-[11px] font-mono uppercase tracking-wider text-teal-700 dark:text-cyan-400 font-semibold">
              Module 1 · Patient-Specific Evidence Intelligence
            </span>
            <span className="text-slate-300 dark:text-slate-700">·</span>
            <span className="text-xs font-mono text-slate-500 dark:text-slate-400">
              {activeCase.id} ({activeCase.demographics.affectedSide})
            </span>
          </div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-slate-100">
            Anatomy-Aware Evidence &amp; Verification Console
          </h1>
          <p className="text-xs text-slate-500 dark:text-slate-400 mt-1 max-w-3xl leading-relaxed">
            Deterministic, artifact-grounded check of CT field-of-view coverage, segmentation separation, landmark placement, metric calibration, and morphometric computability across 8 shoulder structures.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          {report && (
            <span className="px-3 py-1.5 rounded-md text-xs font-semibold border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200">
              {READINESS_LABEL_MAP[report.overallReadiness] || formatHumanSlug(report.overallReadiness)}
            </span>
          )}
          <button
            type="button"
            disabled={loading}
            onClick={handleRefreshEvaluate}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold bg-teal-600 hover:bg-teal-500 text-white dark:bg-cyan-500 dark:hover:bg-cyan-400 dark:text-slate-950 disabled:opacity-50 transition-colors cursor-pointer"
          >
            {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
            <span>Re-evaluate Evidence</span>
          </button>
        </div>
      </div>

      {/* Provenance & Limitations Notice + Clinician Interpretation Guide */}
      <div className="space-y-2">
        <div
          className={`p-3.5 rounded-lg border text-xs flex items-start justify-between gap-3 ${
            activeCase.isDemo || isOfflinePreview
              ? 'bg-amber-50 dark:bg-amber-950/30 border-amber-200 dark:border-amber-800/60 text-amber-900 dark:text-amber-200'
              : 'bg-slate-50 dark:bg-slate-900/70 border-slate-200 dark:border-slate-800 text-slate-700 dark:text-slate-300'
          }`}
        >
          <div className="flex items-start gap-2.5">
            <ShieldAlert className="w-4 h-4 shrink-0 mt-0.5 text-amber-600 dark:text-amber-400" />
            <div className="space-y-0.5">
              <div className="font-semibold">
                {activeCase.isDemo
                  ? 'SYNTHETIC DEMO BASELINE — Not derived from a clinical patient CT scan'
                  : 'Deterministic Artifact Audit (No Uncalibrated Confidence Scores)'}
              </div>
              <div className="text-[11px] opacity-90">
                {report?.limitationsNotice ||
                  'Statuses are derived strictly from persisted CT metadata, segmentation masks/meshes, landmarks, and clinician sign-offs.'}
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setGuideOpen((open) => !open)}
            className="shrink-0 text-[11px] font-medium text-teal-700 dark:text-cyan-400 hover:underline cursor-pointer"
          >
            {guideOpen ? 'Hide interpretation guide' : 'How to interpret this evidence'}
          </button>
        </div>

        {guideOpen && (
          <div className="p-4 rounded-lg bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 text-xs space-y-2">
            <div className="font-semibold text-slate-800 dark:text-slate-100">
              Clinician Quick Guide — Reading Evidence Statuses
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2.5 text-[11px] text-slate-600 dark:text-slate-300">
              <div className="p-2.5 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200/70 dark:border-slate-800">
                <strong className="text-purple-700 dark:text-purple-300">Outside scan FOV:</strong> Anatomical extent lies outside the scanned CT field of view (not a segmentation error).
              </div>
              <div className="p-2.5 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200/70 dark:border-slate-800">
                <strong className="text-slate-700 dark:text-slate-200">Segmentation missing:</strong> Region is captured in CT slices, but no bone mask or 3D mesh has been created yet.
              </div>
              <div className="p-2.5 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200/70 dark:border-slate-800">
                <strong className="text-amber-700 dark:text-amber-300">Partially assessable / Needs review:</strong> Shared parent mesh (no standalone sub-region mask), missing/stale landmarks, unverified mm scale, or upstream update.
              </div>
              <div className="p-2.5 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200/70 dark:border-slate-800">
                <strong className="text-teal-700 dark:text-cyan-300">Ready for verification:</strong> CT geometry, mesh, and required landmarks are present and awaiting clinician sign-off.
              </div>
              <div className="p-2.5 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200/70 dark:border-slate-800">
                <strong className="text-emerald-700 dark:text-emerald-300">Clinician verified:</strong> Snapshot-locked clinician sign-off. Automatically reverts to manual review if CT, mask, mesh, or landmarks change.
              </div>
              <div className="p-2.5 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200/70 dark:border-slate-800">
                <strong className="text-rose-700 dark:text-rose-300">Insufficient image / data:</strong> Missing CT, invalid DICOM orientation/spacing headers, or manually rejected evidence.
              </div>
            </div>
          </div>
        )}
      </div>

      {errorMsg && (
        <div className="p-3.5 rounded-lg bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-800/60 text-xs text-rose-800 dark:text-rose-200 flex items-start gap-2">
          <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
          <span>{errorMsg}</span>
        </div>
      )}

      {actionSuccess && (
        <div className="p-3.5 rounded-lg bg-emerald-50 dark:bg-emerald-950/30 border border-emerald-200 dark:border-emerald-800/60 text-xs text-emerald-800 dark:text-emerald-200 flex items-start gap-2">
          <CheckCircle2 className="w-4 h-4 shrink-0 mt-0.5" />
          <span>{actionSuccess}</span>
        </div>
      )}

      {/* Summary Strip */}
      {report && (
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg p-3.5">
            <div className="text-[10px] font-mono uppercase text-slate-400">Clinician Verified</div>
            <div className="text-xl font-bold font-mono text-emerald-600 dark:text-emerald-400 mt-1">
              {report.summary.verifiedCount} / {report.summary.totalStructures}
            </div>
          </div>
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg p-3.5">
            <div className="text-[10px] font-mono uppercase text-slate-400">Ready to Verify</div>
            <div className="text-xl font-bold font-mono text-teal-600 dark:text-cyan-400 mt-1">
              {report.summary.assessableCount}
            </div>
          </div>
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg p-3.5">
            <div className="text-[10px] font-mono uppercase text-slate-400">Needs Review / Partial</div>
            <div className="text-xl font-bold font-mono text-amber-600 dark:text-amber-400 mt-1">
              {report.summary.partiallyAssessableCount + report.summary.needsManualReviewCount}
            </div>
          </div>
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg p-3.5">
            <div className="text-[10px] font-mono uppercase text-slate-400">Seg Missing</div>
            <div className="text-xl font-bold font-mono text-slate-600 dark:text-slate-300 mt-1">
              {report.summary.notSegmentedCount}
            </div>
          </div>
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg p-3.5">
            <div className="text-[10px] font-mono uppercase text-slate-400">Outside FOV / Blocked</div>
            <div className="text-xl font-bold font-mono text-slate-700 dark:text-slate-200 mt-1">
              {report.summary.notCapturedCount + report.summary.insufficientEvidenceCount}
            </div>
          </div>
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg p-3.5">
            <div className="text-[10px] font-mono uppercase text-slate-400">Computable Metrics</div>
            <div className="text-xl font-bold font-mono text-slate-900 dark:text-slate-100 mt-1">
              {report.summary.computableMeasurementsCount} / {report.measurementDependencies.length}
            </div>
          </div>
        </div>
      )}

      {/* Case Alerts */}
      {report && report.alerts.length > 0 && (
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg p-4 space-y-2">
          <div className="text-[11px] font-mono uppercase tracking-wider text-slate-500 dark:text-slate-400 font-semibold flex items-center gap-1.5">
            <AlertTriangle className="w-3.5 h-3.5 text-amber-500" />
            <span>Evidence Alerts ({report.alerts.length})</span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
            {report.alerts.map((alert, idx) => (
              <button
                key={`${alert.code}-${idx}`}
                type="button"
                onClick={() => {
                  if (alert.structureKey) {
                    onSelectStructure(alert.structureKey as AnatomicalStructureKey);
                  }
                }}
                className={`text-left p-2.5 rounded border text-xs flex items-start gap-2 transition-colors ${
                  alert.severity === 'critical'
                    ? 'bg-rose-50/70 dark:bg-rose-950/20 border-rose-200 dark:border-rose-800/50 text-rose-800 dark:text-rose-200'
                    : alert.severity === 'warning'
                    ? 'bg-amber-50/70 dark:bg-amber-950/20 border-amber-200 dark:border-amber-800/50 text-amber-800 dark:text-amber-200'
                    : 'bg-slate-50 dark:bg-slate-950 border-slate-200 dark:border-slate-800 text-slate-700 dark:text-slate-300'
                }`}
              >
                <span className="font-mono text-[10px] font-semibold uppercase px-1.5 py-0.5 rounded bg-white/70 dark:bg-slate-900/70 shrink-0">
                  {alert.code}
                </span>
                <span className="text-[11px] leading-snug">{alert.message}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Main Split Inspector: 8 Structures (Left) + Structure Detail & 3D Preview (Right) */}
      {report && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
          {/* Left Structure Matrix (5 Cols) */}
          <div className="lg:col-span-5 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden shadow-xs">
            <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between bg-slate-50/70 dark:bg-slate-950/60">
              <span className="text-xs font-mono uppercase tracking-wider font-semibold text-slate-700 dark:text-slate-200">
                8 Shoulder Anatomical Structures
              </span>
              <span className="text-[11px] font-mono text-slate-400">
                Select to inspect &amp; highlight
              </span>
            </div>

            <div className="divide-y divide-slate-100 dark:divide-slate-800/70">
              {report.structures.map((rec) => {
                const badge = STATUS_BADGE_MAP[rec.status];
                const isSelected = activeRecord?.structureKey === rec.structureKey;
                return (
                  <button
                    key={rec.structureKey}
                    type="button"
                    onClick={() => onSelectStructure(rec.structureKey)}
                    className={`w-full text-left p-3.5 transition-colors cursor-pointer ${
                      isSelected
                        ? 'bg-teal-50/80 dark:bg-cyan-950/30 border-l-4 border-l-teal-600 dark:border-l-cyan-400'
                        : 'hover:bg-slate-50 dark:hover:bg-slate-800/40 border-l-4 border-l-transparent'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className={`w-2 h-2 rounded-full shrink-0 ${badge.dotClass}`} />
                        <span className="font-semibold text-sm text-slate-900 dark:text-slate-100 truncate">
                          {rec.structureLabel}
                        </span>
                        <span className="text-[10px] font-mono uppercase text-slate-400">
                          ({rec.parentGroup})
                        </span>
                      </div>
                      <span
                        className={`px-2 py-0.5 text-[10px] font-mono font-semibold rounded border shrink-0 ${badge.badgeClass}`}
                      >
                        {badge.label}
                      </span>
                    </div>

                    <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] font-mono text-slate-500 dark:text-slate-400">
                      <span>CT: {formatHumanSlug(rec.ctCoverageStatus)}</span>
                      <span>·</span>
                      <span>Seg: {formatHumanSlug(rec.segmentationStatus)}</span>
                      <span>·</span>
                      <span>
                        Landmarks: {rec.landmarkAvailability.presentCount}/{rec.landmarkAvailability.requiredCount}
                      </span>
                    </div>

                    <p className="mt-1.5 text-[11px] text-slate-600 dark:text-slate-300 line-clamp-2 leading-relaxed">
                      {rec.statusRationale}
                    </p>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Right Structure Detail + Embedded Synchronized 3D Viewport (7 Cols) */}
          <div className="lg:col-span-7 space-y-4">
            {activeRecord && (
              <>
                <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg p-5 space-y-4 shadow-xs">
                  <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-slate-100 dark:border-slate-800 pb-3">
                    <div>
                      <div className="flex items-center gap-2">
                        <h2 className="text-lg font-bold text-slate-900 dark:text-slate-100">
                          {activeRecord.structureLabel}
                        </h2>
                        <span
                          className={`px-2 py-0.5 text-[10px] font-mono font-semibold rounded border ${
                            STATUS_BADGE_MAP[activeRecord.status].badgeClass
                          }`}
                        >
                          {STATUS_BADGE_MAP[activeRecord.status].label}
                        </span>
                      </div>
                      <p className="text-xs text-slate-600 dark:text-slate-300 mt-1">
                        {activeRecord.statusRationale}
                      </p>
                    </div>

                    {/* Cross-Workspace Deep-Link Buttons */}
                    <div className="flex flex-wrap gap-1.5 shrink-0">
                      <button
                        type="button"
                        onClick={() =>
                          onNavigateToWorkspace('anatomy3d', { structure: activeRecord.structureKey })
                        }
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded text-[11px] font-medium bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-200 cursor-pointer"
                      >
                        <Box className="w-3.5 h-3.5 text-teal-600 dark:text-cyan-400" />
                        <span>Inspect 3D</span>
                      </button>

                      {activeRecord.sliceRangeHint && (
                        <button
                          type="button"
                          onClick={() => {
                            const hint = activeRecord.sliceRangeHint!;
                            const midSlice = Math.round(
                              (hint.estimatedStartSlice + hint.estimatedEndSlice) / 2,
                            );
                            onNavigateToWorkspace('imaging', {
                              structure: activeRecord.structureKey,
                              targetSlice: midSlice,
                            });
                          }}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded text-[11px] font-medium bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-200 cursor-pointer"
                        >
                          <Scan className="w-3.5 h-3.5 text-teal-600 dark:text-cyan-400" />
                          <span>
                            Inspect CT ({activeRecord.sliceRangeHint.estimatedStartSlice}–
                            {activeRecord.sliceRangeHint.estimatedEndSlice})
                          </span>
                        </button>
                      )}

                      <button
                        type="button"
                        onClick={() =>
                          onNavigateToWorkspace('segmentation', { structure: activeRecord.structureKey })
                        }
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded text-[11px] font-medium bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-200 cursor-pointer"
                      >
                        <Layers className="w-3.5 h-3.5 text-teal-600 dark:text-cyan-400" />
                        <span>Segmentation</span>
                      </button>

                      <button
                        type="button"
                        onClick={() =>
                          onNavigateToWorkspace('measurements', { structure: activeRecord.structureKey })
                        }
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded text-[11px] font-medium bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-200 cursor-pointer"
                      >
                        <Ruler className="w-3.5 h-3.5 text-teal-600 dark:text-cyan-400" />
                        <span>Morphometry</span>
                      </button>
                    </div>
                  </div>

                  {/* Quality & Geometry Indicators */}
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5 text-[11px] font-mono">
                    <div className="p-2.5 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200/80 dark:border-slate-800">
                      <div className="text-slate-400 text-[10px] uppercase">CT Coverage</div>
                      <div className="font-semibold text-slate-800 dark:text-slate-200 mt-0.5 capitalize">
                        {formatHumanSlug(activeRecord.ctCoverageStatus)}
                      </div>
                      <div className="text-[10px] text-slate-500 mt-0.5">
                        {activeRecord.qualityIndicators.sliceCount > 0
                          ? `${activeRecord.qualityIndicators.sliceCount} slices · ${
                              activeRecord.qualityIndicators.zCoverageMm != null
                                ? `${activeRecord.qualityIndicators.zCoverageMm.toFixed(1)}mm Z`
                                : 'Z span unknown'
                            }`
                          : 'No slices'}
                      </div>
                    </div>

                    <div className="p-2.5 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200/80 dark:border-slate-800">
                      <div className="text-slate-400 text-[10px] uppercase">Segmentation &amp; Mesh</div>
                      <div className="font-semibold text-slate-800 dark:text-slate-200 mt-0.5 capitalize">
                        {formatHumanSlug(activeRecord.segmentationStatus)}
                      </div>
                      <div className="text-[10px] text-slate-500 mt-0.5">
                        Units: {activeRecord.qualityIndicators.coordinateUnit || 'unknown'} (
                        {activeRecord.qualityIndicators.unitVerified ? 'verified' : 'unverified'})
                      </div>
                    </div>

                    <div className="p-2.5 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200/80 dark:border-slate-800">
                      <div className="text-slate-400 text-[10px] uppercase">Landmarks &amp; HU</div>
                      <div className="font-semibold text-slate-800 dark:text-slate-200 mt-0.5">
                        {activeRecord.landmarkAvailability.presentCount} /{' '}
                        {activeRecord.landmarkAvailability.requiredCount} required
                      </div>
                      <div className="text-[10px] text-slate-500 mt-0.5">
                        {activeRecord.qualityIndicators.meanHu != null
                          ? `Mean ${activeRecord.qualityIndicators.meanHu.toFixed(0)} HU`
                          : 'HU profile not computed'}
                      </div>
                    </div>
                  </div>

                  {/* Stale Sign-Off Warning & Shared Segmentation Notice */}
                  {activeRecord.verificationStaleReason && (
                    <div className="p-3 rounded-md bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-800/60 text-xs text-amber-900 dark:text-amber-200 flex items-start gap-2">
                      <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5 text-amber-600 dark:text-amber-400" />
                      <div>
                        <div className="font-semibold">Prior Verification Invalidated</div>
                        <div className="text-[11px] mt-0.5">{activeRecord.verificationStaleReason}</div>
                      </div>
                    </div>
                  )}

                  {(activeRecord.sharedSegmentationWith || activeRecord.segmentationSharingNote) && (
                    <div className="p-3 rounded-md bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-xs text-slate-700 dark:text-slate-300 flex items-start gap-2">
                      <Info className="w-4 h-4 shrink-0 mt-0.5 text-teal-600 dark:text-cyan-400" />
                      <div>
                        <div className="font-semibold">
                          Shared Surface Provenance
                          {activeRecord.parentStructureKey
                            ? ` · Sub-region of ${formatHumanSlug(activeRecord.parentStructureKey)}`
                            : ''}
                        </div>
                        <div className="text-[11px] text-slate-600 dark:text-slate-400 mt-0.5">
                          {activeRecord.segmentationSharingNote ||
                            `Assessed on shared ${activeRecord.sharedSegmentationWith} surface geometry.`}
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Provenance Sources & Missing Requirements */}
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                    <div className="p-3 rounded-md bg-slate-50 dark:bg-slate-950 border border-slate-200/80 dark:border-slate-800 space-y-1.5">
                      <div className="font-mono text-[10px] uppercase text-slate-500 font-semibold">
                        Verified / Available Artifacts
                      </div>
                      <ul className="space-y-1 text-[11px] text-slate-700 dark:text-slate-300">
                        {activeRecord.evidenceSource.map((src, i) => (
                          <li key={i} className="flex items-start gap-1.5">
                            <CheckCircle2 className="w-3.5 h-3.5 text-teal-600 dark:text-cyan-400 shrink-0 mt-0.5" />
                            <span>{src}</span>
                          </li>
                        ))}
                      </ul>
                      {activeRecord.sourceVersionSummary && (
                        <div className="pt-1.5 border-t border-slate-200/70 dark:border-slate-800 text-[10px] font-mono text-slate-500">
                          {activeRecord.sourceVersionSummary.meshVersion
                            ? `Mesh v${activeRecord.sourceVersionSummary.meshVersion} (${activeRecord.sourceVersionSummary.meshStructure || 'mesh'})`
                            : 'No mesh version bound'}
                          {activeRecord.sourceVersionSummary.segmentationVersion
                            ? ` · Mask v${activeRecord.sourceVersionSummary.segmentationVersion}`
                            : ''}
                        </div>
                      )}
                    </div>

                    <div className="p-3 rounded-md bg-slate-50 dark:bg-slate-950 border border-slate-200/80 dark:border-slate-800 space-y-1.5">
                      <div className="font-mono text-[10px] uppercase text-slate-500 font-semibold">
                        Missing Requirements &amp; Next Step
                      </div>
                      {activeRecord.missingRequirements.length === 0 ? (
                        <p className="text-[11px] text-emerald-700 dark:text-emerald-300">
                          No missing imaging, segmentation, or landmark prerequisites detected.
                        </p>
                      ) : (
                        <ul className="space-y-1 text-[11px] text-amber-800 dark:text-amber-300">
                          {activeRecord.missingRequirements.map((req, i) => (
                            <li key={i} className="flex items-start gap-1.5">
                              <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
                              <span>{req}</span>
                            </li>
                          ))}
                        </ul>
                      )}
                      {activeRecord.recommendedNextAction && (
                        <div className="pt-1 border-t border-slate-200 dark:border-slate-800 text-[11px] font-medium text-teal-700 dark:text-cyan-300">
                          Next: {activeRecord.recommendedNextAction}
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Verification Workflow */}
                  <div className="p-3.5 rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/60 dark:bg-slate-950/60 space-y-3">
                    <div className="flex items-center justify-between text-xs">
                      <div className="flex items-center gap-1.5 font-semibold text-slate-800 dark:text-slate-200">
                        <ClipboardCheck className="w-4 h-4 text-teal-600 dark:text-cyan-400" />
                        <span>Clinician / Researcher Evidence Sign-Off</span>
                      </div>
                      <span className="text-[11px] font-mono text-slate-500">
                        State: {formatHumanSlug(activeRecord.verificationStatus)}
                        {activeRecord.verifiedBy ? ` · by ${activeRecord.verifiedBy}` : ''}
                      </span>
                    </div>

                    <input
                      type="text"
                      value={reviewNotes}
                      onChange={(e) => setReviewNotes(e.target.value)}
                      placeholder="Optional reviewer note (e.g., 'Confirmed glenoid inferior pole on axial slice 88')"
                      className="w-full px-3 py-1.5 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-xs text-slate-800 dark:text-slate-100"
                    />

                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={Boolean(verifyBlockReason) || submittingAction !== null}
                        title={verifyBlockReason || 'Mark anatomical evidence as clinician verified'}
                        onClick={() => handleStructureAction('verify')}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-semibold bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer"
                      >
                        {submittingAction === 'verify' ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <ShieldCheck className="w-3.5 h-3.5" />
                        )}
                        <span>Verify Structure</span>
                      </button>

                      <button
                        type="button"
                        disabled={activeCase.isDemo || isOfflinePreview || submittingAction !== null}
                        onClick={() => handleStructureAction('flag_manual_review')}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded text-xs font-medium border border-orange-300 dark:border-orange-700 text-orange-800 dark:text-orange-300 hover:bg-orange-50 dark:hover:bg-orange-950/30 disabled:opacity-45 cursor-pointer"
                      >
                        <AlertTriangle className="w-3.5 h-3.5" />
                        <span>Flag Review</span>
                      </button>

                      <button
                        type="button"
                        disabled={activeCase.isDemo || isOfflinePreview || submittingAction !== null}
                        onClick={() => handleStructureAction('mark_not_captured')}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded text-xs font-medium border border-purple-300 dark:border-purple-700 text-purple-800 dark:text-purple-300 hover:bg-purple-50 dark:hover:bg-purple-950/30 disabled:opacity-45 cursor-pointer"
                      >
                        <EyeOff className="w-3.5 h-3.5" />
                        <span>Mark Outside FOV</span>
                      </button>

                      <button
                        type="button"
                        disabled={activeCase.isDemo || isOfflinePreview || submittingAction !== null}
                        onClick={() => handleStructureAction('reject')}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded text-xs font-medium border border-rose-300 dark:border-rose-700 text-rose-700 dark:text-rose-300 hover:bg-rose-50 dark:hover:bg-rose-950/30 disabled:opacity-45 cursor-pointer"
                      >
                        <XCircle className="w-3.5 h-3.5" />
                        <span>Reject</span>
                      </button>

                      {activeRecord.isManuallyOverridden && (
                        <button
                          type="button"
                          disabled={activeCase.isDemo || isOfflinePreview || submittingAction !== null}
                          onClick={() => handleStructureAction('reset_auto')}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded text-xs font-medium border border-slate-300 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-45 cursor-pointer ml-auto"
                        >
                          <RefreshCw className="w-3 h-3" />
                          <span>Reset Auto</span>
                        </button>
                      )}
                    </div>

                    {verifyBlockReason && (
                      <div className="text-[11px] text-amber-700 dark:text-amber-300 flex items-center gap-1.5">
                        <Info className="w-3.5 h-3.5 shrink-0" />
                        <span>Verification fail-closed guard: {verifyBlockReason}</span>
                      </div>
                    )}
                  </div>
                </div>

                {/* Synchronized 3D Highlight Preview */}
                <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden shadow-xs">
                  <div className="px-4 py-2.5 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between text-xs">
                    <span className="font-mono font-semibold uppercase tracking-wider text-slate-600 dark:text-slate-300 flex items-center gap-1.5">
                      <Eye className="w-3.5 h-3.5 text-teal-600 dark:text-cyan-400" />
                      <span>Synchronized 3D Anatomy Highlight: {activeRecord.structureLabel}</span>
                    </span>
                    <button
                      type="button"
                      onClick={() =>
                        onNavigateToWorkspace('anatomy3d', { structure: activeRecord.structureKey })
                      }
                      className="text-[11px] font-mono text-teal-700 dark:text-cyan-400 hover:underline cursor-pointer"
                    >
                      Open Full 3D Workspace →
                    </button>
                  </div>
                  <div className="h-[380px] relative">
                    <ShoulderScene
                      landmarks={activeCase.landmarks || []}
                      scapulaBuffer={scapulaBuffer}
                      humerusBuffer={humerusBuffer}
                      glenoidBuffer={glenoidBuffer}
                      customStlBuffer={combinedBuffer}
                      highlightedStructure={activeRecord.structureKey}
                    />
                  </div>
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {/* Measurement Dependency Gate Matrix */}
      {report && (
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden shadow-xs">
          <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex flex-col sm:flex-row sm:items-center justify-between gap-2 bg-slate-50/70 dark:bg-slate-950/60">
            <div className="flex items-center gap-2">
              <Activity className="w-4 h-4 text-teal-600 dark:text-cyan-400" />
              <h2 className="text-xs font-mono uppercase tracking-wider font-semibold text-slate-700 dark:text-slate-200">
                Morphometric Measurement Dependency Matrix ({report.measurementDependencies.length} Metrics)
              </h2>
            </div>
            <span className="text-[11px] font-mono text-slate-500">
              Computability gated by structure status, required landmarks, FOV, and verified metric scale
            </span>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-[11px] font-mono uppercase text-slate-500 dark:text-slate-400">
                  <th className="px-4 py-2.5">Measurement</th>
                  <th className="px-4 py-2.5">Computability</th>
                  <th className="px-4 py-2.5">Value</th>
                  <th className="px-4 py-2.5">Required Structures &amp; Landmarks</th>
                  <th className="px-4 py-2.5">Dependency &amp; Missing Evidence Rationale</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-slate-800/70">
                {report.measurementDependencies.map((m) => (
                  <tr key={m.measurementKey} className="hover:bg-slate-50/60 dark:hover:bg-slate-800/30 align-top">
                    <td className="px-4 py-3">
                      <div className="font-semibold text-slate-900 dark:text-slate-100">
                        {m.measurementLabel}
                      </div>
                      <div className="text-[10px] font-mono text-slate-400 mt-0.5">
                        {m.requiredReferenceFrame}
                      </div>
                    </td>
                    <td className="px-4 py-3">
                      <span
                        className={`inline-block px-2 py-0.5 text-[10px] font-mono font-semibold rounded border whitespace-nowrap ${
                          COMPUTABILITY_STYLE[m.computability]
                        }`}
                      >
                        {COMPUTABILITY_LABEL[m.computability]}
                      </span>
                    </td>
                    <td className="px-4 py-3 font-mono font-semibold text-teal-700 dark:text-cyan-400 whitespace-nowrap">
                      {m.currentValue !== null && m.currentValue !== undefined
                        ? `${m.currentValue} ${m.unit || ''}`
                        : '—'}
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex flex-wrap gap-1 mb-1">
                        {m.requiredStructures.map((sk) => {
                          const rawSt = m.structureStatuses[sk] as EvidenceStatus | undefined;
                          const friendlySt = rawSt && STATUS_BADGE_MAP[rawSt] ? STATUS_BADGE_MAP[rawSt].label : '?';
                          return (
                            <button
                              key={sk}
                              type="button"
                              onClick={() => onSelectStructure(sk)}
                              className="px-1.5 py-0.5 text-[10px] font-mono rounded bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 hover:bg-teal-100 dark:hover:bg-cyan-900/40 cursor-pointer"
                            >
                              {formatHumanSlug(sk)} ({friendlySt})
                            </button>
                          );
                        })}
                      </div>
                      <div className="text-[10px] text-slate-500">
                        Landmarks: {m.requiredLandmarks.join(', ')}
                      </div>
                    </td>
                    <td className="px-4 py-3 text-[11px] text-slate-600 dark:text-slate-300 leading-relaxed max-w-md">
                      {m.explanation}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Evidence Audit Trail */}
      {!activeCase.isDemo && (
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden shadow-xs">
          <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between bg-slate-50/70 dark:bg-slate-950/60">
            <div className="flex items-center gap-2">
              <History className="w-4 h-4 text-teal-600 dark:text-cyan-400" />
              <h2 className="text-xs font-mono uppercase tracking-wider font-semibold text-slate-700 dark:text-slate-200">
                Verification &amp; Evidence Audit Log ({filteredAudit.length})
              </h2>
            </div>

            <div className="flex items-center gap-1 text-[11px]">
              <button
                type="button"
                onClick={() => setAuditScope('selected')}
                className={`px-2 py-1 rounded cursor-pointer ${
                  auditScope === 'selected'
                    ? 'bg-teal-600 text-white'
                    : 'text-slate-500 hover:bg-slate-200 dark:hover:bg-slate-800'
                }`}
              >
                Selected Structure
              </button>
              <button
                type="button"
                onClick={() => setAuditScope('all')}
                className={`px-2 py-1 rounded cursor-pointer ${
                  auditScope === 'all'
                    ? 'bg-teal-600 text-white'
                    : 'text-slate-500 hover:bg-slate-200 dark:hover:bg-slate-800'
                }`}
              >
                Full Case ({auditEntries.length})
              </button>
            </div>
          </div>

          {filteredAudit.length === 0 ? (
            <div className="p-5 text-center text-xs text-slate-500 dark:text-slate-400">
              No evidence audit events recorded yet for this scope.
            </div>
          ) : (
            <div className="divide-y divide-slate-100 dark:divide-slate-800/70 text-xs">
              {filteredAudit.map((entry) => (
                <div key={entry.id} className="px-4 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                  <div className="space-y-0.5">
                    <div className="flex items-center gap-2 font-mono text-[11px]">
                      <span className="font-semibold text-slate-800 dark:text-slate-100">
                        {entry.structureKey}
                      </span>
                      <span className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                        {entry.action}
                      </span>
                      <span className="text-slate-500">
                        {entry.previousStatus || '—'} → {entry.newStatus}
                      </span>
                    </div>
                    {entry.notes && (
                      <div className="text-[11px] text-slate-600 dark:text-slate-300">
                        {entry.notes}
                      </div>
                    )}
                  </div>
                  <div className="text-[10px] font-mono text-slate-400 flex items-center gap-1.5 shrink-0">
                    <Clock className="w-3 h-3" />
                    <span>{entry.reviewerEmail || 'system'}</span>
                    <span>·</span>
                    <span>{new Date(entry.createdAt).toLocaleString()}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
