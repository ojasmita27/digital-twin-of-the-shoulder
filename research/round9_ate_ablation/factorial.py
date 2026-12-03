"""
Complete 2^3 A/T/E Factorial Model Family (M000..M111) and Independent Misspecified
Synthetic Reference Evaluator for ShoulderTwin Research.

Notice:
- M000..M111 share a single CandidatePoseGrid and Common Random Numbers (CRN)
  optimization ATESamplePool, plus a separate held-out evaluation ATESamplePool.
- Target uncertainty (T) only modulates the soft biomechanical target objective;
  hard peg/screw containment safety constraints are NEVER relaxed.
- IndependentReferenceEvaluator uses a separately parameterized non-linear
  super-elliptical pinched-neck vault model and independent dense quadrature,
  not the planner's SyntheticGlenoidVault / evaluate_hardware_clearance solver.
  All evaluation metrics represent synthetic reference evaluation only, NOT
  physical cadaveric testing or clinical ground truth.

Pure Python float64 stdlib. No clinical API, DB, or React dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .geometry import (
    AnatomicalSide,
    CylindricalHardwareSpec,
    GeometryValidationError,
    HardwareKind,
    RadialClearanceStatus,
    ScapularFrame,
    SolidSamplingConfig,
    SyntheticGlenoidVault,
    compute_glenoid_orientation,
    evaluate_hardware_clearance,
    sample_cylinder_solid_local,
)
from .se3 import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    SE3Transform,
    Vec3,
    euler_xyz_rad_to_so3,
    geodesic_distance_so3,
    vec_norm,
    vec_sub,
)
from .uncertainty import (
    AnatomySample,
    AnatomyUncertaintySpec,
    ATESamplePool,
    ExecutionSample,
    ExecutionUncertaintySpec,
    TargetPreferenceSample,
    TargetPreferenceUncertaintySpec,
    UncertaintyValidationError,
)

MODEL_BITS: Dict[str, Tuple[bool, bool, bool]] = {
    "M000": (False, False, False),
    "M100": (True, False, False),
    "M010": (False, True, False),
    "M001": (False, False, True),
    "M110": (True, True, False),
    "M101": (True, False, True),
    "M011": (False, True, True),
    "M111": (True, True, True),
}
MODEL_IDS: Tuple[str, ...] = tuple(MODEL_BITS.keys())

SYNTHETIC_REFERENCE_DISCLAIMER = (
    "Synthetic misspecified reference evaluation only; not physical cadaveric "
    "measurement or clinical ground truth."
)


class FactorialValidationError(ValueError):
    """Raised when factorial experiment configurations or candidates are invalid."""


def _finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise FactorialValidationError(f"{name} must be a real number, not bool.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise FactorialValidationError(f"{name} must be a real number.") from exc
    if not math.isfinite(num):
        raise FactorialValidationError(f"{name} must be finite (got {value!r}).")
    return num


def _nonnegative_float(value: Any, name: str) -> float:
    val = _finite_float(value, name)
    if val < 0.0:
        raise FactorialValidationError(f"{name} must be non-negative (got {val}).")
    return val


@dataclass(frozen=True)
class FactorialModelSpec:
    """Explicit A/T/E activation flags for a single model in {M000..M111}."""

    model_id: str
    use_anatomy: bool
    use_target: bool
    use_execution: bool

    def __post_init__(self) -> None:
        if self.model_id not in MODEL_BITS:
            raise FactorialValidationError(f"Unknown model_id {self.model_id!r}; expected one of {MODEL_IDS}.")
        expected = MODEL_BITS[self.model_id]
        if (self.use_anatomy, self.use_target, self.use_execution) != expected:
            raise FactorialValidationError(
                f"Model {self.model_id} requires (A,T,E)={expected}, got "
                f"{(self.use_anatomy, self.use_target, self.use_execution)}."
            )

    @classmethod
    def from_id(cls, model_id: str) -> "FactorialModelSpec":
        if model_id not in MODEL_BITS:
            raise FactorialValidationError(f"Unknown model_id {model_id!r}; expected one of {MODEL_IDS}.")
        a, t, e = MODEL_BITS[model_id]
        return cls(model_id=model_id, use_anatomy=a, use_target=t, use_execution=e)


ALL_FACTORIAL_MODELS: Tuple[FactorialModelSpec, ...] = tuple(
    FactorialModelSpec.from_id(mid) for mid in MODEL_IDS
)


@dataclass(frozen=True)
class ImplantHardwareAssembly:
    """Collection of implant pegs and screws in implant-local millimetres."""

    components: Tuple[CylindricalHardwareSpec, ...]

    def __post_init__(self) -> None:
        if not self.components:
            raise FactorialValidationError("ImplantHardwareAssembly must contain at least one peg or screw.")
        seen_ids = set()
        for comp in self.components:
            if not isinstance(comp, CylindricalHardwareSpec):
                raise FactorialValidationError("All assembly components must be CylindricalHardwareSpec instances.")
            if comp.component_id in seen_ids:
                raise FactorialValidationError(f"Duplicate component_id '{comp.component_id}' in hardware assembly.")
            seen_ids.add(comp.component_id)


@dataclass(frozen=True)
class CandidatePose:
    """Candidate planned implant pose parameterized in the nominal scapular frame."""

    candidate_index: int
    version_rad: float
    inclination_rad: float
    seating_offset_mm: float
    ap_offset_mm: float
    si_offset_mm: float
    pose_nom_scap_from_implant: SE3Transform


class CandidatePoseGrid:
    """Shared finite grid of candidate implant poses used identically by all 8 models."""

    def __init__(
        self,
        *,
        side: AnatomicalSide,
        versions_rad: Sequence[float],
        inclinations_rad: Sequence[float],
        seating_offsets_mm: Sequence[float],
        ap_offsets_mm: Sequence[float] = (0.0,),
        si_offsets_mm: Sequence[float] = (0.0,),
    ) -> None:
        if not isinstance(side, AnatomicalSide):
            side = AnatomicalSide(side)
        self.side = side
        ant_sign = 1.0 if side == AnatomicalSide.right else -1.0

        v_list = [_finite_float(v, "versions_rad") for v in versions_rad]
        i_list = [_finite_float(v, "inclinations_rad") for v in inclinations_rad]
        s_list = [_finite_float(v, "seating_offsets_mm") for v in seating_offsets_mm]
        ap_list = [_finite_float(v, "ap_offsets_mm") for v in ap_offsets_mm]
        si_list = [_finite_float(v, "si_offsets_mm") for v in si_offsets_mm]

        if not (v_list and i_list and s_list and ap_list and si_list):
            raise FactorialValidationError("CandidatePoseGrid axes cannot be empty.")

        candidates: List[CandidatePose] = []
        idx = 0
        for ver in v_list:
            for inc in i_list:
                for seat in s_list:
                    for ap in ap_list:
                        for si in si_list:
                            # Rotate +X_implant (1,0,0) toward +e_ant by ver and +e_sup by inc.
                            rot = euler_xyz_rad_to_so3((0.0, -inc, ant_sign * ver))
                            trans = (seat, ant_sign * ap, si)
                            pose = SE3Transform(
                                rotation=rot,
                                translation=trans,
                                coordinate_system=COORDINATE_SYSTEM,
                                length_unit=LENGTH_UNIT,
                                unit_verified=True,
                            )
                            candidates.append(
                                CandidatePose(
                                    candidate_index=idx,
                                    version_rad=ver,
                                    inclination_rad=inc,
                                    seating_offset_mm=seat,
                                    ap_offset_mm=ap,
                                    si_offset_mm=si,
                                    pose_nom_scap_from_implant=pose,
                                )
                            )
                            idx += 1
        self.candidates: Tuple[CandidatePose, ...] = tuple(candidates)


@dataclass(frozen=True)
class PlannerRuleConfig:
    """
    Optimization hard constraint and target objective settings shared across M000..M111.
    """

    required_feasibility_prob: float = 0.95
    min_radial_margin_mm: float = 0.0
    min_depth_margin_mm: float = 0.0
    cvar_tail_fraction: float = 0.2
    cvar_weight: float = 0.0
    sampling_config: SolidSamplingConfig = SolidSamplingConfig()

    def __post_init__(self) -> None:
        prob = _finite_float(self.required_feasibility_prob, "required_feasibility_prob")
        if not (0.0 < prob <= 1.0):
            raise FactorialValidationError(f"required_feasibility_prob must be in (0, 1], got {prob}.")
        object.__setattr__(self, "required_feasibility_prob", prob)
        object.__setattr__(self, "min_radial_margin_mm", _nonnegative_float(self.min_radial_margin_mm, "min_radial_margin_mm"))
        object.__setattr__(self, "min_depth_margin_mm", _nonnegative_float(self.min_depth_margin_mm, "min_depth_margin_mm"))
        tail = _finite_float(self.cvar_tail_fraction, "cvar_tail_fraction")
        if not (0.0 < tail <= 1.0):
            raise FactorialValidationError("cvar_tail_fraction must be in (0, 1].")
        object.__setattr__(self, "cvar_tail_fraction", tail)
        object.__setattr__(self, "cvar_weight", _nonnegative_float(self.cvar_weight, "cvar_weight"))
        if not isinstance(self.sampling_config, SolidSamplingConfig):
            raise FactorialValidationError("sampling_config must be a SolidSamplingConfig instance.")


def _realize_implant_pose(
    candidate: CandidatePose,
    nominal_frame: ScapularFrame,
    anatomy: AnatomySample,
    execution: ExecutionSample,
) -> Tuple[SE3Transform, SE3Transform]:
    """
    Map planned implant pose from nominal scapular frame into LPS, apply SE(3) execution
    perturbation, and transform into the realized patient scapular frame.
    Returns (t_real_lps_from_implant, t_real_scap_from_implant).
    """
    t_plan_lps = nominal_frame.t_lps_from_scap.compose(candidate.pose_nom_scap_from_implant)
    t_exec_lps = execution.apply_to_pose(t_plan_lps)
    t_exec_real_scap = anatomy.frame.transform_to_scap(t_exec_lps)
    return t_exec_lps, t_exec_real_scap


def _target_alignment_loss(
    t_real_lps_from_implant: SE3Transform,
    t_real_scap_from_implant: SE3Transform,
    realized_frame: ScapularFrame,
    target: TargetPreferenceSample,
) -> float:
    """Compute asymmetric quadratic alignment cost relative to TargetPreferenceSample."""
    outward_lps = t_real_lps_from_implant.transform_direction((1.0, 0.0, 0.0))
    try:
        orient = compute_glenoid_orientation(realized_frame, outward_lps)
        ver = orient.version_rad
        inc = orient.inclination_rad
    except GeometryValidationError:
        return 1e6

    dv = ver - target.preferred_version_rad
    if dv < 0.0:
        dv *= target.retroversion_penalty_multiplier
    di = inc - target.preferred_inclination_rad
    if di > 0.0:
        di *= target.superior_tilt_penalty_multiplier
    ds = t_real_scap_from_implant.translation[0] - target.preferred_seating_offset_mm

    return (
        target.weight_version * (dv * dv)
        + target.weight_inclination * (di * di)
        + target.weight_seating * (ds * ds)
    )


def _planner_scenario_feasible(
    assembly: ImplantHardwareAssembly,
    t_real_scap_from_implant: SE3Transform,
    anatomy: AnatomySample,
    rules: PlannerRuleConfig,
) -> bool:
    for comp in assembly.components:
        res = evaluate_hardware_clearance(
            comp,
            t_real_scap_from_implant,
            anatomy.vault,
            anatomy.frame,
            rules.sampling_config,
        )
        if not res.depth_contained or res.min_depth_clearance_mm < rules.min_depth_margin_mm:
            return False
        if res.radial_status == RadialClearanceStatus.evaluated:
            if res.min_radial_clearance_mm is None or res.min_radial_clearance_mm < rules.min_radial_margin_mm:
                return False
    return True


@dataclass(frozen=True)
class ModelBudgetRecord:
    """Explicit computational budget accounting per factorial model."""

    model_id: str
    candidate_count: int
    opt_scenarios_per_candidate: int
    geometry_evaluations_opt: int
    target_evaluations_opt: int
    heldout_scenarios_evaluated: int
    budget_note: str


@dataclass(frozen=True)
class CandidateOptimizationSummary:
    candidate_index: int
    planner_feasibility_rate: float
    planner_certified_feasible: bool
    expected_target_loss: float
    cvar_target_loss: float
    objective_score: float


@dataclass(frozen=True)
class ModelOptimizationResult:
    spec: FactorialModelSpec
    selected_candidate: CandidatePose
    selected_pose_planner_feasible: bool
    candidate_summaries: Tuple[CandidateOptimizationSummary, ...]
    budget: ModelBudgetRecord


def optimize_factorial_model(
    spec: FactorialModelSpec,
    grid: CandidatePoseGrid,
    assembly: ImplantHardwareAssembly,
    opt_pool: ATESamplePool,
    rules: PlannerRuleConfig,
) -> ModelOptimizationResult:
    """
    Optimize a single model M in {M000..M111} over CandidatePoseGrid using the shared CRN
    optimization ATESamplePool.
    """
    if not isinstance(spec, FactorialModelSpec):
        raise FactorialValidationError("spec must be a FactorialModelSpec.")
    if not isinstance(opt_pool, ATESamplePool):
        raise FactorialValidationError("opt_pool must be an ATESamplePool.")

    n_cand = len(grid.candidates)
    is_det_geom = (not spec.use_anatomy) and (not spec.use_execution)
    is_det_all = is_det_geom and (not spec.use_target)

    if is_det_all:
        n_scenarios = 1
        budget_note = "M000 deterministic baseline: 1 nominal scenario per candidate."
    elif is_det_geom and spec.use_target:
        n_scenarios = opt_pool.n_samples
        budget_note = (
            "M010 deterministic geometry (1 geometry eval/candidate) + stochastic T "
            f"target evaluation ({opt_pool.n_samples} CRN draws/candidate)."
        )
    else:
        n_scenarios = opt_pool.n_samples
        budget_note = f"Stochastic CRN optimization with {opt_pool.n_samples} paired draws/candidate."

    req_prob = 1.0 if is_det_geom else rules.required_feasibility_prob
    summaries: List[CandidateOptimizationSummary] = []
    geom_evals = 0
    target_evals = 0

    for cand in grid.candidates:
        if is_det_geom:
            t_lps, t_scap = _realize_implant_pose(
                cand, opt_pool.nominal_frame, opt_pool.nominal_anatomy, opt_pool.nominal_execution
            )
            det_feas = _planner_scenario_feasible(assembly, t_scap, opt_pool.nominal_anatomy, rules)
            geom_evals += 1
            feas_rate = 1.0 if det_feas else 0.0

            losses: List[float] = []
            for k in range(n_scenarios):
                trial = opt_pool.resolve_trial(k, use_anatomy=False, use_target=spec.use_target, use_execution=False)
                losses.append(_target_alignment_loss(t_lps, t_scap, trial.anatomy.frame, trial.target))
                target_evals += 1
        else:
            feas_count = 0
            losses = []
            for k in range(n_scenarios):
                trial = opt_pool.resolve_trial(
                    k,
                    use_anatomy=spec.use_anatomy,
                    use_target=spec.use_target,
                    use_execution=spec.use_execution,
                )
                t_lps, t_scap = _realize_implant_pose(
                    cand, opt_pool.nominal_frame, trial.anatomy, trial.execution
                )
                if _planner_scenario_feasible(assembly, t_scap, trial.anatomy, rules):
                    feas_count += 1
                geom_evals += 1
                losses.append(_target_alignment_loss(t_lps, t_scap, trial.anatomy.frame, trial.target))
                target_evals += 1
            feas_rate = feas_count / n_scenarios

        mean_loss = sum(losses) / len(losses)
        sorted_desc = sorted(losses, reverse=True)
        tail_count = max(1, int(math.ceil(rules.cvar_tail_fraction * len(sorted_desc))))
        cvar_loss = sum(sorted_desc[:tail_count]) / tail_count
        score = mean_loss + rules.cvar_weight * cvar_loss
        certified = feas_rate >= req_prob - 1e-12
        summaries.append(
            CandidateOptimizationSummary(
                candidate_index=cand.candidate_index,
                planner_feasibility_rate=feas_rate,
                planner_certified_feasible=certified,
                expected_target_loss=mean_loss,
                cvar_target_loss=cvar_loss,
                objective_score=score,
            )
        )

    feasible_summaries = [s for s in summaries if s.planner_certified_feasible]
    if feasible_summaries:
        best_summary = min(feasible_summaries, key=lambda s: (s.objective_score, s.candidate_index))
        selected_feasible = True
    else:
        # Fail-closed fallback: highest feasibility rate, then lowest loss; flagged infeasible.
        best_summary = min(summaries, key=lambda s: (-s.planner_feasibility_rate, s.objective_score, s.candidate_index))
        selected_feasible = False

    budget = ModelBudgetRecord(
        model_id=spec.model_id,
        candidate_count=n_cand,
        opt_scenarios_per_candidate=n_scenarios,
        geometry_evaluations_opt=geom_evals,
        target_evaluations_opt=target_evals,
        heldout_scenarios_evaluated=0,
        budget_note=budget_note,
    )
    return ModelOptimizationResult(
        spec=spec,
        selected_candidate=grid.candidates[best_summary.candidate_index],
        selected_pose_planner_feasible=selected_feasible,
        candidate_summaries=tuple(summaries),
        budget=budget,
    )


# ---------------------------------------------------------------------------
# PART D — Independent Misspecified Synthetic Reference Evaluator
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IndependentVaultModelSpec:
    """
    Separately parameterized misspecified synthetic bone vault model.

    Distinct from SyntheticGlenoidVault:
    - Uses quadratic medial taper + mid-neck waist pinching sin(pi * u).
    - Uses super-ellipse cross-section exponent p != 2 (default 2.25).
    - Adds systematic dorsal/superior neck sweep and cortical thickness bias.
    - Uses an independent high-resolution quadrature grid (ref_n_axial x ref_n_angular).
    """

    vault_depth_bias_mm: float = -1.0
    vault_depth_scale: float = 0.96
    entry_radius_bias_mm: float = -0.35
    waist_pinch_fraction: float = 0.14
    quad_taper_ap: float = 0.12
    quad_taper_si: float = 0.10
    superellipse_exponent: float = 2.25
    neck_curvature_ant_mm: float = -0.5
    neck_curvature_sup_mm: float = 0.25
    ref_n_axial: int = 25
    ref_n_angular: int = 32
    misspec_severity: float = 1.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "vault_depth_bias_mm", _finite_float(self.vault_depth_bias_mm, "vault_depth_bias_mm"))
        scale = _finite_float(self.vault_depth_scale, "vault_depth_scale")
        if scale <= 0.0:
            raise FactorialValidationError("vault_depth_scale must be > 0.")
        object.__setattr__(self, "vault_depth_scale", scale)
        object.__setattr__(self, "entry_radius_bias_mm", _finite_float(self.entry_radius_bias_mm, "entry_radius_bias_mm"))
        waist = _finite_float(self.waist_pinch_fraction, "waist_pinch_fraction")
        if not (0.0 <= waist < 0.7):
            raise FactorialValidationError("waist_pinch_fraction must lie in [0.0, 0.7).")
        object.__setattr__(self, "waist_pinch_fraction", waist)
        object.__setattr__(self, "quad_taper_ap", _nonnegative_float(self.quad_taper_ap, "quad_taper_ap"))
        object.__setattr__(self, "quad_taper_si", _nonnegative_float(self.quad_taper_si, "quad_taper_si"))
        exp_p = _finite_float(self.superellipse_exponent, "superellipse_exponent")
        if exp_p < 1.5:
            raise FactorialValidationError("superellipse_exponent must be >= 1.5.")
        object.__setattr__(self, "superellipse_exponent", exp_p)
        object.__setattr__(self, "neck_curvature_ant_mm", _finite_float(self.neck_curvature_ant_mm, "neck_curvature_ant_mm"))
        object.__setattr__(self, "neck_curvature_sup_mm", _finite_float(self.neck_curvature_sup_mm, "neck_curvature_sup_mm"))
        if isinstance(self.ref_n_axial, bool) or not isinstance(self.ref_n_axial, int) or self.ref_n_axial < 4:
            raise FactorialValidationError("ref_n_axial must be an integer >= 4.")
        if isinstance(self.ref_n_angular, bool) or not isinstance(self.ref_n_angular, int) or self.ref_n_angular < 8:
            raise FactorialValidationError("ref_n_angular must be an integer >= 8.")
        object.__setattr__(self, "misspec_severity", _nonnegative_float(self.misspec_severity, "misspec_severity"))

    def scaled(self, severity: float) -> "IndependentVaultModelSpec":
        sev = _nonnegative_float(severity, "severity")
        return IndependentVaultModelSpec(
            vault_depth_bias_mm=self.vault_depth_bias_mm,
            vault_depth_scale=1.0 + sev * (self.vault_depth_scale - 1.0),
            entry_radius_bias_mm=self.entry_radius_bias_mm,
            waist_pinch_fraction=self.waist_pinch_fraction,
            quad_taper_ap=self.quad_taper_ap,
            quad_taper_si=self.quad_taper_si,
            superellipse_exponent=2.0 + sev * (self.superellipse_exponent - 2.0),
            neck_curvature_ant_mm=self.neck_curvature_ant_mm,
            neck_curvature_sup_mm=self.neck_curvature_sup_mm,
            ref_n_axial=self.ref_n_axial,
            ref_n_angular=self.ref_n_angular,
            misspec_severity=sev,
        )


@dataclass(frozen=True)
class ReferenceComponentOutcome:
    component_id: str
    kind: HardwareKind
    radial_status: RadialClearanceStatus
    radial_margin_mm: Optional[float]
    radial_feasible: Optional[bool]
    depth_margin_mm: float
    depth_feasible: bool
    component_feasible: bool


class IndependentSyntheticEvaluator:
    """
    Independent synthetic evaluator with distinct bone geometry and higher-resolution solid sampling.
    Never calls evaluate_hardware_clearance or _signed_distance_to_ellipse_mm.
    """

    def __init__(self, spec: Optional[IndependentVaultModelSpec] = None) -> None:
        self.spec = spec if spec is not None else IndependentVaultModelSpec()
        self.sampling = SolidSamplingConfig(
            n_axial=self.spec.ref_n_axial,
            n_angular=self.spec.ref_n_angular,
            radial_fractions=(0.0, 0.5, 0.85, 1.0),
        )

    def _reference_depth_and_radial_margin(
        self,
        p_scap: Vec3,
        planner_vault: SyntheticGlenoidVault,
        anterior_sign: float,
    ) -> Tuple[float, float, float]:
        """
        Compute (depth_d_mm, true_vault_depth_mm, superellipse_radial_margin_mm)
        independently of planner's linear-taper ellipse solver.
        """
        sev = self.spec.misspec_severity
        true_depth = max(
            1.0,
            planner_vault.vault_depth_mm * self.spec.vault_depth_scale + sev * self.spec.vault_depth_bias_mm,
        )
        d = -p_scap[0]
        u = min(max(d / true_depth, 0.0), 1.0)

        pinch = 1.0 - sev * self.spec.waist_pinch_fraction * math.sin(math.pi * u)
        rad_bias = sev * self.spec.entry_radius_bias_mm

        r_ap = max(
            0.5,
            (planner_vault.entry_radius_ap_mm + rad_bias)
            * (1.0 - planner_vault.taper_ap * u - sev * self.spec.quad_taper_ap * (u * u))
            * pinch,
        )
        r_si = max(
            0.5,
            (planner_vault.entry_radius_si_mm + rad_bias)
            * (1.0 - planner_vault.taper_si * u - sev * self.spec.quad_taper_si * (u * u))
            * pinch,
        )

        c_ant = (
            planner_vault.center_anterior_mm
            + planner_vault.center_anterior_slope * min(max(d, 0.0), true_depth)
            + sev * self.spec.neck_curvature_ant_mm * (u * (1.0 - u) * 4.0)
        )
        c_sup = (
            planner_vault.center_superior_mm
            + planner_vault.center_superior_slope * min(max(d, 0.0), true_depth)
            + sev * self.spec.neck_curvature_sup_mm * (u * (1.0 - u) * 4.0)
        )
        dy = abs(p_scap[1] - anterior_sign * c_ant)
        dz = abs(p_scap[2] - c_sup)

        p_exp = self.spec.superellipse_exponent
        norm_field = ((dy / r_ap) ** p_exp + (dz / r_si) ** p_exp) ** (1.0 / p_exp)
        radial_margin_mm = (1.0 - norm_field) * min(r_ap, r_si)
        return d, true_depth, radial_margin_mm

    def evaluate_component(
        self,
        comp: CylindricalHardwareSpec,
        t_real_scap_from_implant: SE3Transform,
        planner_vault: SyntheticGlenoidVault,
        realized_frame: ScapularFrame,
    ) -> ReferenceComponentOutcome:
        local_pts, _ = sample_cylinder_solid_local(comp, config=self.sampling)
        min_depth_margin = math.inf
        min_entry_axial = math.inf
        radial_margins: List[float] = []

        for p_local in local_pts:
            p_scap = t_real_scap_from_implant.transform_point(p_local)
            d, true_depth, radial_margin = self._reference_depth_and_radial_margin(
                p_scap, planner_vault, realized_frame.anterior_sign
            )
            depth_margin = true_depth - d
            if depth_margin < min_depth_margin:
                min_depth_margin = depth_margin
            if d < min_entry_axial:
                min_entry_axial = d

            # Same physical clinical rule: radial-only entry exemption for screws; depth always applies.
            if not (comp.kind == HardwareKind.screw and d <= comp.entry_exemption_depth_mm):
                radial_margins.append(radial_margin)

        depth_feasible = (min_depth_margin >= 0.0) and (min_entry_axial >= 0.0)
        if not radial_margins:
            return ReferenceComponentOutcome(
                component_id=comp.component_id,
                kind=comp.kind,
                radial_status=RadialClearanceStatus.not_applicable_all_exempt,
                radial_margin_mm=None,
                radial_feasible=None,
                depth_margin_mm=min_depth_margin,
                depth_feasible=depth_feasible,
                component_feasible=depth_feasible,
            )
        min_radial = min(radial_margins)
        radial_feasible = min_radial >= 0.0
        return ReferenceComponentOutcome(
            component_id=comp.component_id,
            kind=comp.kind,
            radial_status=RadialClearanceStatus.evaluated,
            radial_margin_mm=min_radial,
            radial_feasible=radial_feasible,
            depth_margin_mm=min_depth_margin,
            depth_feasible=depth_feasible,
            component_feasible=depth_feasible and radial_feasible,
        )

    def evaluate_assembly(
        self,
        assembly: ImplantHardwareAssembly,
        t_real_scap_from_implant: SE3Transform,
        planner_vault: SyntheticGlenoidVault,
        realized_frame: ScapularFrame,
    ) -> Tuple[bool, Tuple[ReferenceComponentOutcome, ...]]:
        outcomes = tuple(
            self.evaluate_component(c, t_real_scap_from_implant, planner_vault, realized_frame)
            for c in assembly.components
        )
        return all(o.component_feasible for o in outcomes), outcomes


@dataclass(frozen=True)
class ConstraintFailureBreakdown:
    peg_radial_failure_rate: float
    peg_depth_failure_rate: float
    screw_radial_failure_rate: Optional[float]
    screw_radial_na_scenarios: int
    screw_depth_failure_rate: float
    any_failure_rate: float


@dataclass(frozen=True)
class RobustFeasibleRegionMetrics:
    planner_feasible_indices: Tuple[int, ...]
    reference_robust_feasible_indices: Tuple[int, ...]
    planner_feasible_count: int
    reference_robust_feasible_count: int
    false_feasible_candidate_count: int
    true_positive_candidate_count: int
    jaccard_overlap: float
    grid_false_feasibility_rate: float


@dataclass(frozen=True)
class ModelEvaluationReport:
    model_id: str
    selected_candidate_index: int
    selected_pose_planner_feasible: bool
    selected_pose_true_feasibility: float
    false_feasibility_rate: float
    decision_changed_vs_m000: bool
    translation_delta_vs_m000_mm: float
    rotation_delta_vs_m000_rad: float
    constraint_failures: ConstraintFailureBreakdown
    robust_region: RobustFeasibleRegionMetrics
    budget: ModelBudgetRecord


@dataclass(frozen=True)
class MisspecificationSensitivityPoint:
    severity: float
    model_id: str
    selected_pose_true_feasibility: float
    false_feasibility_rate: float


@dataclass(frozen=True)
class FactorialExperimentReport:
    model_reports: Dict[str, ModelOptimizationResult]
    evaluation_reports: Dict[str, ModelEvaluationReport]
    misspecification_sensitivity: Tuple[MisspecificationSensitivityPoint, ...]
    n_opt_samples: int
    n_eval_samples: int
    reference_disclaimer: str = SYNTHETIC_REFERENCE_DISCLAIMER


def evaluate_factorial_experiment(
    *,
    grid: CandidatePoseGrid,
    assembly: ImplantHardwareAssembly,
    nominal_landmarks: Any,
    nominal_vault: SyntheticGlenoidVault,
    anatomy_spec: AnatomyUncertaintySpec,
    target_spec: TargetPreferenceUncertaintySpec,
    execution_spec: ExecutionUncertaintySpec,
    rules: PlannerRuleConfig = PlannerRuleConfig(),
    reference_spec: IndependentVaultModelSpec = IndependentVaultModelSpec(),
    misspec_sweep_severities: Sequence[float] = (0.0, 0.5, 1.0),
    n_opt_samples: int = 32,
    n_eval_samples: int = 64,
    base_seed: int = 20261129,
) -> FactorialExperimentReport:
    """
    Execute the complete 2^3 factorial suite (M000..M111) with CRN optimization and
    separate held-out independent misspecified synthetic evaluation.
    """
    opt_pool = ATESamplePool(
        nominal_landmarks=nominal_landmarks,
        nominal_vault=nominal_vault,
        anatomy_spec=anatomy_spec,
        target_spec=target_spec,
        execution_spec=execution_spec,
        n_samples=n_opt_samples,
        base_seed=base_seed,
        split="optimization",
    )
    eval_pool = ATESamplePool(
        nominal_landmarks=nominal_landmarks,
        nominal_vault=nominal_vault,
        anatomy_spec=anatomy_spec,
        target_spec=target_spec,
        execution_spec=execution_spec,
        n_samples=n_eval_samples,
        base_seed=base_seed,
        split="held_out_evaluation",
    )

    opt_results: Dict[str, ModelOptimizationResult] = {}
    for spec in ALL_FACTORIAL_MODELS:
        opt_results[spec.model_id] = optimize_factorial_model(spec, grid, assembly, opt_pool, rules)

    m000_cand = opt_results["M000"].selected_candidate
    ref_eval = IndependentSyntheticEvaluator(reference_spec)

    # Precompute reference feasibility matrix across (candidate, held_out_scenario) for robust region
    # (Held-out evaluation ALWAYS reflects realized A and E uncertainty across the true population.)
    cand_ref_feas_rates: List[float] = []
    cand_ref_outcomes: List[List[Tuple[bool, Tuple[ReferenceComponentOutcome, ...]]]] = []
    for cand in grid.candidates:
        scen_outcomes: List[Tuple[bool, Tuple[ReferenceComponentOutcome, ...]]] = []
        feas_hits = 0
        for k in range(eval_pool.n_samples):
            trial = eval_pool.samples[k]
            _, t_scap = _realize_implant_pose(cand, eval_pool.nominal_frame, trial.anatomy, trial.execution)
            all_ok, comps = ref_eval.evaluate_assembly(assembly, t_scap, trial.anatomy.vault, trial.anatomy.frame)
            scen_outcomes.append((all_ok, comps))
            if all_ok:
                feas_hits += 1
        cand_ref_feas_rates.append(feas_hits / eval_pool.n_samples)
        cand_ref_outcomes.append(scen_outcomes)

    ref_robust_indices = tuple(
        c.candidate_index
        for c, rate in zip(grid.candidates, cand_ref_feas_rates)
        if rate >= rules.required_feasibility_prob - 1e-12
    )
    ref_robust_set = set(ref_robust_indices)

    eval_reports: Dict[str, ModelEvaluationReport] = {}
    for mid in MODEL_IDS:
        opt_res = opt_results[mid]
        sel = opt_res.selected_candidate
        sel_outcomes = cand_ref_outcomes[sel.candidate_index]

        true_feas_count = sum(1 for ok, _ in sel_outcomes if ok)
        true_feas_rate = true_feas_count / eval_pool.n_samples

        peg_rad_fail = 0
        peg_dep_fail = 0
        screw_rad_eval_scenarios = 0
        screw_rad_fail = 0
        screw_rad_na_scenarios = 0
        screw_dep_fail = 0
        any_fail = 0

        for ok, comp_outs in sel_outcomes:
            if not ok:
                any_fail += 1
            has_peg_rad_fail = any(
                o.kind == HardwareKind.peg and o.radial_feasible is False for o in comp_outs
            )
            has_peg_dep_fail = any(
                o.kind == HardwareKind.peg and not o.depth_feasible for o in comp_outs
            )
            has_screw_dep_fail = any(
                o.kind == HardwareKind.screw and not o.depth_feasible for o in comp_outs
            )
            screw_evals = [o for o in comp_outs if o.kind == HardwareKind.screw]
            if screw_evals:
                if any(o.radial_feasible is not None for o in screw_evals):
                    screw_rad_eval_scenarios += 1
                    if any(o.radial_feasible is False for o in screw_evals):
                        screw_rad_fail += 1
                else:
                    screw_rad_na_scenarios += 1
            if has_peg_rad_fail:
                peg_rad_fail += 1
            if has_peg_dep_fail:
                peg_dep_fail += 1
            if has_screw_dep_fail:
                screw_dep_fail += 1

        breakdown = ConstraintFailureBreakdown(
            peg_radial_failure_rate=peg_rad_fail / eval_pool.n_samples,
            peg_depth_failure_rate=peg_dep_fail / eval_pool.n_samples,
            screw_radial_failure_rate=(
                (screw_rad_fail / screw_rad_eval_scenarios) if screw_rad_eval_scenarios > 0 else None
            ),
            screw_radial_na_scenarios=screw_rad_na_scenarios,
            screw_depth_failure_rate=screw_dep_fail / eval_pool.n_samples,
            any_failure_rate=any_fail / eval_pool.n_samples,
        )

        planner_feas_indices = tuple(
            s.candidate_index for s in opt_res.candidate_summaries if s.planner_certified_feasible
        )
        planner_set = set(planner_feas_indices)
        false_feasible_cands = planner_set - ref_robust_set
        tp_cands = planner_set & ref_robust_set
        union_cands = planner_set | ref_robust_set
        jaccard = (len(tp_cands) / len(union_cands)) if union_cands else 1.0
        grid_ffr = (len(false_feasible_cands) / len(planner_set)) if planner_set else 0.0

        robust_metrics = RobustFeasibleRegionMetrics(
            planner_feasible_indices=planner_feas_indices,
            reference_robust_feasible_indices=ref_robust_indices,
            planner_feasible_count=len(planner_feas_indices),
            reference_robust_feasible_count=len(ref_robust_indices),
            false_feasible_candidate_count=len(false_feasible_cands),
            true_positive_candidate_count=len(tp_cands),
            jaccard_overlap=jaccard,
            grid_false_feasibility_rate=grid_ffr,
        )

        # False-feasibility rate on the selected pose: probability held-out reference fails
        # when planner certified selected pose feasible (0.0 if planner flagged infeasible).
        sel_ffr = (1.0 - true_feas_rate) if opt_res.selected_pose_planner_feasible else 0.0

        decision_changed = sel.candidate_index != m000_cand.candidate_index
        trans_delta = vec_norm(
            vec_sub(sel.pose_nom_scap_from_implant.translation, m000_cand.pose_nom_scap_from_implant.translation)
        )
        rot_delta = geodesic_distance_so3(
            sel.pose_nom_scap_from_implant.rotation, m000_cand.pose_nom_scap_from_implant.rotation
        )

        updated_budget = ModelBudgetRecord(
            model_id=opt_res.budget.model_id,
            candidate_count=opt_res.budget.candidate_count,
            opt_scenarios_per_candidate=opt_res.budget.opt_scenarios_per_candidate,
            geometry_evaluations_opt=opt_res.budget.geometry_evaluations_opt,
            target_evaluations_opt=opt_res.budget.target_evaluations_opt,
            heldout_scenarios_evaluated=eval_pool.n_samples,
            budget_note=opt_res.budget.budget_note,
        )

        eval_reports[mid] = ModelEvaluationReport(
            model_id=mid,
            selected_candidate_index=sel.candidate_index,
            selected_pose_planner_feasible=opt_res.selected_pose_planner_feasible,
            selected_pose_true_feasibility=true_feas_rate,
            false_feasibility_rate=sel_ffr,
            decision_changed_vs_m000=decision_changed,
            translation_delta_vs_m000_mm=trans_delta,
            rotation_delta_vs_m000_rad=rot_delta,
            constraint_failures=breakdown,
            robust_region=robust_metrics,
            budget=updated_budget,
        )

    # Sensitivity sweep across misspecification severities
    sensitivity_points: List[MisspecificationSensitivityPoint] = []
    for sev in misspec_sweep_severities:
        sev_eval = IndependentSyntheticEvaluator(reference_spec.scaled(float(sev)))
        for mid in MODEL_IDS:
            opt_res = opt_results[mid]
            sel = opt_res.selected_candidate
            hits = 0
            for k in range(eval_pool.n_samples):
                trial = eval_pool.samples[k]
                _, t_scap = _realize_implant_pose(sel, eval_pool.nominal_frame, trial.anatomy, trial.execution)
                ok, _ = sev_eval.evaluate_assembly(assembly, t_scap, trial.anatomy.vault, trial.anatomy.frame)
                if ok:
                    hits += 1
            feas = hits / eval_pool.n_samples
            ffr = (1.0 - feas) if opt_res.selected_pose_planner_feasible else 0.0
            sensitivity_points.append(
                MisspecificationSensitivityPoint(
                    severity=float(sev),
                    model_id=mid,
                    selected_pose_true_feasibility=feas,
                    false_feasibility_rate=ffr,
                )
            )

    return FactorialExperimentReport(
        model_reports=opt_results,
        evaluation_reports=eval_reports,
        misspecification_sensitivity=tuple(sensitivity_points),
        n_opt_samples=n_opt_samples,
        n_eval_samples=n_eval_samples,
    )
