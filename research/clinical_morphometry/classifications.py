"""
Explicit Walch classification assessment and separation of algorithmic vs.
expert-confirmed classifications.

By default, ShoulderTwin lacks segmented paleoglenoid/neoglenoid facets,
central erosion depth relative to the native joint line, and developmental
dysplasia markers; therefore algorithmic Walch classification returns
MeasurementStatus.NOT_COMPUTABLE with explicit missing_requirements rather
than fabricating a clinical stage from incomplete landmarks or generic meshes.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import List, Optional, Tuple

from .result_types import (
    ExpertWalchAnnotation,
    GlenoidMorphometryResult,
    HumeralSubluxationResult,
    MeasurementStatus,
    MorphometryValidationError,
    WalchClassificationResult,
)


@dataclass(frozen=True)
class GlenoidErosionFeatures:
    """
    Optional CT-slice / morphological annotations needed alongside Friedman version
    and axial subluxation before any algorithmic modified-Walch evaluation could run.
    """

    biconcave_neoglenoid_present: Optional[bool] = None
    central_erosion_depth_mm: Optional[float] = None
    dysplastic_glenoid_morphology: Optional[bool] = None
    joint_space_narrowing_present: Optional[bool] = None

    def __post_init__(self) -> None:
        for flag_name in (
            "biconcave_neoglenoid_present",
            "dysplastic_glenoid_morphology",
            "joint_space_narrowing_present",
        ):
            flag_val = getattr(self, flag_name)
            if flag_val is not None and not isinstance(flag_val, bool):
                raise MorphometryValidationError(f"{flag_name} must be a bool or None.")
        if self.central_erosion_depth_mm is not None:
            if isinstance(self.central_erosion_depth_mm, bool):
                raise MorphometryValidationError("central_erosion_depth_mm must be a real number, not bool.")
            try:
                depth = float(self.central_erosion_depth_mm)
            except (TypeError, ValueError) as exc:
                raise MorphometryValidationError("central_erosion_depth_mm must be a real number.") from exc
            if not math.isfinite(depth) or depth < 0.0:
                raise MorphometryValidationError("central_erosion_depth_mm must be finite and >= 0.")
            object.__setattr__(self, "central_erosion_depth_mm", depth)


def evaluate_walch_classification(
    glenoid: GlenoidMorphometryResult,
    subluxation: HumeralSubluxationResult,
    *,
    erosion_features: Optional[GlenoidErosionFeatures] = None,
    expert_confirmed: Optional[ExpertWalchAnnotation] = None,
) -> WalchClassificationResult:
    """
    Evaluate whether modified Walch classification is computable from available inputs.

    Strictly separates any algorithmic assessment from `expert_confirmed` clinician annotation.
    Never infers a Walch label from incomplete landmarks, missing subluxation, or unsegmented
    paleoglenoid/neoglenoid erosion morphology.
    """
    if expert_confirmed is not None and not isinstance(expert_confirmed, ExpertWalchAnnotation):
        raise MorphometryValidationError("expert_confirmed must be an ExpertWalchAnnotation or None.")
    if erosion_features is not None and not isinstance(erosion_features, GlenoidErosionFeatures):
        raise MorphometryValidationError("erosion_features must be a GlenoidErosionFeatures instance or None.")

    present: List[str] = []
    missing: List[str] = []
    observations: List[str] = []

    if glenoid.friedman_version_deg.status != MeasurementStatus.NOT_COMPUTABLE and glenoid.friedman_version_deg.value is not None:
        present.append("friedman_version_deg")
        observations.append(
            f"Measured Friedman axial version = {glenoid.friedman_version_deg.value:.2f} deg "
            f"(+ anteversion / - retroversion)."
        )
    else:
        missing.append("friedman_version_deg")

    if glenoid.plane_version_deg.status != MeasurementStatus.NOT_COMPUTABLE and glenoid.plane_version_deg.value is not None:
        present.append("plane_version_deg")
        observations.append(
            f"Measured 3D glenoid plane version = {glenoid.plane_version_deg.value:.2f} deg."
        )

    if subluxation.status != MeasurementStatus.NOT_COMPUTABLE and subluxation.friedman_posterior_subluxation_pct is not None:
        present.append("friedman_posterior_subluxation_pct")
        observations.append(
            f"Measured Friedman posterior subluxation = {subluxation.friedman_posterior_subluxation_pct:.1f}%."
        )
    else:
        missing.append("friedman_posterior_subluxation_pct")

    ef = erosion_features or GlenoidErosionFeatures()
    if ef.biconcave_neoglenoid_present is None:
        missing.append("paleoglenoid_neoglenoid_biconcavity_flag")
    else:
        present.append("paleoglenoid_neoglenoid_biconcavity_flag")

    if ef.central_erosion_depth_mm is None:
        missing.append("central_erosion_depth_relative_to_native_joint_line_mm")
    else:
        present.append("central_erosion_depth_relative_to_native_joint_line_mm")

    if ef.dysplastic_glenoid_morphology is None:
        missing.append("developmental_dysplasia_assessment")
    else:
        present.append("developmental_dysplasia_assessment")

    # Even if optional CT annotations were supplied, modified Walch classification still depends on
    # calibrated axial CT slice review and native paleoglenoid baseline estimation that is not yet
    # implemented in the imaging segmentation pipeline; remain conservative and explicit.
    if missing:
        return WalchClassificationResult(
            algorithmic_status=MeasurementStatus.NOT_COMPUTABLE,
            algorithmic_label=None,
            required_criteria_present=tuple(present),
            missing_requirements=tuple(missing),
            geometric_observations=tuple(observations),
            expert_confirmed=expert_confirmed,
        )

    return WalchClassificationResult(
        algorithmic_status=MeasurementStatus.NOT_COMPUTABLE,
        algorithmic_label=None,
        required_criteria_present=tuple(present),
        missing_requirements=("calibrated_paleoglenoid_plane_and_validated_threshold_protocol",),
        geometric_observations=tuple(observations),
        expert_confirmed=expert_confirmed,
        disclaimer=(
            "All quantitative landmarks and surface erosion flags are recorded, but automated Walch "
            "staging remains intentionally gated until paleoglenoid/neoglenoid facet segmentation and "
            "clinician-verified CT protocol thresholds are validated. Use expert_confirmed for annotated labels."
        ),
    )
