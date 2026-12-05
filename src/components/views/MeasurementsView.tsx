/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState } from 'react';
import { ResearchCase, SavedMeasurement } from '../../types/case';
import { AnatomicalStructureKey, EvidenceIntelligenceReport, MeasurementComputability } from '../../types/evidence';
import { MetricCard } from '../common/MetricCard';
import { apiClient } from '../../services/apiClient';
import { evaluateCaseEvidenceClient } from '../../services/evidenceEvaluator';
import {
  Ruler,
  Info,
  ShieldCheck,
  CheckCircle2,
  AlertTriangle,
  BookOpen,
  ChevronDown,
  ChevronUp,
  FileSearch,
} from 'lucide-react';

interface MeasurementsViewProps {
  activeCase: ResearchCase | null;
  onNavigateToEvidence?: () => void;
  onInspectStructure?: (key: AnatomicalStructureKey) => void;
}

const MEAS_STATUS_BADGE: Record<MeasurementComputability, string> = {
  COMPUTABLE:
    'bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800/60',
  NEEDS_REVIEW:
    'bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800/60',
  NOT_COMPUTABLE:
    'bg-rose-50 text-rose-800 border-rose-200 dark:bg-rose-950/40 dark:text-rose-300 dark:border-rose-800/60',
};

const MEAS_STATUS_LABEL: Record<MeasurementComputability, string> = {
  COMPUTABLE: 'Computable',
  NEEDS_REVIEW: 'Needs review',
  NOT_COMPUTABLE: 'Not computable',
};

export const MeasurementsView: React.FC<MeasurementsViewProps> = ({
  activeCase,
  onNavigateToEvidence,
  onInspectStructure,
}) => {
  const [methodologyOpen, setMethodologyOpen] = useState(false);
  const [savedMeasurements, setSavedMeasurements] = useState<SavedMeasurement[]>(
    activeCase?.measurements?.manualMeasurements || []
  );
  const [loadingMeasurements, setLoadingMeasurements] = useState(false);
  const [evidenceReport, setEvidenceReport] = useState<EvidenceIntelligenceReport | null>(null);

  useEffect(() => {
    let cancelled = false;
    if (!activeCase || activeCase.isDemo) {
      setSavedMeasurements(activeCase?.measurements?.manualMeasurements || []);
      return;
    }
    setLoadingMeasurements(true);
    apiClient.listMeasurements(activeCase.id).then((res) => {
      if (!cancelled) {
        if (res.data) {
          setSavedMeasurements(res.data);
        } else {
          setSavedMeasurements(activeCase.measurements?.manualMeasurements || []);
        }
        setLoadingMeasurements(false);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [activeCase?.id, activeCase?.isDemo, activeCase?.measurements?.manualMeasurements]);

  useEffect(() => {
    let cancelled = false;
    if (!activeCase) {
      setEvidenceReport(null);
      return;
    }
    if (activeCase.isDemo) {
      setEvidenceReport(evaluateCaseEvidenceClient(activeCase));
      return;
    }
    apiClient.getCaseEvidence(activeCase.id).then((res) => {
      if (cancelled) return;
      if (res.data) {
        setEvidenceReport(res.data);
      } else {
        setEvidenceReport(evaluateCaseEvidenceClient(activeCase));
      }
    });
    return () => {
      cancelled = true;
    };
  }, [activeCase]);

  const measurements = activeCase?.measurements;
  const isDemo = Boolean(activeCase?.isDemo);

  const depMap = new Map(
    (evidenceReport?.measurementDependencies || []).map((dep) => [dep.measurementKey, dep]),
  );

  const formatMetricValue = <T extends string | number>(
    measurementKey: string,
    rawVal: T | null | undefined,
    formatter: (v: T) => string,
  ): string => {
    const dep = depMap.get(measurementKey);
    if (!isDemo && dep?.computability === 'NOT_COMPUTABLE') {
      return '—';
    }
    if (rawVal === null || rawVal === undefined || rawVal === '') {
      return '—';
    }
    return formatter(rawVal);
  };

  const getComputabilityInfo = (measurementKey: string, hasRawValue: boolean): {
    label: string;
    textClass: string;
  } => {
    const dep = depMap.get(measurementKey);
    if (dep) {
      if (dep.computability === 'COMPUTABLE') {
        return { label: 'Computable', textClass: 'text-emerald-600 dark:text-emerald-400' };
      }
      if (dep.computability === 'NEEDS_REVIEW') {
        return { label: 'Needs review', textClass: 'text-amber-600 dark:text-amber-400' };
      }
      return { label: 'Not computable', textClass: 'text-rose-600 dark:text-rose-400' };
    }
    return hasRawValue
      ? { label: 'Pending evidence check', textClass: 'text-slate-500 dark:text-slate-400' }
      : { label: 'Not computed', textClass: 'text-slate-500 dark:text-slate-400' };
  };

  const resolveLandmarkNames = (m: SavedMeasurement): string => {
    if (!m.pointRefs || m.pointRefs.length === 0) {
      return 'Direct 3D Coordinates';
    }
    const landmarks = activeCase?.landmarks || [];
    const names = m.pointRefs.map((ref) => {
      if (ref.kind === 'landmark') {
        const found = landmarks.find((l) => l.id === ref.id);
        return found ? found.name : ref.id;
      }
      return `Implant Ref (${ref.id})`;
    });
    return names.join(' → ');
  };

  return (
    <div className="space-y-6 pb-12 max-w-7xl mx-auto">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-slate-200 dark:border-slate-800/80 pb-5">
        <div>
          <div className="flex items-center gap-2 mb-1">
            <span className="text-[11px] font-mono uppercase tracking-wider text-teal-700 dark:text-cyan-400 font-semibold">
              Morphometric Biomechanics Suite
            </span>
            <span className="text-slate-300 dark:text-slate-700">·</span>
            <span className="text-xs font-mono text-slate-500 dark:text-slate-400">
              {activeCase ? activeCase.id : 'No Case Selected'}
            </span>
          </div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-slate-100">
            Morphometric Measurements
          </h1>
          <p className="text-xs text-slate-500 dark:text-slate-400 mt-1 max-w-2xl leading-relaxed">
            Standardized anatomical measurements computed from 3D surface landmarks and multi-planar CT reconstructions according to ISB recommendations.
          </p>
        </div>

        {/* Data Provenance Badge */}
        <div className="flex items-center gap-2 text-xs font-mono bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 px-3 py-1.5 rounded-md shadow-xs">
          {isDemo ? (
            <span className="text-amber-700 dark:text-amber-400">DEMO DATA · Computed from Reference Template</span>
          ) : !measurements ? (
            <span className="text-slate-500 dark:text-slate-400">NO MEASUREMENTS SAVED · Awaiting patient landmarks</span>
          ) : (
            <span className="text-emerald-700 dark:text-emerald-400 flex items-center gap-1.5 font-medium">
              <ShieldCheck className="w-4 h-4 text-emerald-600 dark:text-emerald-400" />
              <span>Patient-Specific Geometric Analysis</span>
            </span>
          )}
        </div>
      </div>

      {/* Evidence Dependency Summary Gate */}
      {evidenceReport && (
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg p-4 shadow-xs space-y-3">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <FileSearch className="w-4 h-4 text-teal-600 dark:text-cyan-400" />
              <span className="text-xs font-mono uppercase tracking-wider font-semibold text-slate-700 dark:text-slate-200">
                Anatomy-Aware Evidence Gate
              </span>
              <span className="text-[11px] font-mono text-slate-500">
                · {evidenceReport.summary.computableMeasurementsCount} Computable ·{' '}
                {evidenceReport.summary.reviewMeasurementsCount} Needs Review ·{' '}
                {evidenceReport.summary.notComputableMeasurementsCount} Not Computable
              </span>
            </div>
            {onNavigateToEvidence && (
              <button
                type="button"
                onClick={onNavigateToEvidence}
                className="text-xs font-medium text-teal-700 dark:text-cyan-400 hover:underline cursor-pointer text-left"
              >
                Inspect Structure Evidence &amp; Verify →
              </button>
            )}
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-5 gap-2">
            {evidenceReport.measurementDependencies.map((dep) => (
              <button
                key={dep.measurementKey}
                type="button"
                onClick={() => {
                  const firstMissingStruct = dep.requiredStructures.find(
                    (sk) => dep.structureStatuses[sk] !== 'VERIFIED' && dep.structureStatuses[sk] !== 'ASSESSABLE',
                  );
                  onInspectStructure?.(firstMissingStruct || dep.requiredStructures[0]);
                }}
                title={dep.explanation}
                className="p-2 rounded border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/60 hover:border-teal-400 dark:hover:border-cyan-500/50 text-left transition-colors cursor-pointer"
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="text-[11px] font-semibold text-slate-800 dark:text-slate-100 truncate">
                    {dep.measurementLabel}
                  </span>
                </div>
                <div className="mt-1 flex items-center justify-between gap-1">
                  <span
                    className={`px-1.5 py-0.5 text-[9px] font-mono font-semibold rounded border ${
                      MEAS_STATUS_BADGE[dep.computability]
                    }`}
                  >
                    {MEAS_STATUS_LABEL[dep.computability]}
                  </span>
                  <span className="text-[10px] font-mono text-slate-500">
                    {dep.currentValue !== null && dep.currentValue !== undefined
                      ? `${dep.currentValue} ${dep.unit || ''}`
                      : '—'}
                  </span>
                </div>
                {(dep.missingRequirements.length > 0 || dep.reviewWarnings.length > 0) && (
                  <div
                    className={`mt-1 text-[10px] line-clamp-2 ${
                      dep.missingRequirements.length > 0
                        ? 'text-rose-700 dark:text-rose-300'
                        : 'text-amber-700 dark:text-amber-300'
                    }`}
                  >
                    {dep.missingRequirements[0] || dep.reviewWarnings[0]}
                  </div>
                )}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Patient-Specific Landmark & Spatial Measurements */}
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden shadow-xs">
        <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Ruler className="w-4 h-4 text-teal-600 dark:text-cyan-400" />
            <h2 className="text-xs font-mono uppercase tracking-wider text-slate-700 dark:text-slate-200 font-semibold">
              Patient-Specific Spatial Measurements
            </h2>
          </div>
          <span className="text-[11px] font-mono text-slate-400">
            {loadingMeasurements ? 'Syncing...' : `${savedMeasurements.length} recorded`}
          </span>
        </div>

        {savedMeasurements.length === 0 ? (
          <div className="p-6 text-center text-xs text-slate-500 dark:text-slate-400">
            No patient-specific landmark measurements recorded for this case yet. Place anatomical landmarks on the reconstructed 3D bone surface in <span className="font-semibold text-slate-700 dark:text-slate-200">3D Reconstruction</span> to compute point-to-point distances and 3-point angles.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 text-[11px] font-mono uppercase text-slate-500 dark:text-slate-400">
                  <th className="px-4 py-2.5">Measurement Name</th>
                  <th className="px-4 py-2.5">Value</th>
                  <th className="px-4 py-2.5">Unit</th>
                  <th className="px-4 py-2.5">Referenced Landmarks</th>
                  <th className="px-4 py-2.5">Model Version</th>
                  <th className="px-4 py-2.5">Validity Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-slate-800/60 font-mono">
                {savedMeasurements.map((m) => {
                  const isAngle = m.type === 'angle';
                  const valStr = isAngle
                    ? (m.angleDegrees ?? 0).toFixed(2)
                    : (m.displayDistance ?? m.rawDistance).toFixed(2);
                  const unitStr = isAngle ? 'deg' : m.displayUnit;
                  return (
                    <tr key={m.id} className="hover:bg-slate-50/70 dark:hover:bg-slate-800/30">
                      <td className="px-4 py-3 font-sans font-medium text-slate-900 dark:text-slate-100">
                        {m.label || (isAngle ? '3-Point Angle' : 'Point-to-Point Distance')}
                      </td>
                      <td className="px-4 py-3 text-teal-700 dark:text-cyan-400 font-bold">
                        {valStr}
                      </td>
                      <td className="px-4 py-3 text-slate-500">{unitStr}</td>
                      <td className="px-4 py-3 font-sans text-slate-600 dark:text-slate-300">
                        {resolveLandmarkNames(m)}
                      </td>
                      <td className="px-4 py-3 text-slate-500">v{m.modelVersion}</td>
                      <td className="px-4 py-3">
                        {m.stale ? (
                          <span className="inline-flex items-center gap-1 text-amber-600 dark:text-amber-400">
                            <AlertTriangle className="w-3.5 h-3.5" />
                            Stale (Model Updated)
                          </span>
                        ) : m.scaleVerified ? (
                          <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400">
                            <CheckCircle2 className="w-3.5 h-3.5" />
                            Geometric (Scale Verified)
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1 text-slate-500">
                            <Info className="w-3.5 h-3.5" />
                            Geometric (Unverified Scale)
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>


      {/* Glenoid Vault & Morphology Grid */}
      <div>
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-xs font-mono uppercase tracking-wider text-slate-500 dark:text-slate-400 font-semibold">
            Glenoid Morphology & Orientation
          </h2>
          <span className="text-[11px] text-slate-400 dark:text-slate-500 font-mono">
            Friedman Axial Axis & Maurer Beta Vector
          </span>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <MetricCard
            label="Glenoid Version"
            value={formatMetricValue('glenoid_version', measurements?.glenoidVersionDeg, (v) => `${v > 0 ? '+' : ''}${v}`)}
            unit="deg"
            referenceNormal="-2° to +4°"
            delta={getComputabilityInfo('glenoid_version', measurements?.glenoidVersionDeg !== undefined).label}
            subtext="Friedman line reference"
          />

          <MetricCard
            label="Glenoid Inclination (Beta)"
            value={formatMetricValue('glenoid_inclination', measurements?.glenoidInclinationDeg, (v) => `${v > 0 ? '+' : ''}${v}`)}
            unit="deg"
            referenceNormal="0° to +5°"
            delta={getComputabilityInfo('glenoid_inclination', measurements?.glenoidInclinationDeg !== undefined).label}
            subtext="Supraspinatus fossa line"
          />

          <MetricCard
            label="Glenoid Height (S-I)"
            value={formatMetricValue('glenoid_height', measurements?.glenoidHeightMm, (v) => `${v}`)}
            unit="mm"
            referenceNormal="35 - 39 mm"
            delta={getComputabilityInfo('glenoid_height', measurements?.glenoidHeightMm !== undefined).label}
            subtext="Superior-inferior pole diameter"
          />

          <MetricCard
            label="Glenoid Width (A-P)"
            value={formatMetricValue('glenoid_width', measurements?.glenoidWidthMm, (v) => `${v}`)}
            unit="mm"
            referenceNormal="25 - 29 mm"
            delta={getComputabilityInfo('glenoid_width', measurements?.glenoidWidthMm !== undefined).label}
            subtext="Anterior-posterior diameter"
          />
        </div>
      </div>

      {/* Proximal Humerus Geometry */}
      <div>
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-xs font-mono uppercase tracking-wider text-slate-500 dark:text-slate-400 font-semibold">
            Proximal Humerus Articular Geometry
          </h2>
          <span className="text-[11px] text-slate-400 dark:text-slate-500 font-mono">
            Sphere Fitting Algorithm
          </span>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <MetricCard
            label="Humeral Head Diameter"
            value={formatMetricValue('humeral_head_diameter', measurements?.humeralHeadDiameterMm, (v) => `${v}`)}
            unit="mm"
            referenceNormal="42 - 50 mm"
            delta={getComputabilityInfo('humeral_head_diameter', measurements?.humeralHeadDiameterMm !== undefined).label}
            subtext="Fitted sphere diameter"
          />

          <MetricCard
            label="Neck-Shaft Angle"
            value={formatMetricValue('humeral_neck_shaft_angle', measurements?.humeralNeckShaftAngleDeg, (v) => `${v}`)}
            unit="deg"
            referenceNormal="130° - 140°"
            delta={getComputabilityInfo('humeral_neck_shaft_angle', measurements?.humeralNeckShaftAngleDeg !== undefined).label}
            subtext="Diaphyseal-head center axis"
          />

          <MetricCard
            label="Humeral Retroversion"
            value={formatMetricValue('humeral_retroversion', measurements?.humeralRetroversionDeg, (v) => `${v}`)}
            unit="deg"
            referenceNormal="-20° to -35°"
            delta={getComputabilityInfo('humeral_retroversion', measurements?.humeralRetroversionDeg !== undefined).label}
            subtext="Relative to transepicondylar axis"
          />

          <MetricCard
            label="Walch Classification"
            value={formatMetricValue('walch_classification', measurements?.walchClassification, (v) => String(v))}
            delta={getComputabilityInfo('walch_classification', Boolean(measurements?.walchClassification)).label}
            subtext="Clinician-gated glenoid wear morphology"
          />
        </div>
      </div>

      {/* Structured Measurement Summary Table */}
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden shadow-xs transition-colors">
        <div className="px-5 py-3 border-b border-slate-100 dark:border-slate-800 flex items-center justify-between">
          <h3 className="text-xs font-mono uppercase tracking-wider text-slate-700 dark:text-slate-300 font-semibold">
            Comprehensive Morphometric Registry
          </h3>
          <span className="text-[11px] font-mono text-slate-400 dark:text-slate-500">
            {isDemo ? 'Baseline Reference Template Values' : 'Evidence-Gated Patient Registry'}
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50 dark:bg-slate-950 text-slate-500 dark:text-slate-400 font-mono text-[11px] border-b border-slate-200 dark:border-slate-800">
              <tr>
                <th className="px-4 py-2.5">Parameter</th>
                <th className="px-4 py-2.5">Measured Value</th>
                <th className="px-4 py-2.5">Reference Range</th>
                <th className="px-4 py-2.5">Anatomical Landmark Baseline</th>
                <th className="px-4 py-2.5">Evidence Gate Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-800/80 text-slate-700 dark:text-slate-300 font-mono">
              {[
                {
                  key: 'glenoid_version',
                  name: 'Glenoid Version',
                  val: formatMetricValue('glenoid_version', measurements?.glenoidVersionDeg, (v) => `${v > 0 ? '+' : ''}${v}°`),
                  hasRaw: measurements?.glenoidVersionDeg !== undefined,
                  ref: '-2° to +4°',
                  baseline: 'Friedman scapular body axis (Trigonum Scapulae -> Glenoid Center + A/P rim)',
                },
                {
                  key: 'glenoid_inclination',
                  name: 'Glenoid Inclination (Beta)',
                  val: formatMetricValue('glenoid_inclination', measurements?.glenoidInclinationDeg, (v) => `${v > 0 ? '+' : ''}${v}°`),
                  hasRaw: measurements?.glenoidInclinationDeg !== undefined,
                  ref: '0° to +5°',
                  baseline: 'Supraspinatus fossa floor line to glenoid S-I vector',
                },
                {
                  key: 'glenoid_height',
                  name: 'Glenoid Height',
                  val: formatMetricValue('glenoid_height', measurements?.glenoidHeightMm, (v) => `${v} mm`),
                  hasRaw: measurements?.glenoidHeightMm !== undefined,
                  ref: '35 – 39 mm',
                  baseline: 'Superior to inferior glenoid rim poles',
                },
                {
                  key: 'glenoid_width',
                  name: 'Glenoid Width',
                  val: formatMetricValue('glenoid_width', measurements?.glenoidWidthMm, (v) => `${v} mm`),
                  hasRaw: measurements?.glenoidWidthMm !== undefined,
                  ref: '25 – 29 mm',
                  baseline: 'Anterior to posterior mid-glenoid rim',
                },
                {
                  key: 'humeral_head_diameter',
                  name: 'Humeral Head Sphere',
                  val: formatMetricValue('humeral_head_diameter', measurements?.humeralHeadDiameterMm, (v) => `${v} mm`),
                  hasRaw: measurements?.humeralHeadDiameterMm !== undefined,
                  ref: '42 – 50 mm',
                  baseline: 'Articular surface least-squares sphere fit',
                },
                {
                  key: 'humeral_neck_shaft_angle',
                  name: 'Neck-Shaft Angle',
                  val: formatMetricValue('humeral_neck_shaft_angle', measurements?.humeralNeckShaftAngleDeg, (v) => `${v}°`),
                  hasRaw: measurements?.humeralNeckShaftAngleDeg !== undefined,
                  ref: '130° – 140°',
                  baseline: 'Humeral neck axis vs proximal diaphyseal shaft',
                },
              ].map((row) => {
                const statusInfo = getComputabilityInfo(row.key, row.hasRaw);
                const dep = depMap.get(row.key);
                const detailReason = dep?.missingRequirements[0] || dep?.reviewWarnings[0];
                return (
                  <tr key={row.key}>
                    <td className="px-4 py-3 font-sans font-medium text-slate-900 dark:text-slate-200">
                      {row.name}
                    </td>
                    <td className="px-4 py-3 text-teal-700 dark:text-cyan-400 font-bold">
                      {row.val}
                    </td>
                    <td className="px-4 py-3 text-slate-500">{row.ref}</td>
                    <td className="px-4 py-3 font-sans text-slate-500">{row.baseline}</td>
                    <td className="px-4 py-3">
                      <span className={statusInfo.textClass}>{statusInfo.label}</span>
                      {detailReason && (
                        <div className="text-[10px] font-sans text-slate-500 dark:text-slate-400 mt-0.5 max-w-xs">
                          {detailReason}
                        </div>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Collapsible Measurement Methodology & Scientific Citations */}
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg overflow-hidden shadow-xs transition-colors">
        <button
          onClick={() => setMethodologyOpen(!methodologyOpen)}
          className="w-full p-4 flex items-center justify-between text-left hover:bg-slate-50 dark:hover:bg-slate-800/40 transition-colors"
        >
          <div className="flex items-center gap-2 text-xs font-semibold text-slate-800 dark:text-slate-200">
            <BookOpen className="w-4 h-4 text-teal-600 dark:text-cyan-400" />
            <span>Methodology & Anatomical Landmark Definitions</span>
          </div>
          {methodologyOpen ? <ChevronUp className="w-4 h-4 text-slate-400" /> : <ChevronDown className="w-4 h-4 text-slate-400" />}
        </button>

        {methodologyOpen && (
          <div className="p-5 pt-0 border-t border-slate-100 dark:border-slate-800/80 space-y-4 text-xs text-slate-600 dark:text-slate-300">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-4">
              <div className="p-3 bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-md space-y-1.5">
                <div className="font-semibold text-slate-900 dark:text-slate-100">1. Glenoid Version (Friedman Axis)</div>
                <p className="text-[11px] text-slate-500 dark:text-slate-400 leading-relaxed">
                  Evaluated on the axial plane passing through the mid-glenoid level. The scapular body axis connects the medial border of the scapula to the center of the glenoid vault. A perpendicular line represents neutral version (0°).
                </p>
                <div className="text-[10px] font-mono text-slate-400 dark:text-slate-500">
                  Ref: Friedman RJ et al. Clin Orthop Relat Res. 1992.
                </div>
              </div>

              <div className="p-3 bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-md space-y-1.5">
                <div className="font-semibold text-slate-900 dark:text-slate-100">2. Glenoid Inclination (Beta Angle)</div>
                <p className="text-[11px] text-slate-500 dark:text-slate-400 leading-relaxed">
                  Calculated on the reformatted coronal plane along the scapular spine. The beta angle is formed between the floor of the supraspinatus fossa and the line connecting superior and inferior glenoid margins.
                </p>
                <div className="text-[10px] font-mono text-slate-400 dark:text-slate-500">
                  Ref: Maurer A et al. J Shoulder Elbow Surg. 2012.
                </div>
              </div>
            </div>

            <div className="flex items-start gap-2.5 p-3.5 bg-amber-50 dark:bg-amber-950/20 border border-amber-200 dark:border-amber-900/50 rounded-md text-xs text-amber-800 dark:text-amber-200/90">
              <AlertTriangle className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0 mt-0.5" />
              <div className="space-y-0.5">
                <div className="font-semibold text-amber-900 dark:text-amber-300">Research & Validation Notice</div>
                <p className="text-[11px] text-amber-800/80 dark:text-amber-200/80 leading-relaxed">
                  All morphometric values shown are computed for research, statistical shape modeling, and educational demonstration. Clinical decision-making requires certified diagnostic review.
                </p>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
