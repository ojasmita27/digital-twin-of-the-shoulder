"""
Evidence Intelligence Router for ShoulderTwin Module 1.

Exposes patient-specific anatomical evidence evaluation, manual structure
verification/review, measurement dependency inspection, and audit history
endpoints with strict authentication, RBAC, and cross-user isolation.
"""

from typing import List, Optional
from fastapi import APIRouter, Header, HTTPException, Request, status

from ..dependencies import get_current_user, require_role
from ..models.evidence import (
    EvidenceAuditEntry,
    EvidenceEvaluateRequest,
    EvidenceIntelligenceReport,
    StructureVerificationRequest,
)
from ..models.user import UserRole
from ..services.evidence_engine import (
    MAX_TRIGGER_REASON_LENGTH,
    _as_dict,
    apply_structure_review,
    evaluate_case_evidence,
    sanitize_clinical_text,
)
from ..storage import get_case_store

router = APIRouter(prefix="/api", tags=["evidence"])


def _validate_audit_limit(limit: int) -> int:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 500:
        raise HTTPException(
            status_code=422,
            detail="Query parameter 'limit' must be an integer between 1 and 500.",
        )
    return limit


@router.get("/cases/{case_id}/evidence", response_model=EvidenceIntelligenceReport)
def get_case_evidence(
    case_id: str,
    authorization: Optional[str] = Header(None),
) -> EvidenceIntelligenceReport:
    """
    Compute and return deterministic anatomy-aware evidence & measurement
    dependency intelligence from persisted case artifacts.
    """
    user = get_current_user(authorization)
    store = get_case_store()
    found = store.get_case(case_id)
    if not found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Research case '{case_id}' was not found in storage.",
        )
    if not store.user_can_access_case(user, found):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied. You do not have permission to view evidence for case '{case_id}'.",
        )

    audit_events = store.list_evidence_audit(case_id, limit=100)
    return evaluate_case_evidence(found, audit_history_count=len(audit_events))


@router.post("/cases/{case_id}/evidence/evaluate", response_model=EvidenceIntelligenceReport)
def evaluate_case_evidence_endpoint(
    case_id: str,
    payload: Optional[EvidenceEvaluateRequest] = None,
    authorization: Optional[str] = Header(None),
    request: Request = None,
) -> EvidenceIntelligenceReport:
    """
    Re-run deterministic evidence evaluation and persist summary metadata
    and an evaluation audit event.
    """
    user = require_role([UserRole.DOCTOR, UserRole.RESEARCHER, UserRole.ADMIN])(authorization)
    store = get_case_store()
    found = store.get_case(case_id)
    if not found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Research case '{case_id}' was not found in storage.",
        )
    if not store.user_can_modify_case(user, found):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied. You do not have permission to evaluate evidence for case '{case_id}'.",
        )
    if getattr(found, "isDemo", False):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Synthetic DEMO baseline cases cannot be persisted or evaluated as patient clinical records.",
        )

    raw_reason = payload.triggerReason if payload and getattr(payload, "triggerReason", None) else "manual_refresh"
    try:
        reason = sanitize_clinical_text(
            raw_reason,
            field_name="triggerReason",
            max_length=MAX_TRIGGER_REASON_LENGTH,
        ) or "manual_refresh"
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    audit_events = store.list_evidence_audit(case_id, limit=100)
    report = evaluate_case_evidence(found, audit_history_count=len(audit_events) + 1)

    existing_state = _as_dict(getattr(found, "evidenceIntelligence", None))
    next_state = {
        **existing_state,
        "processingVersion": report.processingVersion,
        "lastEvaluatedAt": report.evaluatedAt,
        "overallReadiness": report.overallReadiness,
        "summary": _as_dict(report.summary),
        "structureOverrides": _as_dict(existing_state.get("structureOverrides")),
    }
    store.update_case(case_id, {"evidenceIntelligence": next_state})

    store.record_evidence_audit(
        case_id=case_id,
        structure_key="all",
        previous_status=existing_state.get("overallReadiness"),
        new_status=report.overallReadiness,
        action="EVIDENCE_EVALUATED",
        reviewer_id=user.id,
        reviewer_email=user.email,
        notes=f"Evidence evaluation triggered ({reason}).",
        details={"triggerReason": reason, "summary": _as_dict(report.summary)},
    )
    store.log_audit(
        action="EVIDENCE_EVALUATED",
        resource_type="case",
        resource_id=case_id,
        user_id=user.id,
        user_email=user.email,
        details={"overallReadiness": report.overallReadiness, "triggerReason": reason},
        ip_address=request.client.host if request and request.client else None,
    )
    return report


@router.patch(
    "/cases/{case_id}/evidence/structures/{structure_key}",
    response_model=EvidenceIntelligenceReport,
)
def review_structure_evidence(
    case_id: str,
    structure_key: str,
    payload: StructureVerificationRequest,
    authorization: Optional[str] = Header(None),
    request: Request = None,
) -> EvidenceIntelligenceReport:
    """
    Apply a fail-closed clinician/researcher review action to a specific
    anatomical structure (verify, flag_manual_review, reject, mark_not_captured, reset_auto)
    and persist both the updated evidence state and immutable audit trail.
    """
    user = require_role([UserRole.DOCTOR, UserRole.RESEARCHER, UserRole.ADMIN])(authorization)
    action_norm = (getattr(payload, "action", None) or "").strip().lower()
    role_val = user.role.value if hasattr(user.role, "value") else str(user.role)
    if action_norm in ("verify", "reject") and role_val not in (UserRole.DOCTOR.value, UserRole.ADMIN.value):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Action '{action_norm}' requires Doctor or Administrator privileges.",
        )

    store = get_case_store()
    found = store.get_case(case_id)
    if not found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Research case '{case_id}' was not found in storage.",
        )
    if not store.user_can_modify_case(user, found):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied. You do not have permission to verify evidence for case '{case_id}'.",
        )
    if getattr(found, "isDemo", False):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Synthetic DEMO baseline cases cannot be modified or verified.",
        )

    try:
        sanitized_notes = sanitize_clinical_text(getattr(payload, "notes", None), field_name="notes")
        updated_state, prev_status, new_status = apply_structure_review(
            case=found,
            structure_key=structure_key,
            request=payload,
            reviewer_id=user.id,
            reviewer_email=user.email,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    updated_case = store.update_case(case_id, {"evidenceIntelligence": updated_state})
    if not updated_case:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not persist updated evidence review state.",
        )

    store.record_evidence_audit(
        case_id=case_id,
        structure_key=structure_key,
        previous_status=prev_status,
        new_status=new_status,
        action=action_norm,
        reviewer_id=user.id,
        reviewer_email=user.email,
        notes=sanitized_notes,
        details={
            "ctCoverageOverride": (
                payload.ctCoverageOverride.value
                if hasattr(payload.ctCoverageOverride, "value")
                else payload.ctCoverageOverride
            ),
        },
    )
    store.log_audit(
        action="EVIDENCE_STRUCTURE_REVIEWED",
        resource_type="case",
        resource_id=case_id,
        user_id=user.id,
        user_email=user.email,
        details={
            "structureKey": structure_key,
            "action": action_norm,
            "previousStatus": prev_status,
            "newStatus": new_status,
        },
        ip_address=request.client.host if request and request.client else None,
    )

    audit_events = store.list_evidence_audit(case_id, limit=100)
    return evaluate_case_evidence(updated_case, audit_history_count=len(audit_events))


@router.get("/cases/{case_id}/evidence/audit", response_model=List[EvidenceAuditEntry])
def list_case_evidence_audit(
    case_id: str,
    limit: int = 100,
    authorization: Optional[str] = Header(None),
) -> List[EvidenceAuditEntry]:
    """Retrieve immutable verification & evaluation audit events for a case."""
    _validate_audit_limit(limit)
    user = get_current_user(authorization)
    store = get_case_store()
    found = store.get_case(case_id)
    if not found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Research case '{case_id}' was not found in storage.",
        )
    if not store.user_can_access_case(user, found):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied. You do not have permission to view audit history for case '{case_id}'.",
        )

    rows = store.list_evidence_audit(case_id, limit=limit)
    return [EvidenceAuditEntry(**row) for row in rows]


@router.get("/evidence/audit", response_model=List[EvidenceAuditEntry])
def list_retained_evidence_audit(
    limit: int = 100,
    authorization: Optional[str] = Header(None),
) -> List[EvidenceAuditEntry]:
    """Administrator-only endpoint to inspect retained evidence audit history across active and deleted cases."""
    _validate_audit_limit(limit)
    require_role([UserRole.ADMIN])(authorization)
    store = get_case_store()
    rows = store.list_retained_evidence_audit(limit=limit)
    return [EvidenceAuditEntry(**row) for row in rows]
