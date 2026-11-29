"""
Authentication, Invitation, and User Management Router for ShoulderTwin.
Handles real password hashing, single-use invitations, rate limiting, session tokens,
password resets, role inspection, user activation/deactivation, and security audit logging.
"""

from datetime import datetime, timezone
import time
from typing import List, Optional, Dict
from fastapi import APIRouter, HTTPException, status, Header, Request

from ..config import settings
from ..models.user import (
    AcceptInvitationRequest,
    AssignCasesRequest,
    AuditLogRecord,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    InvitationCreateRequest,
    InvitationResponse,
    LoginRequest,
    LoginResponse,
    ResetPasswordRequest,
    UpdateUserRequest,
    UpdateUserStatusRequest,
    UserCreateRequest,
    UserProfile,
    UserRole,
    VerifyInvitationResponse,
)
from ..models.case import ResearchCase
from ..services.auth_service import hash_password, verify_password
from ..storage import get_case_store
from ..dependencies import get_current_user, require_role, get_token_from_header

router = APIRouter(prefix="/api/auth", tags=["auth"])

# In-memory sliding-window rate limiter for brute-force protection
# Maps identifier (IP address or email) -> list of failure timestamps
_failed_login_attempts: Dict[str, List[float]] = {}
RATE_LIMIT_WINDOW_SECONDS = 300  # 5 minutes
MAX_FAILED_ATTEMPTS = 5


def _check_rate_limit(key: str) -> None:
    now = time.time()
    attempts = _failed_login_attempts.get(key, [])
    # Prune expired timestamps
    attempts = [t for t in attempts if now - t < RATE_LIMIT_WINDOW_SECONDS]
    _failed_login_attempts[key] = attempts

    if len(attempts) >= MAX_FAILED_ATTEMPTS:
        retry_after = int(RATE_LIMIT_WINDOW_SECONDS - (now - attempts[0]))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many failed login attempts. Temporarily locked for {max(1, retry_after)} seconds for security.",
            headers={"Retry-After": str(max(1, retry_after))},
        )


def _record_failed_attempt(key: str) -> None:
    now = time.time()
    attempts = _failed_login_attempts.get(key, [])
    attempts.append(now)
    _failed_login_attempts[key] = attempts


def _clear_failed_attempts(key: str) -> None:
    _failed_login_attempts.pop(key, None)


# ================= Login & Session Endpoints =================

@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, request: Request):
    """
    Authenticate user via email and password using salted PBKDF2-HMAC-SHA256.
    Includes rate limiting, case-insensitive email lookup, and audit logging.
    """
    client_ip = request.client.host if request and request.client else "unknown"
    normalized_email = payload.email.strip().lower()

    # Rate limiting on IP and email
    _check_rate_limit(client_ip)
    _check_rate_limit(normalized_email)

    user_record = get_case_store().get_user_by_email(normalized_email)
    if not user_record:
        _record_failed_attempt(client_ip)
        _record_failed_attempt(normalized_email)
        get_case_store().log_audit(
            action="LOGIN_FAILED_UNKNOWN_USER",
            resource_type="auth",
            details={"email": normalized_email},
            ip_address=client_ip,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if not user_record.get("is_active", 1):
        get_case_store().log_audit(
            action="LOGIN_FAILED_DEACTIVATED_ACCOUNT",
            resource_type="auth",
            user_id=user_record["id"],
            user_email=user_record["email"],
            ip_address=client_ip,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account has been deactivated. Please contact an administrator.",
        )

    # Verify password against cryptographically stored salt
    is_valid = verify_password(
        payload.password,
        user_record["hashed_password"],
        user_record["salt"],
    )

    if not is_valid:
        _record_failed_attempt(client_ip)
        _record_failed_attempt(normalized_email)
        get_case_store().log_audit(
            action="LOGIN_FAILED_BAD_PASSWORD",
            resource_type="auth",
            user_id=user_record["id"],
            user_email=user_record["email"],
            ip_address=client_ip,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    # Successful authentication: clear rate limits
    _clear_failed_attempts(client_ip)
    _clear_failed_attempts(normalized_email)

    # Create persistent session
    token, expires_at = get_case_store().create_session(
        user_id=user_record["id"],
        ip_address=client_ip,
    )

    get_case_store().log_audit(
        action="LOGIN_SUCCESS",
        resource_type="auth",
        user_id=user_record["id"],
        user_email=user_record["email"],
        details={"role": user_record["role"]},
        ip_address=client_ip,
    )

    user_profile = get_case_store().get_user_by_id(user_record["id"])

    return LoginResponse(
        token=token,
        tokenType="Bearer",
        expiresAt=expires_at,
        user=user_profile,
    )


@router.post("/logout", status_code=status.HTTP_200_OK)
def logout(authorization: Optional[str] = Header(None)):
    """Invalidate current session token."""
    token = get_token_from_header(authorization)
    if token:
        user = get_case_store().get_user_by_session_token(token)
        get_case_store().delete_session(token)
        if user:
            get_case_store().log_audit(
                action="LOGOUT",
                resource_type="auth",
                user_id=user.id,
                user_email=user.email,
            )
    return {"message": "Logged out successfully."}


@router.get("/me", response_model=UserProfile)
def get_current_user_profile(authorization: Optional[str] = Header(None)):
    """Retrieve the currently authenticated user's profile."""
    return get_current_user(authorization)


# ================= Password Reset =================

@router.post("/forgot-password", response_model=ForgotPasswordResponse)
def forgot_password(payload: ForgotPasswordRequest, request: Request):
    """
    Generate password reset token for user account.
    Returns generic response to prevent user enumeration.
    """
    normalized_email = payload.email.strip().lower()
    user_record = get_case_store().get_user_by_email(normalized_email)
    if user_record and user_record.get("is_active", 1):
        _raw_token = get_case_store().create_password_reset(user_record["id"])
        get_case_store().log_audit(
            action="PASSWORD_RESET_REQUESTED",
            resource_type="auth",
            user_id=user_record["id"],
            user_email=user_record["email"],
            ip_address=request.client.host if request and request.client else None,
        )

    return ForgotPasswordResponse(
        message="If an active account exists with that email, a password reset token has been registered.",
    )


@router.post("/reset-password")
def reset_password(payload: ResetPasswordRequest, request: Request = None):
    """
    Reset password using a valid reset token.
    """
    user_id = get_case_store().verify_and_use_reset_token(payload.resetToken)
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset token.",
        )

    get_case_store().update_password(user_id, payload.newPassword)
    user = get_case_store().get_user_by_id(user_id)
    get_case_store().log_audit(
        action="PASSWORD_RESET_COMPLETED",
        resource_type="auth",
        user_id=user_id,
        user_email=user.email if user else None,
        ip_address=request.client.host if request and request.client else None,
    )

    return {"message": "Password updated successfully. You can now log in with your new password."}


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    authorization: Optional[str] = Header(None),
    request: Request = None,
):
    """
    Change password for the currently logged-in user. Requires valid current password.
    """
    user = get_current_user(authorization)
    user_record = get_case_store().get_user_by_email(user.email)
    if not user_record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User record not found.")

    if not verify_password(payload.currentPassword, user_record["hashed_password"], user_record["salt"]):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password incorrect.")

    get_case_store().update_password(user.id, payload.newPassword)
    get_case_store().log_audit(
        action="PASSWORD_CHANGED",
        resource_type="auth",
        user_id=user.id,
        user_email=user.email,
        ip_address=request.client.host if request and request.client else None,
    )

    return {"message": "Password changed successfully. Please log in with your new password."}


# ================= Administrator & User Management =================

@router.get("/users", response_model=List[UserProfile])
def list_users(authorization: Optional[str] = Header(None)):
    """Administrator-only: list all registered user accounts."""
    require_role([UserRole.ADMIN])(authorization)
    return get_case_store().list_users()


@router.post("/users", response_model=UserProfile, status_code=status.HTTP_201_CREATED)
def create_new_user(
    payload: UserCreateRequest,
    authorization: Optional[str] = Header(None),
    request: Request = None,
):
    """Administrator-only: create a new user account with assigned role."""
    admin = require_role([UserRole.ADMIN])(authorization)

    normalized_email = payload.email.strip().lower()
    existing = get_case_store().get_user_by_email(normalized_email)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"An account with email '{normalized_email}' already exists.",
        )

    new_user = get_case_store().create_user(
        email=normalized_email,
        password=payload.password,
        full_name=payload.fullName,
        role=payload.role,
        title=payload.title,
        specialty=payload.specialty,
        organization=payload.organization,
    )

    get_case_store().log_audit(
        action="USER_CREATED_BY_ADMIN",
        resource_type="user",
        resource_id=new_user.id,
        user_id=admin.id,
        user_email=admin.email,
        details={"created_email": new_user.email, "role": new_user.role.value},
        ip_address=request.client.host if request and request.client else None,
    )

    return new_user


@router.patch("/users/{user_id}", response_model=UserProfile)
def update_user(
    user_id: str,
    payload: UpdateUserRequest,
    authorization: Optional[str] = Header(None),
    request: Request = None,
):
    """Administrator-only: update user profile, role, or active status."""
    admin = require_role([UserRole.ADMIN])(authorization)
    target = get_case_store().get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"User '{user_id}' not found.")

    if user_id == admin.id:
        if payload.isActive is False:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot deactivate your own administrator account.",
            )
        if payload.role is not None and payload.role != UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot remove administrator role from your own account.",
            )

    updated = get_case_store().update_user_profile(
        user_id=user_id,
        full_name=payload.fullName,
        title=payload.title,
        specialty=payload.specialty,
        organization=payload.organization,
        role=payload.role,
        is_active=payload.isActive,
    )

    get_case_store().log_audit(
        action="USER_UPDATED_BY_ADMIN",
        resource_type="user",
        resource_id=user_id,
        user_id=admin.id,
        user_email=admin.email,
        details={"target_email": target.email, "changes": payload.model_dump(exclude_unset=True)},
        ip_address=request.client.host if request and request.client else None,
    )
    return updated


@router.post("/users/{user_id}/status", response_model=UserProfile)
def update_user_status(
    user_id: str,
    payload: UpdateUserStatusRequest,
    authorization: Optional[str] = Header(None),
    request: Request = None,
):
    """
    Administrator-only: activate or deactivate user.
    When deactivated, all existing active sessions are revoked immediately.
    """
    admin = require_role([UserRole.ADMIN])(authorization)
    target = get_case_store().get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"User '{user_id}' not found.")

    # Guard: prevent admin from deactivating their own account
    if user_id == admin.id and not payload.isActive:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot deactivate your own administrator account.",
        )

    updated = get_case_store().update_user_status(user_id=user_id, is_active=payload.isActive)

    action_label = "USER_ACTIVATED" if payload.isActive else "USER_DEACTIVATED"
    get_case_store().log_audit(
        action=action_label,
        resource_type="user",
        resource_id=user_id,
        user_id=admin.id,
        user_email=admin.email,
        details={"target_email": target.email, "is_active": payload.isActive},
        ip_address=request.client.host if request and request.client else None,
    )
    return updated


@router.post("/users/{user_id}/cases", response_model=List[ResearchCase])
def assign_cases_to_doctor(
    user_id: str,
    payload: AssignCasesRequest,
    authorization: Optional[str] = Header(None),
    request: Request = None,
):
    """Administrator-only: assign patient cases to a doctor."""
    admin = require_role([UserRole.ADMIN])(authorization)
    target = get_case_store().get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"User '{user_id}' not found.")

    get_case_store().assign_cases_to_doctor(user_id, payload.caseIds)

    get_case_store().log_audit(
        action="CASES_ASSIGNED_TO_DOCTOR",
        resource_type="user",
        resource_id=user_id,
        user_id=admin.id,
        user_email=admin.email,
        details={"target_doctor": target.email, "assigned_case_ids": payload.caseIds},
        ip_address=request.client.host if request and request.client else None,
    )
    return get_case_store().get_assigned_cases_for_doctor(user_id)


@router.get("/users/{user_id}/cases", response_model=List[ResearchCase])
def get_doctor_assigned_cases(
    user_id: str,
    authorization: Optional[str] = Header(None),
):
    """Retrieve cases assigned to a doctor. Accessible by Admin or the doctor themselves."""
    caller = get_current_user(authorization)
    if caller.role != UserRole.ADMIN and caller.id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied. You can only inspect your own assigned cases.",
        )
    return get_case_store().get_assigned_cases_for_doctor(user_id)


# ================= Doctor Invitations =================

@router.post("/invitations", response_model=InvitationResponse, status_code=status.HTTP_201_CREATED)
def create_invitation(
    payload: InvitationCreateRequest,
    authorization: Optional[str] = Header(None),
    request: Request = None,
):
    """
    Administrator-only: generate a cryptographically secure, single-use doctor invitation.
    Returns single-use invitation token and link.
    """
    admin = require_role([UserRole.ADMIN])(authorization)
    normalized_email = payload.email.strip().lower()

    # Guard: check if an account with this email already exists
    existing = get_case_store().get_user_by_email(normalized_email)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"An active account with email '{normalized_email}' already exists.",
        )

    invite = get_case_store().create_invitation(
        email=normalized_email,
        full_name=payload.fullName,
        role=payload.role,
        title=payload.title,
        specialty=payload.specialty,
        organization=payload.organization,
        assigned_case_ids=payload.assignedCaseIds,
        created_by_user_id=admin.id,
        expires_in_hours=payload.expiresInHours,
    )

    get_case_store().log_audit(
        action="DOCTOR_INVITATION_CREATED",
        resource_type="invitation",
        resource_id=invite["id"],
        user_id=admin.id,
        user_email=admin.email,
        details={"invite_email": normalized_email, "role": payload.role.value},
        ip_address=request.client.host if request and request.client else None,
    )

    return InvitationResponse(
        id=invite["id"],
        token=invite["token"],
        email=invite["email"],
        fullName=invite["fullName"],
        role=invite["role"],
        title=invite.get("title"),
        specialty=invite.get("specialty"),
        organization=invite.get("organization"),
        assignedCaseIds=invite.get("assignedCaseIds", []),
        inviteUrl=f"/?invitation={invite['token']}",
        invitationUrl=f"/?invitation={invite['token']}",
        createdAt=invite["createdAt"],
        expiresAt=invite["expiresAt"],
        isUsed=invite["isUsed"],
        isExpired=invite["isExpired"],
    )


@router.get("/invitations", response_model=List[InvitationResponse])
def list_invitations(authorization: Optional[str] = Header(None)):
    """Administrator-only: list all invitations and their status."""
    require_role([UserRole.ADMIN])(authorization)
    invites = get_case_store().list_invitations()
    return [
        InvitationResponse(
            id=i["id"],
            token=i["token"],
            email=i["email"],
            fullName=i["fullName"],
            role=i["role"],
            title=i.get("title"),
            specialty=i.get("specialty"),
            organization=i.get("organization"),
            assignedCaseIds=i.get("assignedCaseIds", []),
            inviteUrl=f"/?invitation={i['token']}",
            invitationUrl=f"/?invitation={i['token']}",
            createdAt=i["createdAt"],
            expiresAt=i["expiresAt"],
            isUsed=i["isUsed"],
            isExpired=i["isExpired"],
        )
        for i in invites
    ]


@router.delete("/invitations/{token}", status_code=status.HTTP_200_OK)
def revoke_invitation(
    token: str,
    authorization: Optional[str] = Header(None),
    request: Request = None,
):
    """Administrator-only: revoke an unaccepted invitation."""
    admin = require_role([UserRole.ADMIN])(authorization)
    existing = get_case_store().get_invitation_by_token(token)
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found.")

    get_case_store().revoke_invitation(token)

    get_case_store().log_audit(
        action="DOCTOR_INVITATION_REVOKED",
        resource_type="invitation",
        resource_id=existing["id"],
        user_id=admin.id,
        user_email=admin.email,
        details={"revoked_email": existing["email"]},
        ip_address=request.client.host if request and request.client else None,
    )
    return {"message": "Invitation revoked successfully."}


@router.get("/invitations/verify", response_model=VerifyInvitationResponse)
def verify_invitation(token: str):
    """
    Public endpoint: verify an invitation token before presenting the password-setting screen.
    Returns invitation recipient details without exposing secrets.
    """
    invite = get_case_store().get_invitation_by_token(token)
    if not invite:
        return VerifyInvitationResponse(
            valid=False,
            email="",
            fullName="",
            role=UserRole.DOCTOR,
            message="Invitation link is invalid or has been revoked.",
        )
    if invite["isUsed"]:
        return VerifyInvitationResponse(
            valid=False,
            email=invite["email"],
            fullName=invite["fullName"],
            role=invite["role"],
            message="This invitation has already been used. Please log in with your credentials.",
        )
    if invite["isExpired"]:
        return VerifyInvitationResponse(
            valid=False,
            email=invite["email"],
            fullName=invite["fullName"],
            role=invite["role"],
            message="This invitation has expired. Please contact an administrator for a new invite.",
        )

    return VerifyInvitationResponse(
        valid=True,
        email=invite["email"],
        fullName=invite["fullName"],
        role=invite["role"],
        title=invite.get("title"),
        specialty=invite.get("specialty"),
        organization=invite.get("organization"),
        message="Invitation is valid. Please set your password to activate your account.",
    )


@router.post("/invitations/accept", response_model=LoginResponse)
def accept_invitation(payload: AcceptInvitationRequest, request: Request):
    """
    Public endpoint: accept an invitation and choose a secure password.
    Validates token, securely hashes password, activates account, and returns session token.
    """
    if len(payload.password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must be at least 8 characters long.",
        )

    try:
        user, session_token, expires_at = get_case_store().accept_invitation(
            token=payload.token,
            password=payload.password,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    get_case_store().log_audit(
        action="INVITATION_ACCEPTED",
        resource_type="auth",
        user_id=user.id,
        user_email=user.email,
        details={"role": user.role.value},
        ip_address=request.client.host if request and request.client else None,
    )

    return LoginResponse(
        token=session_token,
        tokenType="Bearer",
        expiresAt=expires_at,
        user=user,
    )


# ================= Audit Logs =================

@router.get("/audit-logs", response_model=List[AuditLogRecord])
def get_audit_logs(limit: int = 100, authorization: Optional[str] = Header(None)):
    """Administrator-only: view tamper-evident security audit logs."""
    require_role([UserRole.ADMIN])(authorization)
    return get_case_store().list_audit_logs(limit=min(limit, 500))
