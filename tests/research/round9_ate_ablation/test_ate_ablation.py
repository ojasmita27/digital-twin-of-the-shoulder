"""
Isolated unit tests for ShoulderTwin A/T/E uncertainty and factorial ablation engine
(research/round9_ate_ablation/uncertainty.py and factorial.py).

Uses Python stdlib unittest so the suite runs cleanly both under `python3 -m unittest`
and `pytest`, with zero clinical API, database, or third-party dependencies.
"""

from __future__ import annotations

import math
import os
import statistics
import sys
import unittest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from research.round9_ate_ablation import (
    ALL_FACTORIAL_MODELS,
    MODEL_IDS,
    SYNTHETIC_REFERENCE_DISCLAIMER,
    AnatomicalSide,
    AnatomyUncertaintySpec,
    ATERandomStreams,
    ATESamplePool,
    CandidatePoseGrid,
    CylindricalHardwareSpec,
    ExecutionUncertaintySpec,
    FactorialModelSpec,
    FactorialValidationError,
    HardwareKind,
    ImplantHardwareAssembly,
    IndependentSyntheticEvaluator,
    IndependentVaultModelSpec,
    LandmarkUncertaintySpec,
    PlannerRuleConfig,
    RadialClearanceStatus,
    SE3Transform,
    ScapularFrame,
    ScapularLandmarks,
    SolidSamplingConfig,
    SurfaceUncertaintySpec,
    SyntheticGlenoidVault,
    TargetPreferenceNominal,
    TargetPreferenceUncertaintySpec,
    UncertaintyValidationError,
    derive_stream_seed,
    evaluate_factorial_experiment,
    optimize_factorial_model,
)
from research.round9_ate_ablation.factorial import _realize_implant_pose


def _default_landmarks(side: AnatomicalSide = AnatomicalSide.right) -> ScapularLandmarks:
    x_glen = -100.0 if side == AnatomicalSide.right else 100.0
    return ScapularLandmarks(
        side=side,
        glenoid_center_mm=(x_glen, 0.0, 0.0),
        glenoid_superior_mm=(x_glen, 0.0, 18.0),
        glenoid_inferior_mm=(x_glen, 0.0, -18.0),
        trigonum_scapulae_mm=(0.0, 0.0, 0.0),
        inferior_angle_mm=(0.0, 0.0, -110.0),
    )


def _default_vault() -> SyntheticGlenoidVault:
    return SyntheticGlenoidVault(
        vault_depth_mm=28.0,
        entry_radius_ap_mm=12.0,
        entry_radius_si_mm=15.0,
        taper_ap=0.25,
        taper_si=0.20,
    )


def _default_assembly() -> ImplantHardwareAssembly:
    peg = CylindricalHardwareSpec.from_endpoints(
        component_id="central_peg",
        kind=HardwareKind.peg,
        entry_point_local_mm=(0.0, 0.0, 0.0),
        tip_point_local_mm=(-14.0, 0.0, 0.0),
        radius_mm=3.5,
    )
    sup_screw = CylindricalHardwareSpec.from_endpoints(
        component_id="sup_screw",
        kind=HardwareKind.screw,
        entry_point_local_mm=(-1.0, 0.0, 7.5),
        tip_point_local_mm=(-18.0, 0.0, 4.5),
        radius_mm=2.0,
        entry_exemption_depth_mm=3.0,
    )
    return ImplantHardwareAssembly(components=(peg, sup_screw))


class TestATEUncertaintyAndFactorialEngine(unittest.TestCase):
    def test_zero_uncertainty_limit_across_all_eight_models(self):
        landmarks = _default_landmarks()
        vault = _default_vault()
        assembly = _default_assembly()
        grid = CandidatePoseGrid(
            side=AnatomicalSide.right,
            versions_rad=(math.radians(-5.0), math.radians(5.0)),
            inclinations_rad=(0.0, math.radians(5.0)),
            seating_offsets_mm=(-2.0, 0.0),
        )
        zero_a = AnatomyUncertaintySpec()
        zero_t = TargetPreferenceUncertaintySpec()
        zero_e = ExecutionUncertaintySpec()
        rules = PlannerRuleConfig(
            required_feasibility_prob=0.95,
            cvar_tail_fraction=0.25,
            cvar_weight=0.5,
            sampling_config=SolidSamplingConfig(n_axial=7, n_angular=10),
        )

        # With misspec_severity=0.0, independent reference matches nominal radii/depth & exponent=2.0
        zero_ref = IndependentVaultModelSpec(ref_n_axial=9, ref_n_angular=12).scaled(0.0)
        self.assertEqual(zero_ref.misspec_severity, 0.0)
        self.assertAlmostEqual(zero_ref.vault_depth_scale, 1.0, delta=1e-12)
        self.assertAlmostEqual(zero_ref.superellipse_exponent, 2.0, delta=1e-12)

        report = evaluate_factorial_experiment(
            grid=grid,
            assembly=assembly,
            nominal_landmarks=landmarks,
            nominal_vault=vault,
            anatomy_spec=zero_a,
            target_spec=zero_t,
            execution_spec=zero_e,
            rules=rules,
            reference_spec=zero_ref,
            misspec_sweep_severities=(0.0,),
            n_opt_samples=6,
            n_eval_samples=8,
            base_seed=42,
        )

        m000_opt = report.model_reports["M000"]
        m000_eval = report.evaluation_reports["M000"]
        for mid in MODEL_IDS:
            opt_r = report.model_reports[mid]
            ev_r = report.evaluation_reports[mid]
            self.assertEqual(opt_r.selected_candidate.candidate_index, m000_opt.selected_candidate.candidate_index)
            self.assertEqual(opt_r.selected_pose_planner_feasible, m000_opt.selected_pose_planner_feasible)
            self.assertFalse(ev_r.decision_changed_vs_m000)
            self.assertAlmostEqual(ev_r.translation_delta_vs_m000_mm, 0.0, delta=1e-12)
            self.assertAlmostEqual(ev_r.rotation_delta_vs_m000_rad, 0.0, delta=1e-12)
            for s_mid, s_0 in zip(opt_r.candidate_summaries, m000_opt.candidate_summaries):
                self.assertAlmostEqual(s_mid.planner_feasibility_rate, s_0.planner_feasibility_rate, delta=1e-12)
                self.assertAlmostEqual(s_mid.objective_score, s_0.objective_score, delta=1e-12)
                self.assertEqual(s_mid.planner_certified_feasible, s_0.planner_certified_feasible)
            self.assertAlmostEqual(ev_r.selected_pose_true_feasibility, m000_eval.selected_pose_true_feasibility, delta=1e-12)

    def test_rigid_se3_transformation_invariance(self):
        base_lm = _default_landmarks()
        vault = _default_vault()
        assembly = _default_assembly()
        grid = CandidatePoseGrid(
            side=AnatomicalSide.right,
            versions_rad=(math.radians(-4.0), 0.0, math.radians(4.0)),
            inclinations_rad=(0.0, math.radians(6.0)),
            seating_offsets_mm=(-1.5, 1.5),
        )
        rigid_g = SE3Transform.from_euler_xyz_deg((23.5, -17.0, 64.0), (145.0, -82.0, 39.5))
        moved_lm = ScapularLandmarks(
            side=base_lm.side,
            glenoid_center_mm=rigid_g.transform_point(base_lm.glenoid_center_mm),
            glenoid_superior_mm=rigid_g.transform_point(base_lm.glenoid_superior_mm),
            glenoid_inferior_mm=rigid_g.transform_point(base_lm.glenoid_inferior_mm),
            trigonum_scapulae_mm=rigid_g.transform_point(base_lm.trigonum_scapulae_mm),
            inferior_angle_mm=rigid_g.transform_point(base_lm.inferior_angle_mm),  # type: ignore[arg-type]
        )

        # For M000, M010, M001, M011 (using nominal anatomy + body_right execution perturbations),
        # applying any global SE(3) rigid transformation G to landmarks leaves scapular-frame geometry invariant.
        a_zero = AnatomyUncertaintySpec()
        t_spec = TargetPreferenceUncertaintySpec.from_std_devs(
            version_std_rad=math.radians(3.0),
            inclination_std_rad=math.radians(2.5),
            seating_std_mm=0.5,
            weight_log_std=0.1,
        )
        e_spec = ExecutionUncertaintySpec.from_std_devs(
            rot_std_rad=(0.02, 0.02, 0.02),
            trans_std_mm=(0.5, 0.5, 0.5),
            perturbation_mode="body_right",
        )
        rules = PlannerRuleConfig(
            required_feasibility_prob=0.8,
            sampling_config=SolidSamplingConfig(n_axial=9, n_angular=12),
        )

        pool_base = ATESamplePool(
            nominal_landmarks=base_lm,
            nominal_vault=vault,
            anatomy_spec=a_zero,
            target_spec=t_spec,
            execution_spec=e_spec,
            n_samples=16,
            base_seed=99,
            split="optimization",
        )
        pool_moved = ATESamplePool(
            nominal_landmarks=moved_lm,
            nominal_vault=vault,
            anatomy_spec=a_zero,
            target_spec=t_spec,
            execution_spec=e_spec,
            n_samples=16,
            base_seed=99,
            split="optimization",
        )

        for mid in ("M000", "M010", "M001", "M011"):
            spec = FactorialModelSpec.from_id(mid)
            r1 = optimize_factorial_model(spec, grid, assembly, pool_base, rules)
            r2 = optimize_factorial_model(spec, grid, assembly, pool_moved, rules)
            self.assertEqual(r1.selected_candidate.candidate_index, r2.selected_candidate.candidate_index)
            self.assertEqual(r1.selected_pose_planner_feasible, r2.selected_pose_planner_feasible)
            for s1, s2 in zip(r1.candidate_summaries, r2.candidate_summaries):
                self.assertAlmostEqual(s1.planner_feasibility_rate, s2.planner_feasibility_rate, delta=1e-12)
                self.assertAlmostEqual(s1.objective_score, s2.objective_score, delta=1e-11)

    def test_seed_reproducibility_and_ate_stream_isolation(self):
        lm = _default_landmarks()
        vault = _default_vault()
        a1 = AnatomyUncertaintySpec(
            landmarks=LandmarkUncertaintySpec.isotropic(
                glenoid_center_std_mm=0.8, glenoid_pole_std_mm=0.6, trigonum_std_mm=0.5, inferior_angle_std_mm=0.5
            ),
            surface=SurfaceUncertaintySpec(surface_radial_std_mm=0.5, vault_depth_std_mm=1.0),
        )
        a2 = AnatomyUncertaintySpec(
            landmarks=LandmarkUncertaintySpec.isotropic(
                glenoid_center_std_mm=1.8, glenoid_pole_std_mm=1.2, trigonum_std_mm=1.0, inferior_angle_std_mm=1.0
            ),
            surface=SurfaceUncertaintySpec(surface_radial_std_mm=1.5, vault_depth_std_mm=2.5),
        )
        t1 = TargetPreferenceUncertaintySpec.from_std_devs(version_std_rad=0.05, inclination_std_rad=0.04, seating_std_mm=0.5)
        t2 = TargetPreferenceUncertaintySpec.from_std_devs(version_std_rad=0.15, inclination_std_rad=0.10, seating_std_mm=1.5, weight_log_std=0.3)
        e1 = ExecutionUncertaintySpec.from_std_devs(rot_std_rad=(0.03, 0.03, 0.03), trans_std_mm=(0.6, 0.6, 0.6))
        e2 = ExecutionUncertaintySpec.from_std_devs(rot_std_rad=(0.08, 0.08, 0.08), trans_std_mm=(1.5, 1.5, 1.5))

        p_ref = ATESamplePool(
            nominal_landmarks=lm, nominal_vault=vault, anatomy_spec=a1, target_spec=t1, execution_spec=e1,
            n_samples=10, base_seed=777, split="optimization",
        )
        p_same = ATESamplePool(
            nominal_landmarks=lm, nominal_vault=vault, anatomy_spec=a1, target_spec=t1, execution_spec=e1,
            n_samples=10, base_seed=777, split="optimization",
        )
        p_diff_seed = ATESamplePool(
            nominal_landmarks=lm, nominal_vault=vault, anatomy_spec=a1, target_spec=t1, execution_spec=e1,
            n_samples=10, base_seed=778, split="optimization",
        )
        p_eval_split = ATESamplePool(
            nominal_landmarks=lm, nominal_vault=vault, anatomy_spec=a1, target_spec=t1, execution_spec=e1,
            n_samples=10, base_seed=777, split="held_out_evaluation",
        )

        # Same seed -> identical; different seed or split -> distinct
        for k in range(10):
            self.assertEqual(p_ref.samples[k], p_same.samples[k])
            self.assertNotEqual(p_ref.samples[k].anatomy, p_diff_seed.samples[k].anatomy)
            self.assertNotEqual(p_ref.samples[k].target, p_diff_seed.samples[k].target)
            self.assertNotEqual(p_ref.samples[k].execution, p_diff_seed.samples[k].execution)
            self.assertNotEqual(p_ref.samples[k].anatomy, p_eval_split.samples[k].anatomy)
            self.assertNotEqual(p_ref.samples[k].target, p_eval_split.samples[k].target)
            self.assertNotEqual(p_ref.samples[k].execution, p_eval_split.samples[k].execution)

        # Perturbing A leaves T & E bit-for-bit identical
        p_mod_a = ATESamplePool(
            nominal_landmarks=lm, nominal_vault=vault, anatomy_spec=a2, target_spec=t1, execution_spec=e1,
            n_samples=10, base_seed=777, split="optimization",
        )
        # Perturbing T leaves A & E bit-for-bit identical
        p_mod_t = ATESamplePool(
            nominal_landmarks=lm, nominal_vault=vault, anatomy_spec=a1, target_spec=t2, execution_spec=e1,
            n_samples=10, base_seed=777, split="optimization",
        )
        # Perturbing E leaves A & T bit-for-bit identical
        p_mod_e = ATESamplePool(
            nominal_landmarks=lm, nominal_vault=vault, anatomy_spec=a1, target_spec=t1, execution_spec=e2,
            n_samples=10, base_seed=777, split="optimization",
        )
        for k in range(10):
            self.assertNotEqual(p_ref.samples[k].anatomy, p_mod_a.samples[k].anatomy)
            self.assertEqual(p_ref.samples[k].target, p_mod_a.samples[k].target)
            self.assertEqual(p_ref.samples[k].execution, p_mod_a.samples[k].execution)

            self.assertEqual(p_ref.samples[k].anatomy, p_mod_t.samples[k].anatomy)
            self.assertNotEqual(p_ref.samples[k].target, p_mod_t.samples[k].target)
            self.assertEqual(p_ref.samples[k].execution, p_mod_t.samples[k].execution)

            self.assertEqual(p_ref.samples[k].anatomy, p_mod_e.samples[k].anatomy)
            self.assertEqual(p_ref.samples[k].target, p_mod_e.samples[k].target)
            self.assertNotEqual(p_ref.samples[k].execution, p_mod_e.samples[k].execution)

    def test_common_random_numbers_sample_equality_across_models(self):
        pool = ATESamplePool(
            nominal_landmarks=_default_landmarks(),
            nominal_vault=_default_vault(),
            anatomy_spec=AnatomyUncertaintySpec(
                landmarks=LandmarkUncertaintySpec.isotropic(glenoid_center_std_mm=0.7),
                surface=SurfaceUncertaintySpec(surface_radial_std_mm=0.4, vault_depth_std_mm=0.8),
            ),
            target_spec=TargetPreferenceUncertaintySpec.from_std_devs(version_std_rad=0.05, seating_std_mm=0.4),
            execution_spec=ExecutionUncertaintySpec.from_std_devs(rot_std_rad=(0.02, 0.02, 0.02), trans_std_mm=(0.4, 0.4, 0.4)),
            n_samples=8,
            base_seed=1234,
            split="optimization",
        )
        for k in range(8):
            resolved = {
                spec.model_id: pool.resolve_trial(
                    k, use_anatomy=spec.use_anatomy, use_target=spec.use_target, use_execution=spec.use_execution
                )
                for spec in ALL_FACTORIAL_MODELS
            }
            # A-active models get identical AnatomySample; A-inactive get nominal_anatomy
            for mid in ("M100", "M110", "M101", "M111"):
                self.assertEqual(resolved[mid].anatomy, resolved["M100"].anatomy)
            for mid in ("M000", "M010", "M001", "M011"):
                self.assertEqual(resolved[mid].anatomy, pool.nominal_anatomy)
            # T-active models get identical TargetPreferenceSample; T-inactive get nominal_target
            for mid in ("M010", "M110", "M011", "M111"):
                self.assertEqual(resolved[mid].target, resolved["M010"].target)
            for mid in ("M000", "M100", "M001", "M101"):
                self.assertEqual(resolved[mid].target, pool.nominal_target)
            # E-active models get identical ExecutionSample; E-inactive get nominal_execution
            for mid in ("M001", "M101", "M011", "M111"):
                self.assertEqual(resolved[mid].execution, resolved["M001"].execution)
            for mid in ("M000", "M100", "M010", "M110"):
                self.assertEqual(resolved[mid].execution, pool.nominal_execution)

    def test_target_preference_never_relaxes_hard_constraints_and_shifts_feasible_choice(self):
        landmarks = _default_landmarks()
        # Vault depth=19mm: peg entry=-5mm, tip=-21mm -> at seating=0.0mm tip depth=21 > 19 (breach),
        # while at seating=+4.0mm entry depth=1mm >= 0 and tip depth=17mm <= 19mm (strictly feasible).
        shallow_vault = SyntheticGlenoidVault(vault_depth_mm=19.0, entry_radius_ap_mm=12.0, entry_radius_si_mm=15.0)
        long_peg_only = ImplantHardwareAssembly(
            components=(
                CylindricalHardwareSpec.from_endpoints(
                    component_id="long_peg",
                    kind=HardwareKind.peg,
                    entry_point_local_mm=(-5.0, 0.0, 0.0),
                    tip_point_local_mm=(-21.0, 0.0, 0.0),
                    radius_mm=3.0,
                ),
            )
        )
        grid_hard = CandidatePoseGrid(
            side=AnatomicalSide.right,
            versions_rad=(0.0,),
            inclinations_rad=(0.0,),
            seating_offsets_mm=(0.0, 4.0),  # idx 0 violates depth; idx 1 satisfies both entry & depth
        )
        strong_t = TargetPreferenceUncertaintySpec.from_std_devs(
            nominal=TargetPreferenceNominal(
                preferred_seating_offset_mm=0.0,
                weight_seating=10.0,
            ),
            seating_std_mm=2.0,
        )
        rules = PlannerRuleConfig(
            required_feasibility_prob=0.8,
            cvar_tail_fraction=0.25,
            cvar_weight=2.0,
            sampling_config=SolidSamplingConfig(n_axial=9, n_angular=12),
        )
        pool_hard = ATESamplePool(
            nominal_landmarks=landmarks,
            nominal_vault=shallow_vault,
            anatomy_spec=AnatomyUncertaintySpec(),
            target_spec=strong_t,
            execution_spec=ExecutionUncertaintySpec(),
            n_samples=20,
            base_seed=555,
            split="optimization",
        )
        for mid in ("M000", "M010", "M110", "M011", "M111"):
            res = optimize_factorial_model(FactorialModelSpec.from_id(mid), grid_hard, long_peg_only, pool_hard, rules)
            self.assertFalse(res.candidate_summaries[0].planner_certified_feasible)
            self.assertTrue(res.candidate_summaries[1].planner_certified_feasible)
            self.assertEqual(res.selected_candidate.candidate_index, 1)

        # Now test feasible-only objective shift: T=1 with asymmetric retroversion penalty & CVaR
        # shifts decision from nominal preferred target (idx 0: 0 deg) to safer anteverted pose (idx 1: +4 deg).
        deep_vault = _default_vault()
        small_peg = ImplantHardwareAssembly(
            components=(
                CylindricalHardwareSpec.from_endpoints(
                    component_id="short_peg",
                    kind=HardwareKind.peg,
                    entry_point_local_mm=(0.0, 0.0, 0.0),
                    tip_point_local_mm=(-10.0, 0.0, 0.0),
                    radius_mm=3.0,
                ),
            )
        )
        grid_soft = CandidatePoseGrid(
            side=AnatomicalSide.right,
            versions_rad=(0.0, math.radians(4.0)),
            inclinations_rad=(0.0,),
            seating_offsets_mm=(-1.0,),
        )
        asym_t = TargetPreferenceUncertaintySpec.from_std_devs(
            nominal=TargetPreferenceNominal(
                preferred_version_rad=0.0,
                preferred_seating_offset_mm=-1.0,
                weight_version=5.0,
                retroversion_penalty_multiplier=8.0,
            ),
            version_std_rad=math.radians(6.0),
        )
        pool_soft = ATESamplePool(
            nominal_landmarks=landmarks,
            nominal_vault=deep_vault,
            anatomy_spec=AnatomyUncertaintySpec(),
            target_spec=asym_t,
            execution_spec=ExecutionUncertaintySpec(),
            n_samples=64,
            base_seed=2026,
            split="optimization",
        )
        rules_cvar = PlannerRuleConfig(
            required_feasibility_prob=0.95,
            cvar_tail_fraction=0.20,
            cvar_weight=2.0,
            sampling_config=SolidSamplingConfig(n_axial=7, n_angular=10),
        )
        res_m000 = optimize_factorial_model(FactorialModelSpec.from_id("M000"), grid_soft, small_peg, pool_soft, rules_cvar)
        res_m010 = optimize_factorial_model(FactorialModelSpec.from_id("M010"), grid_soft, small_peg, pool_soft, rules_cvar)
        self.assertEqual(res_m000.selected_candidate.candidate_index, 0)
        self.assertEqual(res_m010.selected_candidate.candidate_index, 1)

    def test_all_eight_factorial_models_budget_and_independent_evaluator(self):
        landmarks = _default_landmarks()
        vault = SyntheticGlenoidVault(vault_depth_mm=22.0, entry_radius_ap_mm=10.5, entry_radius_si_mm=14.0, taper_ap=0.15, taper_si=0.15)
        # Assembly has a peg near lateral-AP margin + depth so planner accepts boundary pose (0 deg, 0 seating)
        # while misspecified pinched-neck super-elliptical reference catches boundary breach!
        peg_rim = CylindricalHardwareSpec.from_endpoints(
            component_id="rim_peg",
            kind=HardwareKind.peg,
            entry_point_local_mm=(0.0, 5.5, 0.0),
            tip_point_local_mm=(-16.0, 5.5, 0.0),
            radius_mm=3.2,  # max y = 8.7mm; planner at u=16/22 gives r_ap = 10.5*(1 - 0.15*0.727) = 9.35mm (>8.7mm feasible!)
        )
        sup_screw = CylindricalHardwareSpec.from_endpoints(
            component_id="sup_screw",
            kind=HardwareKind.screw,
            entry_point_local_mm=(-1.0, 0.0, 6.0),
            tip_point_local_mm=(-15.0, 0.0, 3.0),
            radius_mm=2.0,
            entry_exemption_depth_mm=3.0,
        )
        assembly = ImplantHardwareAssembly(components=(peg_rim, sup_screw))
        grid = CandidatePoseGrid(
            side=AnatomicalSide.right,
            versions_rad=(math.radians(-4.0), 0.0, math.radians(4.0)),
            inclinations_rad=(0.0,),
            seating_offsets_mm=(0.0, 4.0),
        )
        a_spec = AnatomyUncertaintySpec(
            landmarks=LandmarkUncertaintySpec.isotropic(glenoid_center_std_mm=0.6, glenoid_pole_std_mm=0.4),
            surface=SurfaceUncertaintySpec(surface_radial_std_mm=0.6, vault_depth_std_mm=1.2),
        )
        t_spec = TargetPreferenceUncertaintySpec.from_std_devs(
            nominal=TargetPreferenceNominal(preferred_seating_offset_mm=0.0, weight_seating=1.0),
            version_std_rad=math.radians(3.0),
            seating_std_mm=0.3,
        )
        e_spec = ExecutionUncertaintySpec.from_std_devs(
            rot_std_rad=(0.025, 0.025, 0.025),
            trans_std_mm=(0.6, 0.6, 0.6),
        )
        rules = PlannerRuleConfig(
            required_feasibility_prob=0.80,
            sampling_config=SolidSamplingConfig(n_axial=9, n_angular=12),
        )
        ref_spec = IndependentVaultModelSpec(
            vault_depth_bias_mm=-1.5,
            vault_depth_scale=0.92,
            entry_radius_bias_mm=-0.5,
            waist_pinch_fraction=0.22,
            quad_taper_ap=0.18,
            superellipse_exponent=2.3,
            ref_n_axial=15,
            ref_n_angular=16,
            misspec_severity=1.0,
        )

        report = evaluate_factorial_experiment(
            grid=grid,
            assembly=assembly,
            nominal_landmarks=landmarks,
            nominal_vault=vault,
            anatomy_spec=a_spec,
            target_spec=t_spec,
            execution_spec=e_spec,
            rules=rules,
            reference_spec=ref_spec,
            misspec_sweep_severities=(0.0, 0.5, 1.5),
            n_opt_samples=20,
            n_eval_samples=24,
            base_seed=314159,
        )

        self.assertEqual(set(report.model_reports.keys()), set(MODEL_IDS))
        self.assertEqual(set(report.evaluation_reports.keys()), set(MODEL_IDS))
        self.assertEqual(report.reference_disclaimer, SYNTHETIC_REFERENCE_DISCLAIMER)
        self.assertIn("not physical cadaveric", report.reference_disclaimer.lower())

        # Budget verification
        n_cand = len(grid.candidates)
        self.assertEqual(report.evaluation_reports["M000"].budget.opt_scenarios_per_candidate, 1)
        self.assertEqual(report.evaluation_reports["M000"].budget.geometry_evaluations_opt, n_cand)
        self.assertEqual(report.evaluation_reports["M010"].budget.geometry_evaluations_opt, n_cand)
        self.assertEqual(report.evaluation_reports["M010"].budget.target_evaluations_opt, n_cand * 20)
        for mid in ("M100", "M001", "M110", "M101", "M011", "M111"):
            b = report.evaluation_reports[mid].budget
            self.assertEqual(b.opt_scenarios_per_candidate, 20)
            self.assertEqual(b.geometry_evaluations_opt, n_cand * 20)
            self.assertEqual(b.heldout_scenarios_evaluated, 24)

        # M000 planner over-certifies risky boundary poses under misspecified pinched neck
        m000_ev = report.evaluation_reports["M000"]
        self.assertGreater(m000_ev.robust_region.planner_feasible_count, 0)
        self.assertGreater(m000_ev.false_feasibility_rate, 0.0)
        self.assertGreater(m000_ev.robust_region.false_feasible_candidate_count, 0)
        self.assertGreater(m000_ev.constraint_failures.any_failure_rate, 0.0)

        # Sensitivity sweep shows monotonic degradation for M000 as misspec severity increases 0.0 -> 0.5 -> 1.5
        m000_sweep = [pt for pt in report.misspecification_sensitivity if pt.model_id == "M000"]
        self.assertEqual([pt.severity for pt in m000_sweep], [0.0, 0.5, 1.5])
        self.assertGreaterEqual(m000_sweep[0].selected_pose_true_feasibility, m000_sweep[1].selected_pose_true_feasibility)
        self.assertGreaterEqual(m000_sweep[1].selected_pose_true_feasibility, m000_sweep[2].selected_pose_true_feasibility)

    def test_independent_evaluator_screw_na_and_unconditional_depth(self):
        frame = ScapularFrame.from_landmarks(_default_landmarks())
        vault = SyntheticGlenoidVault(vault_depth_mm=10.0, entry_radius_ap_mm=12.0, entry_radius_si_mm=15.0)
        ref_eval = IndependentSyntheticEvaluator(
            IndependentVaultModelSpec(
                vault_depth_bias_mm=-2.0,
                vault_depth_scale=1.0,
                entry_radius_bias_mm=-1.0,
                waist_pinch_fraction=0.1,
                quad_taper_ap=0.05,
                quad_taper_si=0.05,
                superellipse_exponent=2.2,
                ref_n_axial=10,
                ref_n_angular=12,
                misspec_severity=1.0,  # true_depth = 10*1 - 2 = 8.0 mm
            )
        )
        # Screw wholly inside entry_exemption_depth_mm=12.0 mm, shallow enough (7mm < 8mm) -> radial N/A, depth OK
        safe_short_screw = CylindricalHardwareSpec.from_endpoints(
            component_id="safe_short_screw",
            kind=HardwareKind.screw,
            entry_point_local_mm=(0.0, 13.0, 0.0),  # outside radial wall, but wholly inside exemption
            tip_point_local_mm=(-7.0, 13.0, 0.0),
            radius_mm=1.5,
            entry_exemption_depth_mm=12.0,
        )
        out_ok = ref_eval.evaluate_component(safe_short_screw, SE3Transform.identity(), vault, frame)
        self.assertEqual(out_ok.radial_status, RadialClearanceStatus.not_applicable_all_exempt)
        self.assertIsNone(out_ok.radial_margin_mm)
        self.assertIsNone(out_ok.radial_feasible)
        self.assertTrue(out_ok.depth_feasible)
        self.assertTrue(out_ok.component_feasible)

        # Same wholly-exempt screw shifted deeper to 9.0mm > true_depth (8.0mm) -> MUST fail depth even though exempt!
        deep_short_screw = CylindricalHardwareSpec.from_endpoints(
            component_id="deep_short_screw",
            kind=HardwareKind.screw,
            entry_point_local_mm=(0.0, 13.0, 0.0),
            tip_point_local_mm=(-9.0, 13.0, 0.0),
            radius_mm=1.5,
            entry_exemption_depth_mm=12.0,
        )
        out_deep = ref_eval.evaluate_component(deep_short_screw, SE3Transform.identity(), vault, frame)
        self.assertEqual(out_deep.radial_status, RadialClearanceStatus.not_applicable_all_exempt)
        self.assertFalse(out_deep.depth_feasible)
        self.assertLess(out_deep.depth_margin_mm, 0.0)
        self.assertFalse(out_deep.component_feasible)

        # Proud entry (d < 0) inside exemption MUST fail depth_feasible
        proud_screw = CylindricalHardwareSpec.from_endpoints(
            component_id="proud_screw",
            kind=HardwareKind.screw,
            entry_point_local_mm=(1.0, 0.0, 0.0),
            tip_point_local_mm=(-5.0, 0.0, 0.0),
            radius_mm=1.5,
            entry_exemption_depth_mm=12.0,
        )
        out_proud = ref_eval.evaluate_component(proud_screw, SE3Transform.identity(), vault, frame)
        self.assertFalse(out_proud.depth_feasible)
        self.assertFalse(out_proud.component_feasible)

    def test_monte_carlo_convergence(self):
        landmarks = _default_landmarks()
        # Surface depth N(0, 1.0^2) around vault_depth=16.0 with peg length 16.0 -> true feasible probability ~ 0.5
        vault = SyntheticGlenoidVault(vault_depth_mm=16.0, entry_radius_ap_mm=12.0, entry_radius_si_mm=15.0)
        peg = CylindricalHardwareSpec.from_endpoints(
            component_id="conv_peg",
            kind=HardwareKind.peg,
            entry_point_local_mm=(0.0, 0.0, 0.0),
            tip_point_local_mm=(-16.0, 0.0, 0.0),
            radius_mm=2.5,
        )
        assembly = ImplantHardwareAssembly(components=(peg,))
        grid = CandidatePoseGrid(
            side=AnatomicalSide.right,
            versions_rad=(0.0,),
            inclinations_rad=(0.0,),
            seating_offsets_mm=(0.0,),
        )
        a_spec = AnatomyUncertaintySpec(
            surface=SurfaceUncertaintySpec(vault_depth_std_mm=1.0),
        )
        rules = PlannerRuleConfig(
            required_feasibility_prob=0.1,
            sampling_config=SolidSamplingConfig(n_axial=2, n_angular=4, radial_fractions=(0.0, 1.0)),
        )
        m100 = FactorialModelSpec.from_id("M100")

        errs_small = []
        errs_large = []
        for seed in range(100, 110):
            p_small = ATESamplePool(
                nominal_landmarks=landmarks,
                nominal_vault=vault,
                anatomy_spec=a_spec,
                target_spec=TargetPreferenceUncertaintySpec(),
                execution_spec=ExecutionUncertaintySpec(),
                n_samples=16,
                base_seed=seed,
                split="optimization",
            )
            p_large = ATESamplePool(
                nominal_landmarks=landmarks,
                nominal_vault=vault,
                anatomy_spec=a_spec,
                target_spec=TargetPreferenceUncertaintySpec(),
                execution_spec=ExecutionUncertaintySpec(),
                n_samples=256,
                base_seed=seed,
                split="optimization",
            )
            r_small = optimize_factorial_model(m100, grid, assembly, p_small, rules)
            r_large = optimize_factorial_model(m100, grid, assembly, p_large, rules)
            errs_small.append(r_small.candidate_summaries[0].planner_feasibility_rate - 0.5)
            errs_large.append(r_large.candidate_summaries[0].planner_feasibility_rate - 0.5)

        stdev_small = statistics.pstdev(errs_small)
        stdev_large = statistics.pstdev(errs_large)
        self.assertGreater(stdev_small, 2.5 * stdev_large)
        self.assertLess(stdev_large, 0.06)

    def test_invalid_inputs_rejected(self):
        # Asymmetric / indefinite / NaN covariances rejected
        with self.assertRaises(UncertaintyValidationError):
            LandmarkUncertaintySpec(glenoid_center_cov_mm2=((1.0, 2.0, 0.0), (2.0, 1.0, 0.0), (0.0, 0.0, 1.0)))
        with self.assertRaises(UncertaintyValidationError):
            LandmarkUncertaintySpec(glenoid_center_cov_mm2=((1.0, 0.2, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)))
        with self.assertRaises(UncertaintyValidationError):
            TargetPreferenceUncertaintySpec.from_std_devs(version_std_rad=-0.1)
        with self.assertRaises(UncertaintyValidationError):
            ExecutionUncertaintySpec(se3_tangent_cov=((float("nan"), 0, 0, 0, 0, 0),) + ((0,) * 6,) * 5)
        with self.assertRaises(UncertaintyValidationError):
            ExecutionUncertaintySpec(perturbation_mode="bad_mode")  # type: ignore[arg-type]

        # Invalid seeds, split, factor, n_samples
        with self.assertRaises(UncertaintyValidationError):
            derive_stream_seed(True, "optimization", "A")  # type: ignore[arg-type]
        with self.assertRaises(UncertaintyValidationError):
            derive_stream_seed(1, "bad_split", "A")
        with self.assertRaises(UncertaintyValidationError):
            derive_stream_seed(1, "optimization", "X")
        with self.assertRaises(UncertaintyValidationError):
            ATERandomStreams(base_seed=1.5, split="optimization")  # type: ignore[arg-type]
        with self.assertRaises(UncertaintyValidationError):
            ATESamplePool(
                nominal_landmarks=_default_landmarks(),
                nominal_vault=_default_vault(),
                anatomy_spec=AnatomyUncertaintySpec(),
                target_spec=TargetPreferenceUncertaintySpec(),
                execution_spec=ExecutionUncertaintySpec(),
                n_samples=0,
                base_seed=1,
                split="optimization",
            )

        # Factorial validation errors
        with self.assertRaises(FactorialValidationError):
            FactorialModelSpec("M999", False, False, False)
        with self.assertRaises(FactorialValidationError):
            FactorialModelSpec("M000", True, False, False)
        with self.assertRaises(FactorialValidationError):
            ImplantHardwareAssembly(components=())
        p1 = CylindricalHardwareSpec.from_endpoints("dup", HardwareKind.peg, (0, 0, 0), (-10, 0, 0), 2.0)
        p2 = CylindricalHardwareSpec.from_endpoints("dup", HardwareKind.peg, (0, 2, 0), (-10, 2, 0), 2.0)
        with self.assertRaises(FactorialValidationError):
            ImplantHardwareAssembly(components=(p1, p2))
        with self.assertRaises(FactorialValidationError):
            CandidatePoseGrid(side=AnatomicalSide.right, versions_rad=(), inclinations_rad=(0.0,), seating_offsets_mm=(0.0,))
        with self.assertRaises(FactorialValidationError):
            PlannerRuleConfig(required_feasibility_prob=0.0)
        with self.assertRaises(FactorialValidationError):
            PlannerRuleConfig(required_feasibility_prob=1.2)
        with self.assertRaises(FactorialValidationError):
            IndependentVaultModelSpec(waist_pinch_fraction=0.8)
        with self.assertRaises(FactorialValidationError):
            IndependentVaultModelSpec(superellipse_exponent=1.2)
        with self.assertRaises(FactorialValidationError):
            IndependentVaultModelSpec(ref_n_axial=2)


if __name__ == "__main__":
    unittest.main()
