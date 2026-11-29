/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

export type UserRole = 'doctor' | 'researcher' | 'admin';

export interface UserProfile {
  id: string;
  email: string;
  fullName: string;
  role: UserRole;
  title?: string;
  specialty?: string;
  organization?: string;
  isActive: boolean;
  createdAt: string;
  lastLoginAt?: string | null;
}

export interface LoginResponse {
  token: string;
  tokenType: string;
  expiresAt: string;
  user: UserProfile;
}

export interface AuditLogRecord {
  id: string;
  userId?: string | null;
  userEmail?: string | null;
  action: string;
  resourceType: string;
  resourceId?: string | null;
  details: Record<string, any>;
  ipAddress?: string | null;
  createdAt: string;
}

export interface InvitationCreateRequest {
  email: string;
  fullName: string;
  role?: UserRole;
  title?: string;
  specialty?: string;
  organization?: string;
  expiresInHours?: number;
  assignedCaseIds?: string[];
}

export interface InvitationResponse {
  id?: string;
  token: string;
  email: string;
  fullName: string;
  role: UserRole;
  title?: string | null;
  specialty?: string | null;
  organization?: string | null;
  invitedByUserId?: string;
  expiresAt: string;
  isUsed: boolean;
  isRevoked?: boolean;
  isExpired?: boolean;
  createdAt: string;
  invitationUrl?: string;
  inviteUrl?: string;
  assignedCaseIds: string[];
}

export interface AcceptInvitationRequest {
  token: string;
  password: string;
  fullName?: string;
  title?: string;
  specialty?: string;
  organization?: string;
}

export interface VerifyInvitationResponse {
  valid: boolean;
  email?: string | null;
  fullName?: string | null;
  role?: string | null;
  title?: string | null;
  specialty?: string | null;
  organization?: string | null;
  message?: string | null;
  error?: string | null;
}

export interface UpdateUserRequest {
  fullName?: string;
  title?: string;
  specialty?: string;
  organization?: string;
  role?: UserRole;
  isActive?: boolean;
}

export interface UpdateUserStatusRequest {
  isActive: boolean;
  reason?: string;
}

export interface AssignCasesRequest {
  caseIds: string[];
}

