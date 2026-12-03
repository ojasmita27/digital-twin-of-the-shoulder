"""
Research-only downstream A/T/E impact analysis adapter.

Quantifies how anatomical segmentation perturbations propagate into:
1. Anatomical input shifts (glenoid center, scapular origin, orientation angles).
2. Candidate implant frame pose deltas (`t_scap_from_implant`) where candidate transforms exist.
3. Optional synthetic A/T/E factorial planning outcomes (`research.round9_ate_ablation.factorial`)
   ONLY when caller explicitly provides valid implant hardware, glenoid vault, candidate grid,
   uncertainty specs, and planner constraints.

Never invents implant geometry, safety thresholds, or surgical claims; reports NOT_COMPUTABLE
whenever required planning inputs or physical constraints are unavailable.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, List, Optional, Tuple

from research.clinical_morphometry import AnatomicalLandmarkSet
from research.round9_ate_ablation import (
    AnatomyUncertaintySpec,
    ATESamplePool,
    CandidatePoseGrid,
    ExecutionUncertaintySpec,
    FactorialModelSpec,
    ImplantHardwareAssembly,
    IndependentSyntheticEvaluator,
    IndependentVaultModelSpec,
    PlannerRuleConfig,
    ScapularFrame,
    ScapularLandmarks,
    SE3Transform,
    SyntheticGlenoidVault,
    TargetPreferenceUncertaintySpec,
    optimize_factorial_model,
)
from research.round9_ate_ablation.se3 import (
    geodesic_distance_so3,
    vec_add,
    vec_norm,
    vec_sub,
)

from .benchmark_schema import BenchmarkCohortType, serialize_benchmark_obj
from .morphometry_propagation import MorphometryPropagationCaseResult

Vec3 = Tuple[float, float, float]


@dataclass(frozen=True)
class ATEReferencePlanningSpec:
    """
    Explicit caller-supplied A/T/E planning configuration (never fabricated by the benchmark).
    """

    nominal_vault: SyntheticGlenoidVault
    assembly: ImplantHardwareAssembly
    candidate_grid: CandidatePoseGrid
    anatomy_spec: AnatomyUncertaintySpec
    target_spec: TargetPreferenceUncertaintySpec
    execution_spec: ExecutionUncertaintySpec
    rules: PlannerRuleConfig = PlannerRuleConfig()
    reference_vault_spec: IndependentVaultModelSpec = IndependentVaultModelSpec()
    model_id: str = "M111"
    n_opt_samples: int = 16
    n_eval_samples: int = 24
    base_seed: int = 20261202


@dataclass(frozen=True)
class ATEImpactCaseResult:
    """Downstream A/T/E impact assessment comparing reference vs segmented anatomical inputs."""

    research_case_id: str
    cohort_type: BenchmarkCohortType
    method_key: str
    input_perturbation_status: str  # COMPUTED | NOT_COMPUTABLE
    planning_impact_status: str  # COMPUTED_SYNTHETIC_EXPERIMENT | NOT_COMPUTABLE
    glenoid_center_shift_mm: Optional[float]
    glenoid_plane_normal_delta_deg: Optional[float]
    plane_version_delta_deg: Optional[float]
    plane_inclination_delta_deg: Optional[float]
    humeral_center_shift_mm: Optional[float]
    pose_shift_translation_mm: Optional[float]
    pose_shift_rotation_deg: Optional[float]
    candidate_changed: Optional[bool]
    ref_selected_candidate_idx: Optional[int]
    pred_selected_candidate_idx: Optional[int]
    selected_pose_translation_delta_mm: Optional[float]
    selected_pose_rotation_delta_deg: Optional[float]
    ref_plan_true_feasibility_on_ref_eval: Optional[float]
    pred_plan_true_feasibility_on_ref_eval: Optional[float]
    feasibility_delta_under_ref_eval: Optional[float]
    robust_feasible_count_ref: Optional[int]
    robust_feasible_count_pred: Optional[int]
    robust_feasible_count_delta: Optional[int]
    robust_region_jaccard_ref_vs_pred: Optional[float]
    missing_inputs: Tuple[str, ...] = ()
    not_computable_reason: Optional[str] = None
    clinically_validated: bool = False
    synthetic_ate_experiment_only: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return serialize_benchmark_obj(self)


def _landmark_set_to_round9_landmarks(lm: AnatomicalLandmarkSet) -> Optional[ScapularLandmarks]:
    if not all(
        x is not None
        for x in (
            lm.side,
            lm.glenoid_center_mm,
            lm.glenoid_superior_mm,
            lm.glenoid_inferior_mm,
            lm.trigonum_scapulae_mm,
        )
    ):
        return None
    return ScapularLandmarks(
        side=lm.side,  # type: ignore[arg-type]
        glenoid_center_mm=lm.glenoid_center_mm,  # type: ignore[arg-type]
        glenoid_superior_mm=lm.glenoid_superior_mm,  # type: ignore[arg-type]
        glenoid_inferior_mm=lm.glenoid_inferior_mm,  # type: ignore[arg-type]
        trigonum_scapulae_mm=lm.trigonum_scapulae_mm,  # type: ignore[arg-type]
        inferior_angle_mm=lm.inferior_angle_mm,
    )


def analyze_ate_downstream_impact(
    *,
    research_case_id: str,
    cohort_type: BenchmarkCohortType,
    method_key: str,
    morph_result: MorphometryPropagationCaseResult,
    planning_spec: Optional[ATEReferencePlanningSpec] = None,
    candidate_pose_ref_lps: Optional[SE3Transform] = None,
    candidate_pose_pred_lps: Optional[SE3Transform] = None,
) -> ATEImpactCaseResult:
    """
    Evaluate anatomical perturbation and optional Round 9/10 A/T/E robust-feasibility impact
    resulting from segmentation-derived anatomical shifts vs reference anatomy.
    """
    gc_shift = morph_result.glenoid_center_error_mm
    gn_delta = morph_result.glenoid_plane_normal_error_deg
    pv_delta = morph_result.plane_version_diff_deg
    pi_delta = morph_result.plane_inclination_diff_deg
    hh_shift = morph_result.humeral_center_error_mm

    has_input_pert = (
        morph_result.status == "EVALUATED"
        and gc_shift is not None
    )
    input_status = "COMPUTED" if has_input_pert else "NOT_COMPUTABLE"

    pose_trans_mm: Optional[float] = None
    pose_rot_deg: Optional[float] = None
    if candidate_pose_ref_lps is not None and candidate_pose_pred_lps is not None:
        pose_trans_mm = vec_norm(
            vec_sub(candidate_pose_pred_lps.translation, candidate_pose_ref_lps.translation)
        )
        pose_rot_deg = math.degrees(
            geodesic_distance_so3(candidate_pose_pred_lps.rotation, candidate_pose_ref_lps.rotation)
        )

    if planning_spec is None:
        return ATEImpactCaseResult(
            research_case_id=research_case_id,
            cohort_type=cohort_type,
            method_key=method_key,
            input_perturbation_status=input_status,
            planning_impact_status="NOT_COMPUTABLE",
            glenoid_center_shift_mm=gc_shift,
            glenoid_plane_normal_delta_deg=gn_delta,
            plane_version_delta_deg=pv_delta,
            plane_inclination_delta_deg=pi_delta,
            humeral_center_shift_mm=hh_shift,
            pose_shift_translation_mm=pose_trans_mm,
            pose_shift_rotation_deg=pose_rot_deg,
            candidate_changed=None,
            ref_selected_candidate_idx=None,
            pred_selected_candidate_idx=None,
            selected_pose_translation_delta_mm=None,
            selected_pose_rotation_delta_deg=None,
            ref_plan_true_feasibility_on_ref_eval=None,
            pred_plan_true_feasibility_on_ref_eval=None,
            feasibility_delta_under_ref_eval=None,
            robust_feasible_count_ref=None,
            robust_feasible_count_pred=None,
            robust_feasible_count_delta=None,
            robust_region_jaccard_ref_vs_pred=None,
            missing_inputs=("planning_spec (nominal_vault, implant_assembly, candidate_grid)",),
            not_computable_reason=(
                "No explicit A/T/E planning hardware, vault, and constraint configuration provided; "
                "implant geometry and safety thresholds are never invented."
            ),
        )

    ref_geom = morph_result.reference_geometry
    pred_report = morph_result.predicted_report
    if (
        not has_input_pert
        or ref_geom is None
        or pred_report is None
        or pred_report.glenoid.plane.centroid_lps_mm is None
    ):
        return ATEImpactCaseResult(
            research_case_id=research_case_id,
            cohort_type=cohort_type,
            method_key=method_key,
            input_perturbation_status=input_status,
            planning_impact_status="NOT_COMPUTABLE",
            glenoid_center_shift_mm=gc_shift,
            glenoid_plane_normal_delta_deg=gn_delta,
            plane_version_delta_deg=pv_delta,
            plane_inclination_delta_deg=pi_delta,
            humeral_center_shift_mm=hh_shift,
            pose_shift_translation_mm=pose_trans_mm,
            pose_shift_rotation_deg=pose_rot_deg,
            candidate_changed=None,
            ref_selected_candidate_idx=None,
            pred_selected_candidate_idx=None,
            selected_pose_translation_delta_mm=None,
            selected_pose_rotation_delta_deg=None,
            ref_plan_true_feasibility_on_ref_eval=None,
            pred_plan_true_feasibility_on_ref_eval=None,
            feasibility_delta_under_ref_eval=None,
            robust_feasible_count_ref=None,
            robust_feasible_count_pred=None,
            robust_feasible_count_delta=None,
            robust_region_jaccard_ref_vs_pred=None,
            missing_inputs=("verified_reference_geometry_or_predicted_glenoid_plane",),
            not_computable_reason="Reference geometry or predicted glenoid plane is unavailable for A/T/E perturbation.",
        )

    ref_landmarks = _landmark_set_to_round9_landmarks(ref_geom.landmark_set)
    if ref_landmarks is None:
        return ATEImpactCaseResult(
            research_case_id=research_case_id,
            cohort_type=cohort_type,
            method_key=method_key,
            input_perturbation_status=input_status,
            planning_impact_status="NOT_COMPUTABLE",
            glenoid_center_shift_mm=gc_shift,
            glenoid_plane_normal_delta_deg=gn_delta,
            plane_version_delta_deg=pv_delta,
            plane_inclination_delta_deg=pi_delta,
            humeral_center_shift_mm=hh_shift,
            pose_shift_translation_mm=pose_trans_mm,
            pose_shift_rotation_deg=pose_rot_deg,
            candidate_changed=None,
            ref_selected_candidate_idx=None,
            pred_selected_candidate_idx=None,
            selected_pose_translation_delta_mm=None,
            selected_pose_rotation_delta_deg=None,
            ref_plan_true_feasibility_on_ref_eval=None,
            pred_plan_true_feasibility_on_ref_eval=None,
            feasibility_delta_under_ref_eval=None,
            robust_feasible_count_ref=None,
            robust_feasible_count_pred=None,
            robust_feasible_count_delta=None,
            robust_region_jaccard_ref_vs_pred=None,
            missing_inputs=("round9_scapular_landmarks",),
            not_computable_reason="Incomplete ScapularLandmarks in expert reference for Round 9 A/T/E frame construction.",
        )

    # Construct segmentation-perturbed nominal scapular landmarks: shift glenoid center & poles
    ref_gc = ref_geom.glenoid_center_lps_mm or ref_landmarks.glenoid_center_mm
    pred_gc = pred_report.glenoid.plane.centroid_lps_mm
    gc_delta_vec = vec_sub(pred_gc, ref_gc)

    try:
        pred_landmarks = ScapularLandmarks(
            side=ref_landmarks.side,
            glenoid_center_mm=vec_add(ref_landmarks.glenoid_center_mm, gc_delta_vec),
            glenoid_superior_mm=vec_add(ref_landmarks.glenoid_superior_mm, gc_delta_vec),
            glenoid_inferior_mm=vec_add(ref_landmarks.glenoid_inferior_mm, gc_delta_vec),
            trigonum_scapulae_mm=ref_landmarks.trigonum_scapulae_mm,
            inferior_angle_mm=ref_landmarks.inferior_angle_mm,
        )
        ref_frame = ScapularFrame.from_landmarks(ref_landmarks)
        pred_frame = ScapularFrame.from_landmarks(pred_landmarks)
    except Exception as exc:
        return ATEImpactCaseResult(
            research_case_id=research_case_id,
            cohort_type=cohort_type,
            method_key=method_key,
            input_perturbation_status=input_status,
            planning_impact_status="NOT_COMPUTABLE",
            glenoid_center_shift_mm=gc_shift,
            glenoid_plane_normal_delta_deg=gn_delta,
            plane_version_delta_deg=pv_delta,
            plane_inclination_delta_deg=pi_delta,
            humeral_center_shift_mm=hh_shift,
            pose_shift_translation_mm=pose_trans_mm,
            pose_shift_rotation_deg=pose_rot_deg,
            candidate_changed=None,
            ref_selected_candidate_idx=None,
            pred_selected_candidate_idx=None,
            selected_pose_translation_delta_mm=None,
            selected_pose_rotation_delta_deg=None,
            ref_plan_true_feasibility_on_ref_eval=None,
            pred_plan_true_feasibility_on_ref_eval=None,
            feasibility_delta_under_ref_eval=None,
            robust_feasible_count_ref=None,
            robust_feasible_count_pred=None,
            robust_feasible_count_delta=None,
            robust_region_jaccard_ref_vs_pred=None,
            missing_inputs=("valid_perturbed_scapular_frame",),
            not_computable_reason=f"Perturbed ScapularFrame invalid: {exc}",
        )

    spec = FactorialModelSpec.from_id(planning_spec.model_id)
    opt_pool_ref = ATESamplePool(
        nominal_landmarks=ref_landmarks,
        nominal_vault=planning_spec.nominal_vault,
        anatomy_spec=planning_spec.anatomy_spec,
        target_spec=planning_spec.target_spec,
        execution_spec=planning_spec.execution_spec,
        n_samples=planning_spec.n_opt_samples,
        base_seed=planning_spec.base_seed,
        split="optimization",
    )
    opt_pool_pred = ATESamplePool(
        nominal_landmarks=pred_landmarks,
        nominal_vault=planning_spec.nominal_vault,
        anatomy_spec=planning_spec.anatomy_spec,
        target_spec=planning_spec.target_spec,
        execution_spec=planning_spec.execution_spec,
        n_samples=planning_spec.n_opt_samples,
        base_seed=planning_spec.base_seed,
        split="optimization",
    )
    eval_pool_ref = ATESamplePool(
        nominal_landmarks=ref_landmarks,
        nominal_vault=planning_spec.nominal_vault,
        anatomy_spec=planning_spec.anatomy_spec,
        target_spec=planning_spec.target_spec,
        execution_spec=planning_spec.execution_spec,
        n_samples=planning_spec.n_eval_samples,
        base_seed=planning_spec.base_seed,
        split="held_out_evaluation",
    )

    res_ref = optimize_factorial_model(
        spec, planning_spec.candidate_grid, planning_spec.assembly, opt_pool_ref, planning_spec.rules
    )
    res_pred = optimize_factorial_model(
        spec, planning_spec.candidate_grid, planning_spec.assembly, opt_pool_pred, planning_spec.rules
    )

    cand_ref = res_ref.selected_candidate
    cand_pred = res_pred.selected_candidate

    # Express both selected planned implant poses in canonical LPS frame for true physical delta
    t_ref_lps = ref_frame.t_lps_from_scap.compose(cand_ref.pose_nom_scap_from_implant)
    t_pred_lps = pred_frame.t_lps_from_scap.compose(cand_pred.pose_nom_scap_from_implant)
    sel_trans_delta = vec_norm(vec_sub(t_pred_lps.translation, t_ref_lps.translation))
    sel_rot_delta_deg = math.degrees(geodesic_distance_so3(t_pred_lps.rotation, t_ref_lps.rotation))

    # Evaluate both selected poses against the shared true reference held-out evaluation pool
    ref_eval = IndependentSyntheticEvaluator(planning_spec.reference_vault_spec)

    def _eval_plan_in_ref_truth(plan_frame: ScapularFrame, cand_pose: SE3Transform) -> float:
        t_plan_lps = plan_frame.t_lps_from_scap.compose(cand_pose)
        hits = 0
        for trial in eval_pool_ref.samples:
            t_exec_lps = trial.execution.apply_to_pose(t_plan_lps)
            t_real_scap = trial.anatomy.frame.transform_to_scap(t_exec_lps)
            ok, _ = ref_eval.evaluate_assembly(
                planning_spec.assembly, t_real_scap, trial.anatomy.vault, trial.anatomy.frame
            )
            if ok:
                hits += 1
        return hits / float(eval_pool_ref.n_samples)

    true_feas_ref = _eval_plan_in_ref_truth(ref_frame, cand_ref.pose_nom_scap_from_implant)
    true_feas_pred = _eval_plan_in_ref_truth(pred_frame, cand_pred.pose_nom_scap_from_implant)

    rob_ref_idx = {s.candidate_index for s in res_ref.candidate_summaries if s.planner_certified_feasible}
    rob_pred_idx = {s.candidate_index for s in res_pred.candidate_summaries if s.planner_certified_feasible}
    union_rob = rob_ref_idx | rob_pred_idx
    jaccard_rob = (len(rob_ref_idx & rob_pred_idx) / float(len(union_rob))) if union_rob else 1.0

    return ATEImpactCaseResult(
        research_case_id=research_case_id,
        cohort_type=cohort_type,
        method_key=method_key,
        input_perturbation_status=input_status,
        planning_impact_status="COMPUTED_SYNTHETIC_EXPERIMENT",
        glenoid_center_shift_mm=gc_shift,
        glenoid_plane_normal_delta_deg=gn_delta,
        plane_version_delta_deg=pv_delta,
        plane_inclination_delta_deg=pi_delta,
        humeral_center_shift_mm=hh_shift,
        pose_shift_translation_mm=pose_trans_mm,
        pose_shift_rotation_deg=pose_rot_deg,
        candidate_changed=(cand_ref.candidate_index != cand_pred.candidate_index),
        ref_selected_candidate_idx=cand_ref.candidate_index,
        pred_selected_candidate_idx=cand_pred.candidate_index,
        selected_pose_translation_delta_mm=sel_trans_delta,
        selected_pose_rotation_delta_deg=sel_rot_delta_deg,
        ref_plan_true_feasibility_on_ref_eval=true_feas_ref,
        pred_plan_true_feasibility_on_ref_eval=true_feas_pred,
        feasibility_delta_under_ref_eval=true_feas_pred - true_feas_ref,
        robust_feasible_count_ref=len(rob_ref_idx),
        robust_feasible_count_pred=len(rob_pred_idx),
        robust_feasible_count_delta=len(rob_pred_idx) - len(rob_ref_idx),
        robust_region_jaccard_ref_vs_pred=jaccard_rob,
        clinically_validated=False,
        synthetic_ate_experiment_only=True,
    )
