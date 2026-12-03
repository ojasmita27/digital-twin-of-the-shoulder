"""
Geometry Bridge connecting CT/LPS (or RAS) geometry, ScapularFrame, glenoid morphometry,
humeral head sphere geometry, implant-planning candidate coordinate frames, and optional
Round 9/10 A/T/E uncertainty research handoff.

Does NOT modify production FastAPI routers, database models, or the production implant planner.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from research.round9_ate_ablation.geometry import (
    DEFAULT_MIN_SIN_ANGLE,
    AnatomicalSide,
    GeometryValidationError,
    GlenoidOrientationMetrics,
    ScapularFrame,
    ScapularLandmarks,
)
from research.round9_ate_ablation.se3 import (
    COORDINATE_SYSTEM,
    LENGTH_UNIT,
    SE3Transform,
    SE3ValidationError,
    normalize_vec3,
    vec_dot,
    vec_scale,
)

from .classifications import GlenoidErosionFeatures, evaluate_walch_classification
from .coordinate_frames import (
    AnatomicalLandmarkSet,
    direction_to_canonical_lps,
    normalize_coordinate_system,
    points_to_canonical_lps_mm,
    se3_from_implant_transform_dict,
    to_canonical_lps_mm,
    unit_scale_to_mm,
)
from .glenoid import analyze_glenoid_morphometry
from .humeral_head import (
    compute_humeral_head_subluxation,
    extract_humeral_articular_roi,
    fit_humeral_head_sphere,
)
from .result_types import (
    ClinicalMorphometryReport,
    CoordinateFrameName,
    ExpertWalchAnnotation,
    GeometricQuality,
    GlenoidMorphometryResult,
    HumeralHeadFitResult,
    ImplantFrameBridgeResult,
    MeasurementStatus,
    MorphometryValidationError,
    Vec3,
)

PACKAGE_VERSION = "0.1.0-research"


@dataclass(frozen=True)
class MeshGeometry:
    """Validated surface vertices/faces in canonical DICOM_LPS millimetres."""

    vertices_lps_mm: Tuple[Vec3, ...]
    faces: Tuple[Tuple[int, int, int], ...] = ()
    source_coordinate_system: str = COORDINATE_SYSTEM
    source_unit: str = LENGTH_UNIT


def load_mesh_bytes_as_lps_mm(
    content: bytes,
    extension: str,
    *,
    coordinate_system: str = COORDINATE_SYSTEM,
    coordinate_unit: str = LENGTH_UNIT,
    unit_verified: bool = True,
) -> MeshGeometry:
    """
    Parse STL/OBJ/PLY bytes reusing `backend.app.services.mesh_quality.parse_mesh`
    and convert vertices into canonical DICOM_LPS millimetres (fail-closed on unverified units).
    """
    from backend.app.services.mesh_quality import MeshParseError, parse_mesh

    frame_name = normalize_coordinate_system(coordinate_system)
    try:
        raw_verts, raw_faces = parse_mesh(content, extension)
    except MeshParseError as exc:
        raise MorphometryValidationError(str(exc)) from exc

    verts_lps = points_to_canonical_lps_mm(
        raw_verts,
        coordinate_system=frame_name.value,
        coordinate_unit=coordinate_unit,
        unit_verified=unit_verified,
        name="mesh_vertices",
    )
    return MeshGeometry(
        vertices_lps_mm=verts_lps,
        faces=tuple(raw_faces),
        source_coordinate_system=frame_name.value,
        source_unit=coordinate_unit,
    )


def bridge_implant_candidate_frame(
    implant_transform: SE3Transform | Mapping[str, Any],
    *,
    scapular_frame: Optional[ScapularFrame],
    glenoid: GlenoidMorphometryResult,
    implant_axis_local: Optional[Sequence[Any]] = None,
    transform_coordinate_system: str = COORDINATE_SYSTEM,
    axis_direction_sense: str = "outward",
) -> ImplantFrameBridgeResult:
    """
    Transform a candidate implant pose T_{patient <- implant} into canonical DICOM_LPS mm
    and anatomical ScapularFrame T_{scap <- implant} without assuming any implicit local axis.

    If `implant_axis_local` is provided:
    - `axis_direction_sense='outward'` (default): expects the axis to point laterally (+X_scap side),
      matching glenoid outward normal orientation.
    - `axis_direction_sense='inward'`: expects the axis to point medially (-X_scap side, e.g., central
      peg depth axis into the glenoid vault) and negates it for outward version/inclination reporting.
    - Rejects axes that point opposite to the declared sense (v_lat <= 1e-6) as NOT_COMPUTABLE instead
      of silently wrapping angles near +/- 180 deg.
    """
    if not isinstance(glenoid, GlenoidMorphometryResult):
        raise MorphometryValidationError("glenoid must be a GlenoidMorphometryResult instance.")
    if not isinstance(axis_direction_sense, str) or axis_direction_sense not in {"outward", "inward"}:
        raise MorphometryValidationError(
            f"axis_direction_sense must be 'outward' or 'inward' (got {axis_direction_sense!r})."
        )
    frame_name = normalize_coordinate_system(transform_coordinate_system)

    if isinstance(implant_transform, SE3Transform):
        if frame_name != CoordinateFrameName.DICOM_LPS:
            raise MorphometryValidationError(
                "SE3Transform implant_transform is canonical DICOM_LPS and conflicts with "
                f"transform_coordinate_system='{transform_coordinate_system}'."
            )
        if (
            implant_transform.coordinate_system != COORDINATE_SYSTEM
            or not implant_transform.unit_verified
            or implant_transform.length_unit != LENGTH_UNIT
        ):
            raise MorphometryValidationError(
                "SE3Transform implant_transform must use DICOM_LPS and verified mm coordinates."
            )
        t_lps_from_implant = implant_transform
    elif isinstance(implant_transform, Mapping):
        t_lps_from_implant = se3_from_implant_transform_dict(
            implant_transform,
            coordinate_system=frame_name.value,
        )
    else:
        raise MorphometryValidationError(
            "implant_transform must be an SE3Transform or a ShoulderTwin implantTransform mapping."
        )

    axis_local: Optional[Vec3] = None
    assumptions = []
    if implant_axis_local is not None:
        try:
            axis_local = normalize_vec3(implant_axis_local, name="implant_axis_local")
        except SE3ValidationError as exc:
            raise MorphometryValidationError(str(exc)) from exc
        axis_lps = normalize_vec3(t_lps_from_implant.transform_direction(axis_local), name="candidate_axis_lps")
        if axis_direction_sense == "inward":
            assumptions.append(
                "Implant local axis declared 'inward' (vault-directed); negated for outward version/inclination comparison."
            )
    else:
        axis_lps = None
        assumptions.append(
            "No implant_axis_local vector specified; candidate version/inclination angles omitted "
            "instead of guessing an implant axis."
        )

    if scapular_frame is None:
        return ImplantFrameBridgeResult(
            status=MeasurementStatus.NOT_COMPUTABLE,
            coordinate_system=COORDINATE_SYSTEM,
            length_unit=LENGTH_UNIT,
            implant_axis_local=axis_local if axis_local is not None else (0.0, 0.0, 0.0),
            origin_lps_mm=t_lps_from_implant.translation,
            origin_scap_mm=None,
            medial_seating_depth_mm=None,
            anterior_offset_mm=None,
            superior_offset_mm=None,
            candidate_axis_lps=axis_lps,
            candidate_axis_scap=None,
            candidate_version_deg=None,
            candidate_inclination_deg=None,
            angular_deviation_from_glenoid_normal_deg=None,
            angular_deviation_from_friedman_axis_deg=None,
            t_lps_from_implant_matrix4x4=t_lps_from_implant.to_matrix4x4(),
            t_scap_from_implant_matrix4x4=None,
            assumptions=tuple(assumptions),
            missing_inputs=("validated_scapular_frame",),
            failure_reason="Implant candidate alignment in scapular coordinates requires a verified ScapularFrame.",
        )

    if not isinstance(scapular_frame, ScapularFrame):
        raise MorphometryValidationError("scapular_frame must be a validated ScapularFrame or None.")
    try:
        scapular_frame.verify_inverse_consistency(tol=1e-10)
    except GeometryValidationError as exc:
        raise MorphometryValidationError(str(exc)) from exc

    t_scap_from_implant = scapular_frame.transform_to_scap(t_lps_from_implant)
    origin_scap = t_scap_from_implant.translation
    medial_depth = -origin_scap[0]
    ant_offset = scapular_frame.anterior_sign * origin_scap[1]
    sup_offset = origin_scap[2]

    cand_axis_scap: Optional[Vec3] = None
    cand_version_deg: Optional[float] = None
    cand_incl_deg: Optional[float] = None
    dev_normal_deg: Optional[float] = None
    dev_friedman_deg: Optional[float] = None
    failure_reason: Optional[str] = None
    missing_inputs: Tuple[str, ...] = ()

    if axis_local is not None and axis_lps is not None:
        cand_axis_scap = normalize_vec3(scapular_frame.direction_to_scap(axis_lps), name="candidate_axis_scap")
        sign_flip = -1.0 if axis_direction_sense == "inward" else 1.0
        out_equiv_scap = vec_scale(cand_axis_scap, sign_flip)
        out_equiv_lps = vec_scale(axis_lps, sign_flip)
        c_lat = out_equiv_scap[0]
        if c_lat <= 1e-6:
            failure_reason = (
                f"Implant candidate axis with axis_direction_sense='{axis_direction_sense}' does not "
                "point toward the lateral hemisphere (c_lat <= 1e-6); check axis sign or axis_direction_sense."
            )
            status = MeasurementStatus.NOT_COMPUTABLE
        else:
            c_ant = scapular_frame.anterior_sign * out_equiv_scap[1]
            c_sup = out_equiv_scap[2]
            cand_version_deg = math.degrees(math.atan2(c_ant, c_lat))
            cand_incl_deg = math.degrees(math.atan2(c_sup, c_lat))
            dev_friedman_deg = math.degrees(math.acos(max(-1.0, min(1.0, c_lat))))
            if glenoid.plane.outward_normal_lps is not None:
                dot_n = max(-1.0, min(1.0, vec_dot(out_equiv_lps, glenoid.plane.outward_normal_lps)))
                dev_normal_deg = math.degrees(math.acos(dot_n))
            status = (
                MeasurementStatus.ESTIMATED_WITH_ASSUMPTIONS
                if assumptions
                else MeasurementStatus.COMPUTED
            )
    else:
        status = MeasurementStatus.NOT_COMPUTABLE
        missing_inputs = ("implant_axis_local",)

    return ImplantFrameBridgeResult(
        status=status,
        coordinate_system=COORDINATE_SYSTEM,
        length_unit=LENGTH_UNIT,
        implant_axis_local=axis_local if axis_local is not None else (0.0, 0.0, 0.0),
        origin_lps_mm=t_lps_from_implant.translation,
        origin_scap_mm=origin_scap,
        medial_seating_depth_mm=medial_depth,
        anterior_offset_mm=ant_offset,
        superior_offset_mm=sup_offset,
        candidate_axis_lps=axis_lps,
        candidate_axis_scap=cand_axis_scap,
        candidate_version_deg=cand_version_deg,
        candidate_inclination_deg=cand_incl_deg,
        angular_deviation_from_glenoid_normal_deg=dev_normal_deg,
        angular_deviation_from_friedman_axis_deg=dev_friedman_deg,
        t_lps_from_implant_matrix4x4=t_lps_from_implant.to_matrix4x4(),
        t_scap_from_implant_matrix4x4=t_scap_from_implant.to_matrix4x4(),
        assumptions=tuple(assumptions),
        missing_inputs=missing_inputs,
        failure_reason=failure_reason,
    )


@dataclass(frozen=True)
class ATEResearchHandoff:
    """
    Validated Round 9/10 A/T/E input bundle exported from clinical morphometry geometry.

    Transform convention:
    - `t_scap_from_implant` maps implant-local mm directly into scapular-local mm:
      p_scap = t_scap_from_implant.transform_point(p_implant_local)
             == scapular_frame.point_to_scap(t_lps_from_implant.transform_point(p_implant_local)).
    """

    scapular_landmarks: ScapularLandmarks
    scapular_frame: ScapularFrame
    glenoid_orientation: Optional[GlenoidOrientationMetrics]
    humeral_head_center_scap_mm: Optional[Vec3]
    t_scap_from_implant: Optional[SE3Transform]


class ShoulderMorphometryBridge:
    """
    Reproducible research entrypoint linking CT patient geometry (DICOM_LPS or RAS),
    verified landmarks, ScapularFrame, glenoid & humeral head morphometry, and
    implant candidate pose frames.
    """

    @staticmethod
    def evaluate(
        *,
        landmarks: AnatomicalLandmarkSet,
        coordinate_system: str = COORDINATE_SYSTEM,
        coordinate_unit: str = LENGTH_UNIT,
        unit_verified: bool = True,
        glenoid_surface_points: Optional[Sequence[Sequence[Any]]] = None,
        glenoid_faces: Optional[Sequence[Sequence[int]]] = None,
        humeral_head_points: Optional[Sequence[Sequence[Any]]] = None,
        humerus_full_points: Optional[Sequence[Sequence[Any]]] = None,
        outward_reference_point: Optional[Sequence[Any]] = None,
        implant_transform: Optional[SE3Transform | Mapping[str, Any]] = None,
        implant_axis_local: Optional[Sequence[Any]] = None,
        implant_axis_direction_sense: str = "outward",
        erosion_features: Optional[GlenoidErosionFeatures] = None,
        expert_walch: Optional[ExpertWalchAnnotation] = None,
        min_sin_angle: float = DEFAULT_MIN_SIN_ANGLE,
    ) -> ClinicalMorphometryReport:
        if not isinstance(landmarks, AnatomicalLandmarkSet):
            raise MorphometryValidationError("landmarks must be an AnatomicalLandmarkSet instance.")

        input_frame = normalize_coordinate_system(coordinate_system)
        # Validate fail-closed units once at the bridge boundary
        unit_scale_to_mm(coordinate_unit, unit_verified=unit_verified)

        glenoid_pts_lps: Optional[Tuple[Vec3, ...]] = None
        if glenoid_surface_points is not None:
            glenoid_pts_lps = points_to_canonical_lps_mm(
                glenoid_surface_points,
                coordinate_system=input_frame.value,
                coordinate_unit=coordinate_unit,
                unit_verified=unit_verified,
                name="glenoid_surface_points",
            )

        outward_ref_lps: Optional[Vec3] = None
        if outward_reference_point is not None:
            outward_ref_lps = to_canonical_lps_mm(
                outward_reference_point,
                coordinate_system=input_frame.value,
                coordinate_unit=coordinate_unit,
                unit_verified=unit_verified,
                name="outward_reference_point",
            )

        scapular_frame, _, _ = landmarks.build_scapular_frame(min_sin_angle=min_sin_angle)

        glenoid_result = analyze_glenoid_morphometry(
            landmarks,
            scapular_frame,
            glenoid_surface_points_lps_mm=glenoid_pts_lps,
            glenoid_faces=glenoid_faces,
            outward_reference_point_lps_mm=outward_ref_lps,
        )

        # Humeral head fitting: prefer explicit isolated articular points; fallback to heuristic ROI
        # only when full humerus is supplied together with verified anatomical guidance.
        if humeral_head_points is not None:
            head_pts_lps = points_to_canonical_lps_mm(
                humeral_head_points,
                coordinate_system=input_frame.value,
                coordinate_unit=coordinate_unit,
                unit_verified=unit_verified,
                name="humeral_head_points",
            )
            humeral_fit: HumeralHeadFitResult = fit_humeral_head_sphere(
                head_pts_lps,
                region_is_preisolated=True,
            )
        elif humerus_full_points is not None:
            full_pts_lps = points_to_canonical_lps_mm(
                humerus_full_points,
                coordinate_system=input_frame.value,
                coordinate_unit=coordinate_unit,
                unit_verified=unit_verified,
                name="humerus_full_points",
            )
            roi_pts, roi_assumptions, roi_err = extract_humeral_articular_roi(
                full_pts_lps,
                scapular_frame=scapular_frame,
                glenoid_center_lps_mm=glenoid_result.plane.centroid_lps_mm or landmarks.glenoid_center_mm,
                glenoid_outward_normal_lps=glenoid_result.plane.outward_normal_lps,
                humeral_head_center_hint_mm=landmarks.humeral_head_center_mm,
            )
            if roi_err is not None:
                humeral_fit = HumeralHeadFitResult(
                    status=MeasurementStatus.NOT_COMPUTABLE,
                    quality=GeometricQuality.UNAVAILABLE,
                    point_count=0,
                    roi_method="geometric_glenoid_facing_roi",
                    center_lps_mm=None,
                    radius_mm=None,
                    diameter_mm=None,
                    rms_residual_mm=None,
                    mean_abs_residual_mm=None,
                    max_abs_residual_mm=None,
                    relative_rms_error=None,
                    bbox_elongation_ratio=None,
                    missing_inputs=("isolated_humeral_head_points_or_anatomical_guidance",),
                    failure_reason=roi_err,
                )
            else:
                humeral_fit = fit_humeral_head_sphere(
                    roi_pts,
                    region_is_preisolated=False,
                    extra_assumptions=roi_assumptions,
                )
        else:
            humeral_fit = fit_humeral_head_sphere(None)

        subluxation = compute_humeral_head_subluxation(humeral_fit, scapular_frame)
        walch = evaluate_walch_classification(
            glenoid_result,
            subluxation,
            erosion_features=erosion_features,
            expert_confirmed=expert_walch,
        )

        implant_bridge = None
        if implant_transform is not None:
            implant_bridge = bridge_implant_candidate_frame(
                implant_transform,
                scapular_frame=scapular_frame,
                glenoid=glenoid_result,
                implant_axis_local=implant_axis_local,
                transform_coordinate_system=input_frame.value,
                axis_direction_sense=implant_axis_direction_sense,
            )

        return ClinicalMorphometryReport(
            package_version=PACKAGE_VERSION,
            input_coordinate_system=input_frame.value,
            canonical_coordinate_system=COORDINATE_SYSTEM,
            length_unit=LENGTH_UNIT,
            side=landmarks.side.value if landmarks.side is not None else None,
            has_verified_scapular_frame=scapular_frame is not None,
            glenoid=glenoid_result,
            humeral_head=humeral_fit,
            humeral_subluxation=subluxation,
            walch=walch,
            implant_bridge=implant_bridge,
        )

    @staticmethod
    def to_ate_handoff(
        landmarks: AnatomicalLandmarkSet,
        *,
        glenoid_outward_normal_lps: Optional[Sequence[Any]] = None,
        humeral_head_center_lps_mm: Optional[Sequence[Any]] = None,
        implant_transform: Optional[SE3Transform | Mapping[str, Any]] = None,
        transform_coordinate_system: str = COORDINATE_SYSTEM,
        input_coordinate_system: str = COORDINATE_SYSTEM,
        coordinate_unit: str = LENGTH_UNIT,
        unit_verified: bool = True,
    ) -> ATEResearchHandoff:
        """
        Convert verified clinical morphometry geometry directly into Round 9/10
        `research.round9_ate_ablation` primitives for uncertainty propagation studies.

        All non-None vectors/points are validated and converted to canonical DICOM_LPS mm.
        Returned `t_scap_from_implant` maps implant-local mm -> scapular-local mm.
        """
        if not isinstance(landmarks, AnatomicalLandmarkSet):
            raise MorphometryValidationError("landmarks must be an AnatomicalLandmarkSet instance.")

        input_frame = normalize_coordinate_system(input_coordinate_system)
        tx_frame = normalize_coordinate_system(transform_coordinate_system)
        unit_scale_to_mm(coordinate_unit, unit_verified=unit_verified)

        frame, missing, err = landmarks.build_scapular_frame()
        if frame is None:
            raise MorphometryValidationError(
                err or f"Cannot build ScapularFrame for A/T/E handoff; missing: {missing}"
            )
        try:
            round9_landmarks = ScapularLandmarks(
                side=landmarks.side,  # type: ignore[arg-type]
                glenoid_center_mm=landmarks.glenoid_center_mm,  # type: ignore[arg-type]
                glenoid_superior_mm=landmarks.glenoid_superior_mm,  # type: ignore[arg-type]
                glenoid_inferior_mm=landmarks.glenoid_inferior_mm,  # type: ignore[arg-type]
                trigonum_scapulae_mm=landmarks.trigonum_scapulae_mm,  # type: ignore[arg-type]
                inferior_angle_mm=landmarks.inferior_angle_mm,
            )
        except GeometryValidationError as exc:
            raise MorphometryValidationError(str(exc)) from exc

        orient = None
        if glenoid_outward_normal_lps is not None:
            from research.round9_ate_ablation.geometry import compute_glenoid_orientation

            normal = direction_to_canonical_lps(
                glenoid_outward_normal_lps,
                coordinate_system=input_frame.value,
                name="glenoid_outward_normal_lps",
            )
            try:
                orient = compute_glenoid_orientation(frame, normal)
            except GeometryValidationError as exc:
                raise MorphometryValidationError(str(exc)) from exc

        hum_scap = None
        if humeral_head_center_lps_mm is not None:
            hum_lps = to_canonical_lps_mm(
                humeral_head_center_lps_mm,
                coordinate_system=input_frame.value,
                coordinate_unit=coordinate_unit,
                unit_verified=unit_verified,
                name="humeral_head_center_lps_mm",
            )
            hum_scap = frame.point_to_scap(hum_lps)

        t_scap_impl = None
        if implant_transform is not None:
            if isinstance(implant_transform, SE3Transform):
                if tx_frame != CoordinateFrameName.DICOM_LPS:
                    raise MorphometryValidationError(
                        "SE3Transform implant_transform is canonical DICOM_LPS and conflicts with "
                        f"transform_coordinate_system='{transform_coordinate_system}'."
                    )
                if (
                    implant_transform.coordinate_system != COORDINATE_SYSTEM
                    or not implant_transform.unit_verified
                    or implant_transform.length_unit != LENGTH_UNIT
                ):
                    raise MorphometryValidationError(
                        "SE3Transform implant_transform must use DICOM_LPS and verified mm coordinates."
                    )
                t_lps = implant_transform
            elif isinstance(implant_transform, Mapping):
                t_lps = se3_from_implant_transform_dict(
                    implant_transform,
                    coordinate_system=tx_frame.value,
                )
            else:
                raise MorphometryValidationError(
                    "implant_transform must be an SE3Transform or a ShoulderTwin implantTransform mapping."
                )
            t_scap_impl = frame.transform_to_scap(t_lps)

        return ATEResearchHandoff(
            scapular_landmarks=round9_landmarks,
            scapular_frame=frame,
            glenoid_orientation=orient,
            humeral_head_center_scap_mm=hum_scap,
            t_scap_from_implant=t_scap_impl,
        )
