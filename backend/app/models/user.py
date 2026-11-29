"""
User, Authentication, Invitation, and Audit Models for ShoulderTwin.
"""

from enum import Enum
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, EmailStr, Field


class UserRole(str, Enum):
    DOCTOR = "doctor"
    RESEARCHER = "researcher"
    ADMIN = "admin"


class UserBase(BaseModel):
    email: str
    fullName: str
    role: UserRole
    title: Optional[str] = None
    specialty: Optional[str] = None
    organization: Optional[str] = None
    isActive: bool = True


class UserProfile(UserBase):
    id: str
    createdAt: str
    lastLoginAt: Optional[str] = None


class UserCreateRequest(BaseModel):
    email: str
    password: str = Field(..., min_length=8, description="Password must be at least 8 characters")
    fullName: str
    role: UserRole = UserRole.DOCTOR
    title: Optional[str] = "MD, FRCS"
    specialty: Optional[str] = "Orthopedic Surgery"
    organization: Optional[str] = "Department of Orthopedic Surgery"


class UpdateUserRequest(BaseModel):
    fullName: Optional[str] = None
    title: Optional[str] = None
    specialty: Optional[str] = None
    organization: Optional[str] = None
    role: Optional[UserRole] = None
    isActive: Optional[bool] = None


class UpdateUserStatusRequest(BaseModel):
    isActive: bool


class AssignCasesRequest(BaseModel):
    caseIds: List[str] = Field(default_factory=list)


class InvitationCreateRequest(BaseModel):
    email: str
    fullName: str
    role: UserRole = UserRole.DOCTOR
    title: Optional[str] = "MD, FRCS (Tr & Orth)"
    specialty: Optional[str] = "Shoulder & Elbow Surgery"
    organization: Optional[str] = "Department of Orthopedic Surgery"
    assignedCaseIds: List[str] = Field(default_factory=list)
    expiresInHours: int = 48


class InvitationResponse(BaseModel):
    id: str
    token: str
    email: str
    fullName: str
    role: UserRole
    title: Optional[str] = None
    specialty: Optional[str] = None
    organization: Optional[str] = None
    assignedCaseIds: List[str] = Field(default_factory=list)
    inviteUrl: Optional[str] = None
    invitationUrl: Optional[str] = None
    createdAt: str
    expiresAt: str
    isUsed: bool
    isExpired: bool = False


class AcceptInvitationRequest(BaseModel):
    token: str
    password: str = Field(..., min_length=8, description="Password must be at least 8 characters")


class VerifyInvitationResponse(BaseModel):
    valid: bool
    email: str
    fullName: str
    role: UserRole
    title: Optional[str] = None
    specialty: Optional[str] = None
    organization: Optional[str] = None
    message: str


class LoginRequest(BaseModel):
    email: str
    password: str


class LoginResponse(BaseModel):
    token: str
    tokenType: str = "Bearer"
    expiresAt: str
    user: UserProfile


class ForgotPasswordRequest(BaseModel):
    email: str


class ForgotPasswordResponse(BaseModel):
    message: str


class ResetPasswordRequest(BaseModel):
    resetToken: str
    newPassword: str = Field(..., min_length=8)


class ChangePasswordRequest(BaseModel):
    currentPassword: str
    newPassword: str = Field(..., min_length=8)


class AuditLogRecord(BaseModel):
    id: str
    userId: Optional[str] = None
    userEmail: Optional[str] = None
    action: str
    resourceType: str
    resourceId: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)
    ipAddress: Optional[str] = None
    createdAt: str
