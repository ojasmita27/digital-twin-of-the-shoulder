"""
Uncertainty modeling and decoupled deterministic random streams for ShoulderTwin A/T/E research.

Implements independent sampling for the three research factors:
- A (Anatomy uncertainty): 3x3 PSD landmark covariance perturbations in LPS mm +
  morphological glenoid vault/surface uncertainty (radial wall & depth shifts).
- T (Target preference uncertainty): uncertainty over clinician target biomechanical
  preferences (preferred version/inclination/seating & soft objective weights).
  T strictly represents preference uncertainty in the objective, NEVER pose noise
  and NEVER relaxes hard peg/screw containment safety constraints.
- E (Execution uncertainty): 6x6 PSD se(3) tangent-space pose perturbations
  mapped via exp_se3 into SE(3).

Random Number Stream Discipline:
- Independent SHA-256-derived seeds per (base_seed, split, factor in {"A", "T", "E"}).
- Guarantees Common Random Numbers (CRN) sample equality across M000..M111 and
  strict separation between optimization and held-out evaluation splits.

Pure Python float64 stdlib. No clinical API, DB, or React dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import random
from typing import Any, Literal, Optional, Sequence, Tuple

from .geometry import (
    AnatomicalSide,
    GeometryValidationError,
    ScapularFrame,
    ScapularLandmarks,
    SyntheticGlenoidVault,
)
from .se3 import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    SE3Transform,
    SE3ValidationError,
    Vec3,
    exp_se3,
    symmetric_matrix_sqrt,
    validate_covariance_matrix,
    vec_add,
)

Mat3Cov = Tuple[Tuple[float, float, float], Tuple[float, float, float], Tuple[float, float, float]]
Mat6Cov = Tuple[
    Tuple[float, float, float, float, float, float],
    Tuple[float, float, float, float, float, float],
    Tuple[float, float, float, float, float, float],
    Tuple[float, float, float, float, float, float],
    Tuple[float, float, float, float, float, float],
    Tuple[float, float, float, float, float, float],
]

VALID_SPLITS = ("optimization", "held_out_evaluation")
VALID_FACTORS = ("A", "T", "E")


class UncertaintyValidationError(ValueError):
    """Raised when uncertainty distributions, covariances, or RNG seeds are invalid."""


def _finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise UncertaintyValidationError(f"{name} must be a real number, not bool.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise UncertaintyValidationError(f"{name} must be a real number.") from exc
    if not math.isfinite(num):
        raise UncertaintyValidationError(f"{name} must be finite (got {value!r}).")
    return num


def _nonnegative_float(value: Any, name: str) -> float:
    num = _finite_float(value, name)
    if num < 0.0:
        raise UncertaintyValidationError(f"{name} must be non-negative (got {num}).")
    return num


def _positive_float(value: Any, name: str) -> float:
    num = _finite_float(value, name)
    if num <= 0.0:
        raise UncertaintyValidationError(f"{name} must be strictly positive (got {num}).")
    return num


def _validate_int_seed(seed: Any, name: str = "base_seed") -> int:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise UncertaintyValidationError(f"{name} must be an integer, not {type(seed).__name__}.")
    return seed


def _zero_cov(dim: int) -> Tuple[Tuple[float, ...], ...]:
    row = (0.0,) * dim
    return tuple(row for _ in range(dim))


def _diag_cov(variances: Sequence[float], dim: int, name: str) -> Tuple[Tuple[float, ...], ...]:
    vals = [_nonnegative_float(v, f"{name}[{i}]") for i, v in enumerate(variances)]
    if len(vals) != dim:
        raise UncertaintyValidationError(f"{name} must have length {dim}.")
    return tuple(
        tuple(vals[r] if r == c else 0.0 for c in range(dim))
        for r in range(dim)
    )


def _sample_multivariate_normal(
    rng: random.Random,
    sqrt_cov: Tuple[Tuple[float, ...], ...],
    dim: int,
) -> Tuple[float, ...]:
    z = [rng.gauss(0.0, 1.0) for _ in range(dim)]
    return tuple(sum(sqrt_cov[r][c] * z[c] for c in range(dim)) for r in range(dim))


def derive_stream_seed(base_seed: int, split: str, factor: str) -> int:
    """Derive a reproducible 256-bit integer seed isolated by (base_seed, split, factor)."""
    seed_int = _validate_int_seed(base_seed, "base_seed")
    if split not in VALID_SPLITS:
        raise UncertaintyValidationError(f"split must be one of {VALID_SPLITS}, got {split!r}.")
    if factor not in VALID_FACTORS:
        raise UncertaintyValidationError(f"factor must be one of {VALID_FACTORS}, got {factor!r}.")
    payload = f"shouldertwin-round10-ate:{seed_int}:{split}:{factor}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(payload).digest(), byteorder="big")


class ATERandomStreams:
    """Independent deterministic PRNG streams for factors A, T, and E within one split."""

    def __init__(self, base_seed: int, split: str = "optimization") -> None:
        self.base_seed = _validate_int_seed(base_seed, "base_seed")
        if split not in VALID_SPLITS:
            raise UncertaintyValidationError(f"split must be one of {VALID_SPLITS}, got {split!r}.")
        self.split = split
        self.seed_anatomy = derive_stream_seed(self.base_seed, split, "A")
        self.seed_target = derive_stream_seed(self.base_seed, split, "T")
        self.seed_execution = derive_stream_seed(self.base_seed, split, "E")
        self.rng_anatomy = random.Random(self.seed_anatomy)
        self.rng_target = random.Random(self.seed_target)
        self.rng_execution = random.Random(self.seed_execution)


@dataclass(frozen=True)
class LandmarkUncertaintySpec:
    """3x3 PSD LPS landmark localization covariances (mm^2) for Anatomy factor A."""

    glenoid_center_cov_mm2: Mat3Cov = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    glenoid_superior_cov_mm2: Mat3Cov = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    glenoid_inferior_cov_mm2: Mat3Cov = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    trigonum_scapulae_cov_mm2: Mat3Cov = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    inferior_angle_cov_mm2: Mat3Cov = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    max_frame_retries: int = 32

    def __post_init__(self) -> None:
        if isinstance(self.max_frame_retries, bool) or not isinstance(self.max_frame_retries, int) or self.max_frame_retries < 1:
            raise UncertaintyValidationError("max_frame_retries must be an integer >= 1.")
        try:
            for field_name in (
                "glenoid_center_cov_mm2",
                "glenoid_superior_cov_mm2",
                "glenoid_inferior_cov_mm2",
                "trigonum_scapulae_cov_mm2",
                "inferior_angle_cov_mm2",
            ):
                validated = validate_covariance_matrix(getattr(self, field_name), dim=3, name=field_name)
                object.__setattr__(self, field_name, validated)
        except SE3ValidationError as exc:
            raise UncertaintyValidationError(str(exc)) from exc

    @classmethod
    def isotropic(
        cls,
        *,
        glenoid_center_std_mm: float = 0.0,
        glenoid_pole_std_mm: float = 0.0,
        trigonum_std_mm: float = 0.0,
        inferior_angle_std_mm: float = 0.0,
    ) -> "LandmarkUncertaintySpec":
        gc_v = _nonnegative_float(glenoid_center_std_mm, "glenoid_center_std_mm") ** 2
        gp_v = _nonnegative_float(glenoid_pole_std_mm, "glenoid_pole_std_mm") ** 2
        ts_v = _nonnegative_float(trigonum_std_mm, "trigonum_std_mm") ** 2
        ia_v = _nonnegative_float(inferior_angle_std_mm, "inferior_angle_std_mm") ** 2
        return cls(
            glenoid_center_cov_mm2=_diag_cov((gc_v, gc_v, gc_v), 3, "glenoid_center_cov_mm2"),  # type: ignore[arg-type]
            glenoid_superior_cov_mm2=_diag_cov((gp_v, gp_v, gp_v), 3, "glenoid_superior_cov_mm2"),  # type: ignore[arg-type]
            glenoid_inferior_cov_mm2=_diag_cov((gp_v, gp_v, gp_v), 3, "glenoid_inferior_cov_mm2"),  # type: ignore[arg-type]
            trigonum_scapulae_cov_mm2=_diag_cov((ts_v, ts_v, ts_v), 3, "trigonum_scapulae_cov_mm2"),  # type: ignore[arg-type]
            inferior_angle_cov_mm2=_diag_cov((ia_v, ia_v, ia_v), 3, "inferior_angle_cov_mm2"),  # type: ignore[arg-type]
        )


@dataclass(frozen=True)
class SurfaceUncertaintySpec:
    """
    Morphological cortical surface and vault depth uncertainty abstraction (mm).
    Models segmentation/osteophyte/bone-contour variability on SyntheticGlenoidVault.
    """

    surface_radial_std_mm: float = 0.0
    surface_radial_bias_mm: float = 0.0
    vault_depth_std_mm: float = 0.0
    vault_depth_bias_mm: float = 0.0
    center_anterior_slope_std: float = 0.0
    center_superior_slope_std: float = 0.0
    min_positive_radius_mm: float = 1.0
    min_positive_depth_mm: float = 1.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "surface_radial_std_mm", _nonnegative_float(self.surface_radial_std_mm, "surface_radial_std_mm"))
        object.__setattr__(self, "surface_radial_bias_mm", _finite_float(self.surface_radial_bias_mm, "surface_radial_bias_mm"))
        object.__setattr__(self, "vault_depth_std_mm", _nonnegative_float(self.vault_depth_std_mm, "vault_depth_std_mm"))
        object.__setattr__(self, "vault_depth_bias_mm", _finite_float(self.vault_depth_bias_mm, "vault_depth_bias_mm"))
        object.__setattr__(
            self, "center_anterior_slope_std", _nonnegative_float(self.center_anterior_slope_std, "center_anterior_slope_std")
        )
        object.__setattr__(
            self, "center_superior_slope_std", _nonnegative_float(self.center_superior_slope_std, "center_superior_slope_std")
        )
        object.__setattr__(self, "min_positive_radius_mm", _positive_float(self.min_positive_radius_mm, "min_positive_radius_mm"))
        object.__setattr__(self, "min_positive_depth_mm", _positive_float(self.min_positive_depth_mm, "min_positive_depth_mm"))


@dataclass(frozen=True)
class AnatomyUncertaintySpec:
    """Combined Anatomy factor (A): landmark covariance + surface/vault uncertainty."""

    landmarks: LandmarkUncertaintySpec = LandmarkUncertaintySpec()
    surface: SurfaceUncertaintySpec = SurfaceUncertaintySpec()

    def __post_init__(self) -> None:
        if not isinstance(self.landmarks, LandmarkUncertaintySpec):
            raise UncertaintyValidationError("landmarks must be a LandmarkUncertaintySpec instance.")
        if not isinstance(self.surface, SurfaceUncertaintySpec):
            raise UncertaintyValidationError("surface must be a SurfaceUncertaintySpec instance.")


@dataclass(frozen=True)
class AnatomySample:
    """Single anatomical realization in DICOM LPS mm and scapular vault geometry."""

    landmarks: ScapularLandmarks
    frame: ScapularFrame
    vault: SyntheticGlenoidVault
    surface_radial_delta_mm: float
    vault_depth_delta_mm: float
    boundary_clamped: bool


@dataclass(frozen=True)
class TargetPreferenceNominal:
    """
    Nominal biomechanical target preference (soft optimization objective only).
    Does NOT alter hard peg/screw containment safety constraints.
    """

    preferred_version_rad: float = 0.0
    preferred_inclination_rad: float = 0.0
    preferred_seating_offset_mm: float = 0.0
    weight_version: float = 1.0
    weight_inclination: float = 1.0
    weight_seating: float = 0.25
    retroversion_penalty_multiplier: float = 1.0
    superior_tilt_penalty_multiplier: float = 1.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "preferred_version_rad", _finite_float(self.preferred_version_rad, "preferred_version_rad"))
        object.__setattr__(
            self, "preferred_inclination_rad", _finite_float(self.preferred_inclination_rad, "preferred_inclination_rad")
        )
        object.__setattr__(
            self,
            "preferred_seating_offset_mm",
            _finite_float(self.preferred_seating_offset_mm, "preferred_seating_offset_mm"),
        )
        object.__setattr__(self, "weight_version", _positive_float(self.weight_version, "weight_version"))
        object.__setattr__(self, "weight_inclination", _positive_float(self.weight_inclination, "weight_inclination"))
        object.__setattr__(self, "weight_seating", _positive_float(self.weight_seating, "weight_seating"))
        rm = _finite_float(self.retroversion_penalty_multiplier, "retroversion_penalty_multiplier")
        sm = _finite_float(self.superior_tilt_penalty_multiplier, "superior_tilt_penalty_multiplier")
        if rm < 1.0:
            raise UncertaintyValidationError("retroversion_penalty_multiplier must be >= 1.0.")
        if sm < 1.0:
            raise UncertaintyValidationError("superior_tilt_penalty_multiplier must be >= 1.0.")
        object.__setattr__(self, "retroversion_penalty_multiplier", rm)
        object.__setattr__(self, "superior_tilt_penalty_multiplier", sm)


@dataclass(frozen=True)
class TargetPreferenceUncertaintySpec:
    """
    Uncertainty distribution over clinician target biomechanical preferences (factor T).
    preference_cov_3x3 orders [preferred_version_rad, preferred_inclination_rad, preferred_seating_offset_mm].
    """

    nominal: TargetPreferenceNominal = TargetPreferenceNominal()
    preference_cov_3x3: Mat3Cov = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    weight_log_std: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.nominal, TargetPreferenceNominal):
            raise UncertaintyValidationError("nominal must be a TargetPreferenceNominal instance.")
        try:
            cov = validate_covariance_matrix(self.preference_cov_3x3, dim=3, name="preference_cov_3x3")
        except SE3ValidationError as exc:
            raise UncertaintyValidationError(str(exc)) from exc
        object.__setattr__(self, "preference_cov_3x3", cov)
        object.__setattr__(self, "weight_log_std", _nonnegative_float(self.weight_log_std, "weight_log_std"))

    @classmethod
    def from_std_devs(
        cls,
        *,
        nominal: Optional[TargetPreferenceNominal] = None,
        version_std_rad: float = 0.0,
        inclination_std_rad: float = 0.0,
        seating_std_mm: float = 0.0,
        weight_log_std: float = 0.0,
    ) -> "TargetPreferenceUncertaintySpec":
        v_var = _nonnegative_float(version_std_rad, "version_std_rad") ** 2
        i_var = _nonnegative_float(inclination_std_rad, "inclination_std_rad") ** 2
        s_var = _nonnegative_float(seating_std_mm, "seating_std_mm") ** 2
        return cls(
            nominal=nominal if nominal is not None else TargetPreferenceNominal(),
            preference_cov_3x3=_diag_cov((v_var, i_var, s_var), 3, "preference_cov_3x3"),  # type: ignore[arg-type]
            weight_log_std=weight_log_std,
        )


@dataclass(frozen=True)
class TargetPreferenceSample:
    """Realized clinician target preference (soft objective only)."""

    preferred_version_rad: float
    preferred_inclination_rad: float
    preferred_seating_offset_mm: float
    weight_version: float
    weight_inclination: float
    weight_seating: float
    retroversion_penalty_multiplier: float
    superior_tilt_penalty_multiplier: float

    @classmethod
    def from_nominal(cls, nominal: TargetPreferenceNominal) -> "TargetPreferenceSample":
        return cls(
            preferred_version_rad=nominal.preferred_version_rad,
            preferred_inclination_rad=nominal.preferred_inclination_rad,
            preferred_seating_offset_mm=nominal.preferred_seating_offset_mm,
            weight_version=nominal.weight_version,
            weight_inclination=nominal.weight_inclination,
            weight_seating=nominal.weight_seating,
            retroversion_penalty_multiplier=nominal.retroversion_penalty_multiplier,
            superior_tilt_penalty_multiplier=nominal.superior_tilt_penalty_multiplier,
        )


@dataclass(frozen=True)
class ExecutionUncertaintySpec:
    """
    Execution SE(3) pose perturbation distribution (factor E).
    se3_tangent_cov is a 6x6 PSD covariance in [omega_x_rad, omega_y_rad, omega_z_rad, rho_x_mm, rho_y_mm, rho_z_mm].
    perturbation_mode='body_right' applies T_exec = T_plan @ exp_se3(xi).
    """

    se3_tangent_cov: Mat6Cov = (
        (0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        (0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        (0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        (0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        (0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        (0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    )
    perturbation_mode: Literal["body_right", "scap_left"] = "body_right"

    def __post_init__(self) -> None:
        if self.perturbation_mode not in ("body_right", "scap_left"):
            raise UncertaintyValidationError(
                f"perturbation_mode must be 'body_right' or 'scap_left', got {self.perturbation_mode!r}."
            )
        try:
            cov = validate_covariance_matrix(self.se3_tangent_cov, dim=6, name="se3_tangent_cov")
        except SE3ValidationError as exc:
            raise UncertaintyValidationError(str(exc)) from exc
        object.__setattr__(self, "se3_tangent_cov", cov)

    @classmethod
    def from_std_devs(
        cls,
        *,
        rot_std_rad: Sequence[float] = (0.0, 0.0, 0.0),
        trans_std_mm: Sequence[float] = (0.0, 0.0, 0.0),
        perturbation_mode: Literal["body_right", "scap_left"] = "body_right",
    ) -> "ExecutionUncertaintySpec":
        r_vals = [_nonnegative_float(v, f"rot_std_rad[{i}]") ** 2 for i, v in enumerate(rot_std_rad)]
        t_vals = [_nonnegative_float(v, f"trans_std_mm[{i}]") ** 2 for i, v in enumerate(trans_std_mm)]
        if len(r_vals) != 3 or len(t_vals) != 3:
            raise UncertaintyValidationError("rot_std_rad and trans_std_mm must each have length 3.")
        cov = _diag_cov(r_vals + t_vals, 6, "se3_tangent_cov")
        return cls(se3_tangent_cov=cov, perturbation_mode=perturbation_mode)  # type: ignore[arg-type]


@dataclass(frozen=True)
class ExecutionSample:
    """Realized SE(3) execution perturbation."""

    twist_6: Tuple[float, float, float, float, float, float]
    delta_se3: SE3Transform
    perturbation_mode: Literal["body_right", "scap_left"]

    @classmethod
    def identity(cls, perturbation_mode: Literal["body_right", "scap_left"] = "body_right") -> "ExecutionSample":
        return cls(
            twist_6=(0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
            delta_se3=SE3Transform.identity(unit_verified=True),
            perturbation_mode=perturbation_mode,
        )

    def apply_to_pose(self, planned_pose: SE3Transform) -> SE3Transform:
        planned_pose.require_verified_mm()
        if self.perturbation_mode == "body_right":
            return planned_pose.compose(self.delta_se3)
        return self.delta_se3.compose(planned_pose)


@dataclass(frozen=True)
class ATETrialSample:
    """Paired (A, T, E) sample at index k from independent RNG streams."""

    index: int
    anatomy: AnatomySample
    target: TargetPreferenceSample
    execution: ExecutionSample


class ATESamplePool:
    """
    Pre-drawn, Common-Random-Number (CRN) sample pool for a single split.
    Guarantees:
    - Any model using factor X receives identical X samples at every index k.
    - Optimization and held-out evaluation splits have distinct non-overlapping seeds.
    """

    def __init__(
        self,
        *,
        nominal_landmarks: ScapularLandmarks,
        nominal_vault: SyntheticGlenoidVault,
        anatomy_spec: AnatomyUncertaintySpec,
        target_spec: TargetPreferenceUncertaintySpec,
        execution_spec: ExecutionUncertaintySpec,
        n_samples: int,
        base_seed: int,
        split: str,
    ) -> None:
        if not isinstance(nominal_landmarks, ScapularLandmarks):
            raise UncertaintyValidationError("nominal_landmarks must be a ScapularLandmarks instance.")
        if not isinstance(nominal_vault, SyntheticGlenoidVault):
            raise UncertaintyValidationError("nominal_vault must be a SyntheticGlenoidVault instance.")
        if not isinstance(anatomy_spec, AnatomyUncertaintySpec):
            raise UncertaintyValidationError("anatomy_spec must be an AnatomyUncertaintySpec instance.")
        if not isinstance(target_spec, TargetPreferenceUncertaintySpec):
            raise UncertaintyValidationError("target_spec must be a TargetPreferenceUncertaintySpec instance.")
        if not isinstance(execution_spec, ExecutionUncertaintySpec):
            raise UncertaintyValidationError("execution_spec must be an ExecutionUncertaintySpec instance.")
        if isinstance(n_samples, bool) or not isinstance(n_samples, int) or n_samples < 1:
            raise UncertaintyValidationError("n_samples must be an integer >= 1.")

        self.nominal_landmarks = nominal_landmarks
        self.nominal_frame = ScapularFrame.from_landmarks(nominal_landmarks)
        self.nominal_vault = nominal_vault
        self.nominal_anatomy = AnatomySample(
            landmarks=nominal_landmarks,
            frame=self.nominal_frame,
            vault=nominal_vault,
            surface_radial_delta_mm=0.0,
            vault_depth_delta_mm=0.0,
            boundary_clamped=False,
        )
        self.nominal_target = TargetPreferenceSample.from_nominal(target_spec.nominal)
        self.nominal_execution = ExecutionSample.identity(execution_spec.perturbation_mode)

        self.anatomy_spec = anatomy_spec
        self.target_spec = target_spec
        self.execution_spec = execution_spec
        self.n_samples = n_samples
        self.base_seed = _validate_int_seed(base_seed, "base_seed")
        self.split = split

        streams = ATERandomStreams(base_seed=self.base_seed, split=split)
        self.streams = streams

        # Precompute matrix square roots once per pool
        lm_spec = anatomy_spec.landmarks
        sqrt_gc = symmetric_matrix_sqrt(lm_spec.glenoid_center_cov_mm2, 3, name="glenoid_center_cov_mm2")
        sqrt_gs = symmetric_matrix_sqrt(lm_spec.glenoid_superior_cov_mm2, 3, name="glenoid_superior_cov_mm2")
        sqrt_gi = symmetric_matrix_sqrt(lm_spec.glenoid_inferior_cov_mm2, 3, name="glenoid_inferior_cov_mm2")
        sqrt_ts = symmetric_matrix_sqrt(lm_spec.trigonum_scapulae_cov_mm2, 3, name="trigonum_scapulae_cov_mm2")
        sqrt_ia = symmetric_matrix_sqrt(lm_spec.inferior_angle_cov_mm2, 3, name="inferior_angle_cov_mm2")
        sqrt_target = symmetric_matrix_sqrt(target_spec.preference_cov_3x3, 3, name="preference_cov_3x3")
        sqrt_exec = symmetric_matrix_sqrt(execution_spec.se3_tangent_cov, 6, name="se3_tangent_cov")

        samples: list[ATETrialSample] = []
        for idx in range(n_samples):
            anatomy_sample = self._draw_anatomy(
                streams.rng_anatomy,
                sqrt_gc,
                sqrt_gs,
                sqrt_gi,
                sqrt_ts,
                sqrt_ia,
            )
            target_sample = self._draw_target(streams.rng_target, sqrt_target)
            exec_sample = self._draw_execution(streams.rng_execution, sqrt_exec)
            samples.append(
                ATETrialSample(
                    index=idx,
                    anatomy=anatomy_sample,
                    target=target_sample,
                    execution=exec_sample,
                )
            )
        self.samples: Tuple[ATETrialSample, ...] = tuple(samples)

    def _draw_anatomy(
        self,
        rng: random.Random,
        sqrt_gc: Tuple[Tuple[float, ...], ...],
        sqrt_gs: Tuple[Tuple[float, ...], ...],
        sqrt_gi: Tuple[Tuple[float, ...], ...],
        sqrt_ts: Tuple[Tuple[float, ...], ...],
        sqrt_ia: Tuple[Tuple[float, ...], ...],
    ) -> AnatomySample:
        lm_spec = self.anatomy_spec.landmarks
        surf_spec = self.anatomy_spec.surface
        nom_lm = self.nominal_landmarks

        perturbed_lm: Optional[ScapularLandmarks] = None
        perturbed_frame: Optional[ScapularFrame] = None
        for _ in range(lm_spec.max_frame_retries):
            d_gc = _sample_multivariate_normal(rng, sqrt_gc, 3)
            d_gs = _sample_multivariate_normal(rng, sqrt_gs, 3)
            d_gi = _sample_multivariate_normal(rng, sqrt_gi, 3)
            d_ts = _sample_multivariate_normal(rng, sqrt_ts, 3)
            d_ia = _sample_multivariate_normal(rng, sqrt_ia, 3) if nom_lm.inferior_angle_mm is not None else None
            try:
                candidate_lm = ScapularLandmarks(
                    side=nom_lm.side,
                    glenoid_center_mm=vec_add(nom_lm.glenoid_center_mm, d_gc),  # type: ignore[arg-type]
                    glenoid_superior_mm=vec_add(nom_lm.glenoid_superior_mm, d_gs),  # type: ignore[arg-type]
                    glenoid_inferior_mm=vec_add(nom_lm.glenoid_inferior_mm, d_gi),  # type: ignore[arg-type]
                    trigonum_scapulae_mm=vec_add(nom_lm.trigonum_scapulae_mm, d_ts),  # type: ignore[arg-type]
                    inferior_angle_mm=(
                        vec_add(nom_lm.inferior_angle_mm, d_ia)  # type: ignore[arg-type]
                        if (nom_lm.inferior_angle_mm is not None and d_ia is not None)
                        else None
                    ),
                    coordinate_system=COORDINATE_SYSTEM,
                    coordinate_unit=LENGTH_UNIT,
                    unit_verified=True,
                    min_sin_angle=nom_lm.min_sin_angle,
                    min_segment_length_mm=nom_lm.min_segment_length_mm,
                )
                candidate_frame = ScapularFrame.from_landmarks(candidate_lm)
                perturbed_lm = candidate_lm
                perturbed_frame = candidate_frame
                break
            except GeometryValidationError:
                continue

        if perturbed_lm is None or perturbed_frame is None:
            raise UncertaintyValidationError(
                f"Failed to sample non-degenerate ScapularLandmarks within {lm_spec.max_frame_retries} retries."
            )

        radial_delta = surf_spec.surface_radial_bias_mm + rng.gauss(0.0, surf_spec.surface_radial_std_mm)
        depth_delta = surf_spec.vault_depth_bias_mm + rng.gauss(0.0, surf_spec.vault_depth_std_mm)
        ant_slope_delta = rng.gauss(0.0, surf_spec.center_anterior_slope_std)
        sup_slope_delta = rng.gauss(0.0, surf_spec.center_superior_slope_std)

        raw_depth = self.nominal_vault.vault_depth_mm + depth_delta
        raw_rap = self.nominal_vault.entry_radius_ap_mm + radial_delta
        raw_rsi = self.nominal_vault.entry_radius_si_mm + radial_delta

        clamped = (
            raw_depth < surf_spec.min_positive_depth_mm
            or raw_rap < surf_spec.min_positive_radius_mm
            or raw_rsi < surf_spec.min_positive_radius_mm
        )
        eff_depth = max(raw_depth, surf_spec.min_positive_depth_mm)
        eff_rap = max(raw_rap, surf_spec.min_positive_radius_mm)
        eff_rsi = max(raw_rsi, surf_spec.min_positive_radius_mm)

        vault = SyntheticGlenoidVault(
            vault_depth_mm=eff_depth,
            entry_radius_ap_mm=eff_rap,
            entry_radius_si_mm=eff_rsi,
            taper_ap=self.nominal_vault.taper_ap,
            taper_si=self.nominal_vault.taper_si,
            center_anterior_mm=self.nominal_vault.center_anterior_mm,
            center_superior_mm=self.nominal_vault.center_superior_mm,
            center_anterior_slope=self.nominal_vault.center_anterior_slope + ant_slope_delta,
            center_superior_slope=self.nominal_vault.center_superior_slope + sup_slope_delta,
            coordinate_unit=LENGTH_UNIT,
            unit_verified=True,
        )
        return AnatomySample(
            landmarks=perturbed_lm,
            frame=perturbed_frame,
            vault=vault,
            surface_radial_delta_mm=eff_rap - self.nominal_vault.entry_radius_ap_mm,
            vault_depth_delta_mm=eff_depth - self.nominal_vault.vault_depth_mm,
            boundary_clamped=clamped,
        )

    def _draw_target(
        self,
        rng: random.Random,
        sqrt_target: Tuple[Tuple[float, ...], ...],
    ) -> TargetPreferenceSample:
        nom = self.target_spec.nominal
        dv, di, ds = _sample_multivariate_normal(rng, sqrt_target, 3)
        w_log = rng.gauss(0.0, self.target_spec.weight_log_std) if self.target_spec.weight_log_std > 0.0 else 0.0
        w_scale = math.exp(w_log)
        return TargetPreferenceSample(
            preferred_version_rad=nom.preferred_version_rad + dv,
            preferred_inclination_rad=nom.preferred_inclination_rad + di,
            preferred_seating_offset_mm=nom.preferred_seating_offset_mm + ds,
            weight_version=nom.weight_version * w_scale,
            weight_inclination=nom.weight_inclination,
            weight_seating=nom.weight_seating,
            retroversion_penalty_multiplier=nom.retroversion_penalty_multiplier,
            superior_tilt_penalty_multiplier=nom.superior_tilt_penalty_multiplier,
        )

    def _draw_execution(
        self,
        rng: random.Random,
        sqrt_exec: Tuple[Tuple[float, ...], ...],
    ) -> ExecutionSample:
        twist = _sample_multivariate_normal(rng, sqrt_exec, 6)
        twist_6: Tuple[float, float, float, float, float, float] = (
            twist[0],
            twist[1],
            twist[2],
            twist[3],
            twist[4],
            twist[5],
        )
        delta = exp_se3(twist_6, unit_verified=True)
        return ExecutionSample(
            twist_6=twist_6,
            delta_se3=delta,
            perturbation_mode=self.execution_spec.perturbation_mode,
        )

    def resolve_trial(
        self,
        index: int,
        *,
        use_anatomy: bool,
        use_target: bool,
        use_execution: bool,
    ) -> ATETrialSample:
        """
        Return CRN-matched trial sample for (use_anatomy, use_target, use_execution).
        Inactive factors deterministically resolve to their exact nominal values while active
        factors receive identical draws across all models at the same index.
        """
        if not isinstance(use_anatomy, bool) or not isinstance(use_target, bool) or not isinstance(use_execution, bool):
            raise UncertaintyValidationError("use_anatomy, use_target, and use_execution must be booleans.")
        base = self.samples[index]
        return ATETrialSample(
            index=index,
            anatomy=base.anatomy if use_anatomy else self.nominal_anatomy,
            target=base.target if use_target else self.nominal_target,
            execution=base.execution if use_execution else self.nominal_execution,
        )
