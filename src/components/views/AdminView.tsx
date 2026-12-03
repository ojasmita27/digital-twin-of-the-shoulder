/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useEffect, useMemo } from 'react';
import {
  Users,
  UserCheck,
  UserX,
  Mail,
  ShieldAlert,
  ShieldCheck,
  KeyRound,
  FileText,
  Database,
  Plus,
  RefreshCw,
  Search,
  ExternalLink,
  Copy,
  Check,
  CheckCircle2,
  AlertCircle,
  Briefcase,
  Building2,
  Clock,
  Layers,
  Lock,
  X,
  SlidersHorizontal,
  ChevronRight,
  Sparkles,
} from 'lucide-react';
import {
  UserProfile,
  UserRole,
  InvitationResponse,
  AuditLogRecord,
  InvitationCreateRequest,
  UpdateUserRequest,
} from '../../types/auth';
import { ResearchCase } from '../../types/case';
import { apiClient } from '../../services/apiClient';
import { useAuth } from '../../context/AuthContext';

interface AdminViewProps {
  cases: ResearchCase[];
  onRefreshCases?: () => void;
}

export const AdminView: React.FC<AdminViewProps> = ({ cases, onRefreshCases }) => {
  const { user: currentUser } = useAuth();

  // Navigation tab inside Admin console
  const [activeTab, setActiveTab] = useState<'users' | 'invitations' | 'assignments' | 'audit' | 'system'>('users');

  // Data states
  const [users, setUsers] = useState<UserProfile[]>([]);
  const [invitations, setInvitations] = useState<InvitationResponse[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditLogRecord[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // Search & Filter
  const [searchQuery, setSearchQuery] = useState('');
  const [roleFilter, setRoleFilter] = useState<'all' | UserRole>('all');
  const [auditFilterAction, setAuditFilterAction] = useState<string>('all');

  // Modals
  const [inviteModalOpen, setInviteModalOpen] = useState(false);
  const [editUserModalOpen, setEditUserModalOpen] = useState(false);
  const [assignModalOpen, setAssignModalOpen] = useState(false);
  const [selectedUser, setSelectedUser] = useState<UserProfile | null>(null);
  const [confirmAction, setConfirmAction] = useState<
    | { kind: 'toggle_user'; user: UserProfile; nextStatus: boolean }
    | { kind: 'revoke_invite'; token: string; email: string }
    | null
  >(null);
  const [isConfirmingAction, setIsConfirmingAction] = useState(false);

  // Invitation Form
  const [inviteEmail, setInviteEmail] = useState('');
  const [inviteFullName, setInviteFullName] = useState('');
  const [inviteTitle, setInviteTitle] = useState('Dr.');
  const [inviteSpecialty, setInviteSpecialty] = useState('Orthopedic Shoulder Surgeon');
  const [inviteOrganization, setInviteOrganization] = useState('');
  const [inviteRole, setInviteRole] = useState<UserRole>('doctor');
  const [inviteAssignedCases, setInviteAssignedCases] = useState<string[]>([]);
  const [createdInvite, setCreatedInvite] = useState<InvitationResponse | null>(null);
  const [copiedLink, setCopiedLink] = useState(false);

  // User Edit Form
  const [editFullName, setEditFullName] = useState('');
  const [editTitle, setEditTitle] = useState('');
  const [editSpecialty, setEditSpecialty] = useState('');
  const [editOrganization, setEditOrganization] = useState('');
  const [editRole, setEditRole] = useState<UserRole>('doctor');

  // Case Assignment Form
  const [selectedDoctorForCases, setSelectedDoctorForCases] = useState<UserProfile | null>(null);
  const [assignedCaseIds, setAssignedCaseIds] = useState<string[]>([]);

  // Fetch initial data
  const fetchData = async () => {
    setIsLoading(true);
    setErrorMsg(null);
    try {
      const [usersRes, invitesRes, auditRes] = await Promise.all([
        apiClient.listUsers(),
        apiClient.listInvitations(),
        apiClient.getAuditLogs(150),
      ]);

      if (usersRes.data) setUsers(usersRes.data);
      if (invitesRes.data) setInvitations(invitesRes.data);
      if (auditRes.data) setAuditLogs(auditRes.data);

      if (usersRes.error) {
        setErrorMsg(usersRes.error);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to retrieve administrative data.');
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    fetchData();
  }, []);

  // Filtered users
  const filteredUsers = useMemo(() => {
    return users.filter((u) => {
      const matchesSearch =
        u.fullName.toLowerCase().includes(searchQuery.toLowerCase()) ||
        u.email.toLowerCase().includes(searchQuery.toLowerCase()) ||
        (u.specialty && u.specialty.toLowerCase().includes(searchQuery.toLowerCase())) ||
        (u.organization && u.organization.toLowerCase().includes(searchQuery.toLowerCase()));
      const matchesRole = roleFilter === 'all' || u.role === roleFilter;
      return matchesSearch && matchesRole;
    });
  }, [users, searchQuery, roleFilter]);

  // Filtered audit logs
  const filteredAuditLogs = useMemo(() => {
    return auditLogs.filter((log) => {
      const matchesAction = auditFilterAction === 'all' || log.action === auditFilterAction;
      const matchesSearch =
        !searchQuery ||
        (log.userEmail && log.userEmail.toLowerCase().includes(searchQuery.toLowerCase())) ||
        log.action.toLowerCase().includes(searchQuery.toLowerCase()) ||
        (log.resourceId && log.resourceId.toLowerCase().includes(searchQuery.toLowerCase()));
      return matchesAction && matchesSearch;
    });
  }, [auditLogs, auditFilterAction, searchQuery]);

  // Handlers
  const handleToggleUserStatus = (user: UserProfile) => {
    setConfirmAction({
      kind: 'toggle_user',
      user,
      nextStatus: !user.isActive,
    });
  };

  const handleOpenEditUser = (user: UserProfile) => {
    setSelectedUser(user);
    setEditFullName(user.fullName);
    setEditTitle(user.title || '');
    setEditSpecialty(user.specialty || '');
    setEditOrganization(user.organization || '');
    setEditRole(user.role);
    setEditUserModalOpen(true);
  };

  const handleSaveUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedUser) return;

    const res = await apiClient.updateUser(selectedUser.id, {
      fullName: editFullName,
      title: editTitle,
      specialty: editSpecialty,
      organization: editOrganization,
      role: editRole,
    });

    if (res.data) {
      setEditUserModalOpen(false);
      setSuccessMsg(`User ${editFullName} updated successfully.`);
      setTimeout(() => setSuccessMsg(null), 3000);
      fetchData();
    } else {
      setErrorMsg(res.error || 'Failed to update user.');
    }
  };

  const handleCreateInvitation = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMsg(null);
    const payload: InvitationCreateRequest = {
      email: inviteEmail.trim().toLowerCase(),
      fullName: inviteFullName.trim(),
      role: inviteRole,
      title: inviteTitle.trim(),
      specialty: inviteSpecialty.trim(),
      organization: inviteOrganization.trim(),
      assignedCaseIds: inviteAssignedCases,
      expiresInHours: 72,
    };

    const res = await apiClient.createInvitation(payload);
    if (res.data) {
      setCreatedInvite(res.data);
      fetchData();
    } else {
      setErrorMsg(res.error || 'Failed to generate invitation.');
    }
  };

  const handleRevokeInvitation = (token: string, email: string) => {
    setConfirmAction({ kind: 'revoke_invite', token, email });
  };

  const handleConfirmAction = async () => {
    if (!confirmAction) return;
    setIsConfirmingAction(true);
    try {
      if (confirmAction.kind === 'toggle_user') {
        const { user, nextStatus } = confirmAction;
        const res = await apiClient.updateUserStatus(user.id, {
          isActive: nextStatus,
          reason: nextStatus ? 'Re-activated by administrator' : 'Deactivated by administrator',
        });
        if (res.data) {
          setSuccessMsg(`User status updated for ${user.fullName}`);
          setTimeout(() => setSuccessMsg(null), 3000);
          fetchData();
        } else {
          setErrorMsg(res.error || 'Failed to update user status.');
        }
      } else {
        const { token, email } = confirmAction;
        const res = await apiClient.revokeInvitation(token);
        if (res.data) {
          setSuccessMsg(`Invitation for ${email} revoked.`);
          setTimeout(() => setSuccessMsg(null), 3000);
          fetchData();
        } else {
          setErrorMsg(res.error || 'Failed to revoke invitation.');
        }
      }
      setConfirmAction(null);
    } finally {
      setIsConfirmingAction(false);
    }
  };

  const handleOpenCaseAssignment = (user: UserProfile) => {
    setSelectedDoctorForCases(user);
    // Find cases currently assigned to this doctor
    const currentAssigned = cases
      .filter((c) => (c.assignedDoctorIds || []).includes(user.id))
      .map((c) => c.id);
    setAssignedCaseIds(currentAssigned);
    setAssignModalOpen(true);
  };

  const handleSaveCaseAssignment = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedDoctorForCases) return;

    const res = await apiClient.assignCasesToDoctor(selectedDoctorForCases.id, assignedCaseIds);
    if (res.data) {
      setAssignModalOpen(false);
      setSuccessMsg(`Cases assigned to ${selectedDoctorForCases.fullName} successfully.`);
      setTimeout(() => setSuccessMsg(null), 3000);
      onRefreshCases?.();
      fetchData();
    } else {
      setErrorMsg(res.error || 'Failed to update case assignments.');
    }
  };

  const getFullInvitationUrl = (inv: InvitationResponse) => {
    const rawUrl = inv.invitationUrl || inv.inviteUrl || '';
    if (rawUrl.startsWith('http://') || rawUrl.startsWith('https://')) {
      return rawUrl;
    }
    const origin = typeof window !== 'undefined' ? window.location.origin : '';
    const path = rawUrl.startsWith('/') ? rawUrl : `/${rawUrl}`;
    return `${origin}${path || `/?invitation=${encodeURIComponent(inv.token)}`}`;
  };

  const handleCopyLink = (url: string) => {
    navigator.clipboard.writeText(url);
    setCopiedLink(true);
    setTimeout(() => setCopiedLink(false), 2500);
  };

  const stats = useMemo(() => {
    const totalUsers = users.length;
    const doctors = users.filter((u) => u.role === 'doctor').length;
    const activeInvitations = invitations.filter((i) => !i.isUsed && !i.isRevoked).length;
    const totalLogs = auditLogs.length;
    return { totalUsers, doctors, activeInvitations, totalLogs };
  }, [users, invitations, auditLogs]);

  return (
    <div className="flex-1 flex flex-col h-full bg-slate-50 dark:bg-slate-950 overflow-hidden">
      {/* Header */}
      <div className="bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 px-6 py-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2.5">
              <div className="w-8 h-8 rounded-lg bg-teal-50 dark:bg-teal-950/60 border border-teal-200 dark:border-teal-800 flex items-center justify-center text-teal-700 dark:text-teal-400">
                <ShieldCheck className="w-4 h-4" />
              </div>
              <div>
                <h1 className="text-lg font-bold text-slate-900 dark:text-slate-100 flex items-center gap-2">
                  <span>Administration & Access Control</span>
                  <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-teal-100 dark:bg-teal-900/60 text-teal-800 dark:text-teal-200 border border-teal-200 dark:border-teal-800">
                    Production RBAC
                  </span>
                </h1>
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  Manage physician accounts, secure doctor onboarding invitations, case permissions, and audit compliance.
                </p>
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2.5">
            <button
              onClick={fetchData}
              disabled={isLoading}
              className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-800 text-xs font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors flex items-center gap-1.5"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? 'animate-spin' : ''}`} />
              <span>Refresh</span>
            </button>

            <button
              onClick={() => {
                setCreatedInvite(null);
                setInviteEmail('');
                setInviteFullName('');
                setInviteAssignedCases([]);
                setInviteModalOpen(true);
              }}
              className="px-3.5 py-1.5 rounded-lg bg-teal-700 hover:bg-teal-800 text-white text-xs font-semibold shadow-xs transition-colors flex items-center gap-1.5 cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>Invite Doctor</span>
            </button>
          </div>
        </div>

        {/* Global Notifications */}
        {errorMsg && (
          <div className="mt-3 p-3 rounded-lg bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-800 text-xs text-rose-700 dark:text-rose-300 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <AlertCircle className="w-4 h-4 shrink-0" />
              <span>{errorMsg}</span>
            </div>
            <button onClick={() => setErrorMsg(null)} className="text-rose-500 hover:text-rose-700">
              <X className="w-4 h-4" />
            </button>
          </div>
        )}

        {successMsg && (
          <div className="mt-3 p-3 rounded-lg bg-emerald-50 dark:bg-emerald-950/40 border border-emerald-200 dark:border-emerald-800 text-xs text-emerald-700 dark:text-emerald-300 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <CheckCircle2 className="w-4 h-4 shrink-0" />
              <span>{successMsg}</span>
            </div>
            <button onClick={() => setSuccessMsg(null)} className="text-emerald-500 hover:text-emerald-700">
              <X className="w-4 h-4" />
            </button>
          </div>
        )}

        {/* KPI Summary Cards */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mt-4">
          <div className="bg-slate-50 dark:bg-slate-800/50 p-3 rounded-xl border border-slate-200/80 dark:border-slate-800">
            <div className="text-[11px] font-medium text-slate-500 dark:text-slate-400">Total Users</div>
            <div className="text-lg font-bold text-slate-900 dark:text-slate-100 mt-0.5">{stats.totalUsers}</div>
          </div>
          <div className="bg-slate-50 dark:bg-slate-800/50 p-3 rounded-xl border border-slate-200/80 dark:border-slate-800">
            <div className="text-[11px] font-medium text-slate-500 dark:text-slate-400">Active Doctors</div>
            <div className="text-lg font-bold text-teal-700 dark:text-teal-400 mt-0.5">{stats.doctors}</div>
          </div>
          <div className="bg-slate-50 dark:bg-slate-800/50 p-3 rounded-xl border border-slate-200/80 dark:border-slate-800">
            <div className="text-[11px] font-medium text-slate-500 dark:text-slate-400">Pending Invitations</div>
            <div className="text-lg font-bold text-amber-600 dark:text-amber-400 mt-0.5">{stats.activeInvitations}</div>
          </div>
          <div className="bg-slate-50 dark:bg-slate-800/50 p-3 rounded-xl border border-slate-200/80 dark:border-slate-800">
            <div className="text-[11px] font-medium text-slate-500 dark:text-slate-400">Compliance Audit Logs</div>
            <div className="text-lg font-bold text-slate-900 dark:text-slate-100 mt-0.5">{stats.totalLogs}</div>
          </div>
        </div>

        {/* Tab Navigation */}
        <div className="flex items-center gap-1 mt-4 border-b border-slate-100 dark:border-slate-800">
          <button
            onClick={() => setActiveTab('users')}
            className={`px-3 py-2 text-xs font-semibold border-b-2 transition-colors flex items-center gap-2 ${
              activeTab === 'users'
                ? 'border-teal-600 text-teal-700 dark:text-teal-400'
                : 'border-transparent text-slate-500 hover:text-slate-800 dark:hover:text-slate-200'
            }`}
          >
            <Users className="w-3.5 h-3.5" />
            <span>Users & Roles ({users.length})</span>
          </button>

          <button
            onClick={() => setActiveTab('invitations')}
            className={`px-3 py-2 text-xs font-semibold border-b-2 transition-colors flex items-center gap-2 ${
              activeTab === 'invitations'
                ? 'border-teal-600 text-teal-700 dark:text-teal-400'
                : 'border-transparent text-slate-500 hover:text-slate-800 dark:hover:text-slate-200'
            }`}
          >
            <Mail className="w-3.5 h-3.5" />
            <span>Doctor Invitations ({invitations.length})</span>
          </button>

          <button
            onClick={() => setActiveTab('assignments')}
            className={`px-3 py-2 text-xs font-semibold border-b-2 transition-colors flex items-center gap-2 ${
              activeTab === 'assignments'
                ? 'border-teal-600 text-teal-700 dark:text-teal-400'
                : 'border-transparent text-slate-500 hover:text-slate-800 dark:hover:text-slate-200'
            }`}
          >
            <Layers className="w-3.5 h-3.5" />
            <span>Patient Case Assignments</span>
          </button>

          <button
            onClick={() => setActiveTab('audit')}
            className={`px-3 py-2 text-xs font-semibold border-b-2 transition-colors flex items-center gap-2 ${
              activeTab === 'audit'
                ? 'border-teal-600 text-teal-700 dark:text-teal-400'
                : 'border-transparent text-slate-500 hover:text-slate-800 dark:hover:text-slate-200'
            }`}
          >
            <FileText className="w-3.5 h-3.5" />
            <span>Security Audit Logs ({auditLogs.length})</span>
          </button>

          <button
            onClick={() => setActiveTab('system')}
            className={`px-3 py-2 text-xs font-semibold border-b-2 transition-colors flex items-center gap-2 ${
              activeTab === 'system'
                ? 'border-teal-600 text-teal-700 dark:text-teal-400'
                : 'border-transparent text-slate-500 hover:text-slate-800 dark:hover:text-slate-200'
            }`}
          >
            <Database className="w-3.5 h-3.5" />
            <span>Storage & Database Health</span>
          </button>
        </div>
      </div>

      {/* Main Tab Content */}
      <div className="flex-1 p-6 overflow-y-auto">
        {/* TAB 1: USERS & ROLES */}
        {activeTab === 'users' && (
          <div className="space-y-4">
            {/* Filter bar */}
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 bg-white dark:bg-slate-900 p-3 rounded-xl border border-slate-200 dark:border-slate-800">
              <div className="relative flex-1 max-w-sm">
                <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Search user by name, email, specialty..."
                  className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg pl-9 pr-3 py-1.5 text-xs text-slate-900 dark:text-slate-100 placeholder:text-slate-400 focus:outline-hidden focus:border-teal-500"
                />
              </div>

              <div className="flex items-center gap-2">
                <span className="text-xs text-slate-500 dark:text-slate-400 font-medium">Role:</span>
                {(['all', 'doctor', 'researcher', 'admin'] as const).map((r) => (
                  <button
                    key={r}
                    onClick={() => setRoleFilter(r)}
                    className={`px-2.5 py-1 rounded-md text-[11px] font-semibold transition-colors capitalize ${
                      roleFilter === r
                        ? 'bg-teal-700 text-white'
                        : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400 hover:bg-slate-200'
                    }`}
                  >
                    {r}
                  </button>
                ))}
              </div>
            </div>

            {/* Users Table */}
            <div className="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 overflow-hidden shadow-xs">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-slate-50 dark:bg-slate-800/60 text-slate-600 dark:text-slate-400 font-semibold border-b border-slate-200 dark:border-slate-800">
                    <tr>
                      <th className="px-4 py-3">Clinician / User</th>
                      <th className="px-4 py-3">Role</th>
                      <th className="px-4 py-3">Specialty & Org</th>
                      <th className="px-4 py-3">Status</th>
                      <th className="px-4 py-3">Last Login</th>
                      <th className="px-4 py-3 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                    {filteredUsers.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="px-4 py-8 text-center text-slate-500">
                          No users found matching query.
                        </td>
                      </tr>
                    ) : (
                      filteredUsers.map((u) => {
                        const isSelf = currentUser?.id === u.id;
                        return (
                          <tr key={u.id} className="hover:bg-slate-50/60 dark:hover:bg-slate-800/40 transition-colors">
                            <td className="px-4 py-3">
                              <div className="font-semibold text-slate-900 dark:text-slate-100 flex items-center gap-1.5">
                                <span>{u.fullName}</span>
                                {u.title && <span className="text-slate-400 font-normal">({u.title})</span>}
                                {isSelf && (
                                  <span className="text-[10px] px-1.5 py-0.2 rounded-sm bg-teal-100 dark:bg-teal-900 text-teal-800 dark:text-teal-200 font-medium">
                                    You
                                  </span>
                                )}
                              </div>
                              <div className="text-[11px] text-slate-500 font-mono">{u.email}</div>
                            </td>
                            <td className="px-4 py-3">
                              <span
                                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold uppercase tracking-wider ${
                                  u.role === 'admin'
                                    ? 'bg-purple-50 dark:bg-purple-950/40 text-purple-700 dark:text-purple-300 border border-purple-200 dark:border-purple-800'
                                    : u.role === 'doctor'
                                    ? 'bg-teal-50 dark:bg-teal-950/40 text-teal-700 dark:text-teal-300 border border-teal-200 dark:border-teal-800'
                                    : 'bg-blue-50 dark:bg-blue-950/40 text-blue-700 dark:text-blue-300 border border-blue-200 dark:border-blue-800'
                                }`}
                              >
                                {u.role === 'admin' ? <ShieldAlert className="w-2.5 h-2.5" /> : <ShieldCheck className="w-2.5 h-2.5" />}
                                <span>{u.role}</span>
                              </span>
                            </td>
                            <td className="px-4 py-3">
                              <div className="text-slate-700 dark:text-slate-300 font-medium">
                                {u.specialty || 'General Orthopedics'}
                              </div>
                              <div className="text-[11px] text-slate-400">
                                {u.organization || 'ShoulderTwin Medical'}
                              </div>
                            </td>
                            <td className="px-4 py-3">
                              {u.isActive ? (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800">
                                  <UserCheck className="w-2.5 h-2.5" />
                                  <span>Active</span>
                                </span>
                              ) : (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-rose-50 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-800">
                                  <UserX className="w-2.5 h-2.5" />
                                  <span>Deactivated</span>
                                </span>
                              )}
                            </td>
                            <td className="px-4 py-3 text-slate-500 font-mono text-[11px]">
                              {u.lastLoginAt ? new Date(u.lastLoginAt).toLocaleString() : 'Never'}
                            </td>
                            <td className="px-4 py-3 text-right">
                              <div className="inline-flex items-center gap-1.5">
                                {u.role === 'doctor' && (
                                  <button
                                    onClick={() => handleOpenCaseAssignment(u)}
                                    className="px-2 py-1 rounded-md text-[11px] font-medium bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 text-slate-700 dark:text-slate-300 transition-colors"
                                    title="Assign Cases to Doctor"
                                  >
                                    Cases
                                  </button>
                                )}

                                <button
                                  onClick={() => handleOpenEditUser(u)}
                                  className="px-2 py-1 rounded-md text-[11px] font-medium bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 text-slate-700 dark:text-slate-300 transition-colors"
                                >
                                  Edit
                                </button>

                                {!isSelf && (
                                  <button
                                    onClick={() => handleToggleUserStatus(u)}
                                    className={`px-2 py-1 rounded-md text-[11px] font-medium transition-colors ${
                                      u.isActive
                                        ? 'bg-rose-50 dark:bg-rose-950/40 text-rose-700 hover:bg-rose-100'
                                        : 'bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 hover:bg-emerald-100'
                                    }`}
                                  >
                                    {u.isActive ? 'Deactivate' : 'Activate'}
                                  </button>
                                )}
                              </div>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {/* TAB 2: INVITATIONS */}
        {activeTab === 'invitations' && (
          <div className="space-y-4">
            <div className="flex items-center justify-between bg-white dark:bg-slate-900 p-3 rounded-xl border border-slate-200 dark:border-slate-800">
              <div className="text-xs text-slate-500">
                Single-use cryptographically signed invitation tokens with automatic 72h expiration.
              </div>
              <button
                onClick={() => setInviteModalOpen(true)}
                className="px-3 py-1.5 rounded-lg bg-teal-700 hover:bg-teal-800 text-white text-xs font-semibold flex items-center gap-1.5 shadow-xs transition-colors"
              >
                <Plus className="w-3.5 h-3.5" />
                <span>New Doctor Invitation</span>
              </button>
            </div>

            <div className="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 overflow-hidden shadow-xs">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-slate-50 dark:bg-slate-800/60 text-slate-600 dark:text-slate-400 font-semibold border-b border-slate-200 dark:border-slate-800">
                    <tr>
                      <th className="px-4 py-3">Invitee Details</th>
                      <th className="px-4 py-3">Role</th>
                      <th className="px-4 py-3">Pre-assigned Cases</th>
                      <th className="px-4 py-3">Status</th>
                      <th className="px-4 py-3">Expires At</th>
                      <th className="px-4 py-3 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                    {invitations.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="px-4 py-8 text-center text-slate-500">
                          No invitations registered. Click "New Doctor Invitation" above to onboard a surgeon.
                        </td>
                      </tr>
                    ) : (
                      invitations.map((inv) => {
                        const isExpired = new Date(inv.expiresAt).getTime() < Date.now();
                        const isPending = !inv.isUsed && !inv.isRevoked && !isExpired;

                        return (
                          <tr key={inv.token} className="hover:bg-slate-50/60 dark:hover:bg-slate-800/40 transition-colors">
                            <td className="px-4 py-3">
                              <div className="font-semibold text-slate-900 dark:text-slate-100">
                                {inv.fullName} {inv.title ? `(${inv.title})` : ''}
                              </div>
                              <div className="text-[11px] text-slate-500 font-mono">{inv.email}</div>
                              <div className="text-[10.5px] text-slate-400">{inv.organization || 'ShoulderTwin'}</div>
                            </td>
                            <td className="px-4 py-3 capitalize font-medium text-slate-700 dark:text-slate-300">
                              {inv.role}
                            </td>
                            <td className="px-4 py-3">
                              {inv.assignedCaseIds && inv.assignedCaseIds.length > 0 ? (
                                <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-semibold bg-teal-50 dark:bg-teal-950/40 text-teal-700 dark:text-teal-300">
                                  {inv.assignedCaseIds.length} case(s)
                                </span>
                              ) : (
                                <span className="text-slate-400 text-[11px]">None</span>
                              )}
                            </td>
                            <td className="px-4 py-3">
                              {inv.isUsed ? (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-emerald-50 text-emerald-700 border border-emerald-200">
                                  <Check className="w-2.5 h-2.5" />
                                  <span>Accepted</span>
                                </span>
                              ) : inv.isRevoked ? (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-slate-100 text-slate-600">
                                  Revoked
                                </span>
                              ) : isExpired ? (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-amber-50 text-amber-700 border border-amber-200">
                                  Expired
                                </span>
                              ) : (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-teal-50 text-teal-700 border border-teal-200">
                                  Pending
                                </span>
                              )}
                            </td>
                            <td className="px-4 py-3 font-mono text-[11px] text-slate-500">
                              {new Date(inv.expiresAt).toLocaleString()}
                            </td>
                            <td className="px-4 py-3 text-right">
                              {isPending && (
                                <div className="inline-flex items-center gap-1.5">
                                  <button
                                    onClick={() => handleCopyLink(getFullInvitationUrl(inv))}
                                    className="px-2 py-1 rounded-md text-[11px] font-medium bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 text-slate-700 dark:text-slate-300 flex items-center gap-1"
                                    title="Copy Invitation Link"
                                  >
                                    <Copy className="w-3 h-3" />
                                    <span>Copy</span>
                                  </button>

                                  <a
                                    href={`mailto:${inv.email}?subject=Invitation to ShoulderTwin Clinical Platform&body=Hello ${encodeURIComponent(inv.fullName)},%0D%0A%0D%0AYou have been invited as an Orthopedic Physician to access ShoulderTwin.%0D%0A%0D%0APlease complete your account onboarding at:%0D%0A${encodeURIComponent(getFullInvitationUrl(inv))}%0D%0A%0D%0AThis link will expire in 72 hours.`}
                                    className="px-2 py-1 rounded-md text-[11px] font-medium bg-teal-50 dark:bg-teal-950/40 text-teal-700 hover:bg-teal-100 flex items-center gap-1"
                                    title="Open Email Client"
                                  >
                                    <Mail className="w-3 h-3" />
                                    <span>Email</span>
                                  </a>

                                  <button
                                    onClick={() => handleRevokeInvitation(inv.token, inv.email)}
                                    className="px-2 py-1 rounded-md text-[11px] font-medium bg-rose-50 text-rose-700 hover:bg-rose-100"
                                  >
                                    Revoke
                                  </button>
                                </div>
                              )}
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {/* TAB 3: CASE ASSIGNMENTS */}
        {activeTab === 'assignments' && (
          <div className="space-y-4">
            <div className="bg-white dark:bg-slate-900 p-4 rounded-xl border border-slate-200 dark:border-slate-800">
              <h3 className="text-xs font-bold text-slate-900 dark:text-slate-100 uppercase tracking-wider mb-1">
                Clinical Multi-Tenancy & Case Access
              </h3>
              <p className="text-xs text-slate-500">
                Doctors only have visibility into cases that they created or that an administrator explicitly assigned to them.
                Demo cases remain accessible to all authorized roles for synthetic reference testing.
              </p>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {users
                .filter((u) => u.role === 'doctor')
                .map((doctor) => {
                  const assigned = cases.filter((c) => (c.assignedDoctorIds || []).includes(doctor.id));
                  const created = cases.filter((c) => c.createdByUserId === doctor.id);

                  return (
                    <div
                      key={doctor.id}
                      className="bg-white dark:bg-slate-900 p-4 rounded-xl border border-slate-200 dark:border-slate-800 space-y-3"
                    >
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2.5">
                          <div className="w-9 h-9 rounded-full bg-teal-50 text-teal-700 font-bold text-xs flex items-center justify-center">
                            {doctor.fullName.slice(0, 2).toUpperCase()}
                          </div>
                          <div>
                            <div className="font-bold text-xs text-slate-900 dark:text-slate-100">
                              {doctor.fullName}
                            </div>
                            <div className="text-[11px] text-slate-500 font-mono">{doctor.email}</div>
                          </div>
                        </div>

                        <button
                          onClick={() => handleOpenCaseAssignment(doctor)}
                          className="px-2.5 py-1 text-xs font-semibold bg-teal-50 dark:bg-teal-950/40 text-teal-700 hover:bg-teal-100 rounded-lg border border-teal-200 dark:border-teal-800"
                        >
                          Modify Cases
                        </button>
                      </div>

                      <div className="text-[11px] text-slate-600 dark:text-slate-400 space-y-1">
                        <div className="flex justify-between">
                          <span>Created Cases:</span>
                          <span className="font-semibold text-slate-900 dark:text-slate-100">{created.length}</span>
                        </div>
                        <div className="flex justify-between">
                          <span>Assigned Cases:</span>
                          <span className="font-semibold text-teal-700 dark:text-teal-400">{assigned.length}</span>
                        </div>
                      </div>

                      <div className="pt-2 border-t border-slate-100 dark:border-slate-800">
                        <div className="text-[10px] font-semibold text-slate-400 uppercase tracking-wider mb-1.5">
                          Assigned Case IDs:
                        </div>
                        {assigned.length === 0 ? (
                          <div className="text-[11px] text-slate-400 italic">No assigned cases.</div>
                        ) : (
                          <div className="flex flex-wrap gap-1.5">
                            {assigned.map((c) => (
                              <span
                                key={c.id}
                                className="px-2 py-0.5 rounded-md bg-slate-100 dark:bg-slate-800 text-slate-800 dark:text-slate-200 text-[10.5px] font-mono"
                              >
                                {c.name || c.id}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
            </div>
          </div>
        )}

        {/* TAB 4: AUDIT LOGS */}
        {activeTab === 'audit' && (
          <div className="space-y-4">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 bg-white dark:bg-slate-900 p-3 rounded-xl border border-slate-200 dark:border-slate-800">
              <div className="text-xs text-slate-500">
                Immutable, append-only security audit trail documenting patient data access, authentication events, and administrative actions.
              </div>

              <div className="flex items-center gap-2">
                <span className="text-xs text-slate-500 font-medium">Action Filter:</span>
                <select
                  value={auditFilterAction}
                  onChange={(e) => setAuditFilterAction(e.target.value)}
                  className="bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-2.5 py-1 text-xs text-slate-900 dark:text-slate-100"
                >
                  <option value="all">All Actions</option>
                  <option value="AUTH_LOGIN">AUTH_LOGIN</option>
                  <option value="AUTH_LOGIN_FAILED">AUTH_LOGIN_FAILED</option>
                  <option value="AUTH_LOGOUT">AUTH_LOGOUT</option>
                  <option value="INVITATION_CREATED">INVITATION_CREATED</option>
                  <option value="INVITATION_ACCEPTED">INVITATION_ACCEPTED</option>
                  <option value="USER_CREATED">USER_CREATED</option>
                  <option value="USER_STATUS_UPDATED">USER_STATUS_UPDATED</option>
                  <option value="CASE_ASSIGNMENTS_UPDATED">CASE_ASSIGNMENTS_UPDATED</option>
                  <option value="CASE_CREATED">CASE_CREATED</option>
                </select>
              </div>
            </div>

            <div className="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 overflow-hidden shadow-xs">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-slate-50 dark:bg-slate-800/60 text-slate-600 dark:text-slate-400 font-semibold border-b border-slate-200 dark:border-slate-800">
                    <tr>
                      <th className="px-4 py-3">Timestamp</th>
                      <th className="px-4 py-3">Action</th>
                      <th className="px-4 py-3">Actor / Email</th>
                      <th className="px-4 py-3">Resource</th>
                      <th className="px-4 py-3">Event Details</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-slate-800 font-mono text-[11px]">
                    {filteredAuditLogs.length === 0 ? (
                      <tr>
                        <td colSpan={5} className="px-4 py-8 text-center text-slate-500 font-sans">
                          No audit log records available.
                        </td>
                      </tr>
                    ) : (
                      filteredAuditLogs.map((log) => {
                        const isAuthFail = log.action.includes('FAILED');
                        return (
                          <tr key={log.id} className="hover:bg-slate-50/60 dark:hover:bg-slate-800/40 transition-colors">
                            <td className="px-4 py-2.5 text-slate-400 whitespace-nowrap">
                              {new Date(log.createdAt).toLocaleString()}
                            </td>
                            <td className="px-4 py-2.5 whitespace-nowrap">
                              <span
                                className={`px-2 py-0.5 rounded-sm text-[10px] font-bold ${
                                  isAuthFail
                                    ? 'bg-rose-50 text-rose-700 border border-rose-200'
                                    : log.action.includes('LOGIN')
                                    ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                    : 'bg-slate-100 text-slate-700'
                                }`}
                              >
                                {log.action}
                              </span>
                            </td>
                            <td className="px-4 py-2.5 text-slate-700 dark:text-slate-300">
                              {log.userEmail || '<anonymous>'}
                            </td>
                            <td className="px-4 py-2.5 text-slate-500">
                              {log.resourceType}:{log.resourceId || 'system'}
                            </td>
                            <td className="px-4 py-2.5 text-slate-600 dark:text-slate-400 font-sans text-[10.5px]">
                              {JSON.stringify(log.details)}
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {/* TAB 5: SYSTEM & DATABASE HEALTH */}
        {activeTab === 'system' && (
          <div className="space-y-4 max-w-3xl">
            <div className="bg-white dark:bg-slate-900 p-5 rounded-xl border border-slate-200 dark:border-slate-800 space-y-4">
              <div className="flex items-center gap-3">
                <div className="w-10 h-10 rounded-xl bg-teal-50 dark:bg-teal-950/60 border border-teal-200 flex items-center justify-center text-teal-700">
                  <Database className="w-5 h-5" />
                </div>
                <div>
                  <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">
                    Database Storage Engine Architecture
                  </h3>
                  <p className="text-xs text-slate-500">
                    Dual-adapter architecture with 100% method and interface parity.
                  </p>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2">
                <div className="p-3.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/50 dark:bg-slate-800/30">
                  <div className="text-xs font-bold text-slate-800 dark:text-slate-200">SQLite Storage Provider</div>
                  <div className="text-[11px] text-slate-500 mt-1">
                    Standard local development file-based store. WAL journal mode, atomic transactions, automatic schema migrations.
                  </div>
                  <div className="mt-3 text-[11px] font-mono text-teal-700 dark:text-teal-400">
                    SqliteCaseStore (Active if DATABASE_URL unset)
                  </div>
                </div>

                <div className="p-3.5 rounded-xl border border-teal-200 dark:border-teal-800 bg-teal-50/30 dark:bg-teal-950/20">
                  <div className="text-xs font-bold text-teal-900 dark:text-teal-200">PostgreSQL (Neon) Provider</div>
                  <div className="text-[11px] text-teal-700 dark:text-teal-400 mt-1">
                    Production cloud relational store. Connection pooling, SSL enforcement, multi-tenant RBAC, repeatable schema migrations.
                  </div>
                  <div className="mt-3 text-[11px] font-mono text-teal-700 dark:text-teal-400">
                    PostgresCaseStore (Active when DATABASE_URL is set)
                  </div>
                </div>
              </div>

              <div className="pt-3 border-t border-slate-100 dark:border-slate-800 text-xs text-slate-600 dark:text-slate-400 space-y-2">
                <div className="font-semibold text-slate-800 dark:text-slate-200">Production Provisioning Guidelines:</div>
                <ul className="list-disc list-inside space-y-1 text-[11.5px]">
                  <li>
                    Set <code className="px-1.5 py-0.5 rounded-sm bg-slate-100 font-mono text-slate-800">INITIAL_ADMIN_EMAIL</code> and <code className="px-1.5 py-0.5 rounded-sm bg-slate-100 font-mono text-slate-800">INITIAL_ADMIN_PASSWORD</code> in Render environment variables.
                  </li>
                  <li>
                    The backend bootstraps the initial Administrator idempotently without resetting passwords on subsequent restarts.
                  </li>
                  <li>
                    When switching from SQLite to Neon PostgreSQL, run <code className="px-1.5 py-0.5 rounded-sm bg-slate-100 font-mono text-slate-800">migrate_sqlite_to_postgres.py</code> to migrate existing accounts, DICOM records, and versions.
                  </li>
                </ul>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* MODAL 1: INVITE DOCTOR MODAL */}
      {inviteModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-xs select-none">
          <div className="relative w-full max-w-lg bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl shadow-2xl p-6 overflow-hidden">
            <button
              onClick={() => setInviteModalOpen(false)}
              className="absolute top-4 right-4 p-1.5 text-slate-400 hover:text-slate-700 rounded-lg"
            >
              <X className="w-4 h-4" />
            </button>

            {!createdInvite ? (
              <div>
                <div className="flex items-center gap-2 mb-1">
                  <div className="w-7 h-7 rounded-lg bg-teal-50 text-teal-700 flex items-center justify-center">
                    <Mail className="w-3.5 h-3.5" />
                  </div>
                  <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">
                    Invite Orthopedic Physician
                  </h2>
                </div>
                <p className="text-xs text-slate-500 mb-4">
                  Generates an expiring, single-use onboarding token. The physician will establish their own secure password.
                </p>

                <form onSubmit={handleCreateInvitation} className="space-y-3">
                  <div>
                    <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                      Physician Email *
                    </label>
                    <input
                      type="email"
                      required
                      value={inviteEmail}
                      onChange={(e) => setInviteEmail(e.target.value)}
                      placeholder="surgeon@hospital.org"
                      className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 text-xs font-mono"
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                        Full Name *
                      </label>
                      <input
                        type="text"
                        required
                        value={inviteFullName}
                        onChange={(e) => setInviteFullName(e.target.value)}
                        placeholder="Dr. Rajesh Patel"
                        className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 text-xs"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                        Title
                      </label>
                      <input
                        type="text"
                        value={inviteTitle}
                        onChange={(e) => setInviteTitle(e.target.value)}
                        placeholder="MD, FRCSC"
                        className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 text-xs"
                      />
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                        Specialty
                      </label>
                      <input
                        type="text"
                        value={inviteSpecialty}
                        onChange={(e) => setInviteSpecialty(e.target.value)}
                        placeholder="Shoulder & Elbow Surgery"
                        className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 text-xs"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                        Hospital / Organization
                      </label>
                      <input
                        type="text"
                        value={inviteOrganization}
                        onChange={(e) => setInviteOrganization(e.target.value)}
                        placeholder="University Orthopedic Institute"
                        className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 text-xs"
                      />
                    </div>
                  </div>

                  <div>
                    <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                      Platform Role
                    </label>
                    <select
                      value={inviteRole}
                      onChange={(e) => setInviteRole(e.target.value as UserRole)}
                      className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 text-xs"
                    >
                      <option value="doctor">Doctor (Clinical Workspaces & Assigned Cases)</option>
                      <option value="researcher">Researcher (Datasets & Morphometrics)</option>
                      <option value="admin">Administrator (Full Access & User Management)</option>
                    </select>
                  </div>

                  <div>
                    <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                      Initial Case Assignments (Optional)
                    </label>
                    <div className="max-h-28 overflow-y-auto border border-slate-200 dark:border-slate-800 rounded-lg p-2 space-y-1 bg-slate-50 dark:bg-slate-950 text-xs">
                      {cases.length === 0 ? (
                        <div className="text-slate-400">No cases available to assign.</div>
                      ) : (
                        cases.map((c) => (
                          <label key={c.id} className="flex items-center gap-2 cursor-pointer hover:bg-slate-100 dark:hover:bg-slate-800 p-1 rounded">
                            <input
                              type="checkbox"
                              checked={inviteAssignedCases.includes(c.id)}
                              onChange={(e) => {
                                if (e.target.checked) {
                                  setInviteAssignedCases([...inviteAssignedCases, c.id]);
                                } else {
                                  setInviteAssignedCases(inviteAssignedCases.filter((id) => id !== c.id));
                                }
                              }}
                              className="rounded text-teal-600"
                            />
                            <span className="font-medium text-slate-800 dark:text-slate-200">{c.name || c.id}</span>
                            <span className="text-[10px] text-slate-400 font-mono">({c.id})</span>
                          </label>
                        ))
                      )}
                    </div>
                  </div>

                  <div className="flex gap-2 pt-3">
                    <button
                      type="button"
                      onClick={() => setInviteModalOpen(false)}
                      className="flex-1 py-2 text-xs text-slate-600 border border-slate-200 rounded-lg"
                    >
                      Cancel
                    </button>
                    <button
                      type="submit"
                      className="flex-1 py-2 text-xs font-semibold bg-teal-700 text-white rounded-lg hover:bg-teal-800 cursor-pointer"
                    >
                      Generate Secure Invitation
                    </button>
                  </div>
                </form>
              </div>
            ) : (
              /* Invitation Result */
              <div className="space-y-4">
                <div className="flex items-center gap-2 text-emerald-700 dark:text-emerald-400">
                  <CheckCircle2 className="w-5 h-5" />
                  <h3 className="text-base font-bold text-slate-900 dark:text-slate-100">
                    Invitation Link Generated
                  </h3>
                </div>

                <p className="text-xs text-slate-600 dark:text-slate-400 leading-relaxed">
                  A single-use onboarding URL has been issued for <strong>{createdInvite.fullName}</strong> ({createdInvite.email}).
                  This token expires in 72 hours.
                </p>

                <div className="bg-slate-50 dark:bg-slate-950 p-3 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
                  <div className="text-[10px] font-semibold text-slate-400 uppercase tracking-wider">
                    Copy Invitation URL:
                  </div>
                  <div className="flex items-center gap-2">
                    <input
                      type="text"
                      readOnly
                      value={getFullInvitationUrl(createdInvite)}
                      className="flex-1 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg px-2.5 py-1.5 text-[11px] font-mono text-slate-700 dark:text-slate-300 select-all"
                    />
                    <button
                      onClick={() => handleCopyLink(getFullInvitationUrl(createdInvite))}
                      className="px-3 py-1.5 bg-teal-700 hover:bg-teal-800 text-white rounded-lg text-xs font-medium flex items-center gap-1.5"
                    >
                      {copiedLink ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                      <span>{copiedLink ? 'Copied!' : 'Copy'}</span>
                    </button>
                  </div>
                </div>

                <div className="flex gap-2 pt-2">
                  <a
                    href={`mailto:${createdInvite.email}?subject=Invitation to ShoulderTwin Clinical Platform&body=Hello ${encodeURIComponent(createdInvite.fullName)},%0D%0A%0D%0AYou have been invited as an Orthopedic Physician to access ShoulderTwin.%0D%0A%0D%0APlease complete your account onboarding at:%0D%0A${encodeURIComponent(getFullInvitationUrl(createdInvite))}%0D%0A%0D%0AThis link will expire in 72 hours.`}
                    className="flex-1 py-2 text-xs font-semibold bg-teal-50 dark:bg-teal-950/40 text-teal-700 hover:bg-teal-100 rounded-lg border border-teal-200 flex items-center justify-center gap-1.5"
                  >
                    <Mail className="w-3.5 h-3.5" />
                    <span>Send via Email Client</span>
                  </a>

                  <button
                    onClick={() => {
                      setCreatedInvite(null);
                      setInviteModalOpen(false);
                    }}
                    className="px-4 py-2 text-xs font-medium text-slate-600 border border-slate-200 rounded-lg"
                  >
                    Done
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* MODAL 2: EDIT USER ROLE / DETAILS */}
      {editUserModalOpen && selectedUser && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-xs select-none">
          <div className="relative w-full max-w-md bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl shadow-2xl p-6 overflow-hidden">
            <button
              onClick={() => setEditUserModalOpen(false)}
              className="absolute top-4 right-4 p-1.5 text-slate-400 hover:text-slate-700 rounded-lg"
            >
              <X className="w-4 h-4" />
            </button>

            <h2 className="text-base font-bold text-slate-900 dark:text-slate-100 mb-1">
              Edit User Profile & Role
            </h2>
            <p className="text-xs text-slate-500 mb-4">{selectedUser.email}</p>

            <form onSubmit={handleSaveUser} className="space-y-3">
              <div>
                <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                  Full Name
                </label>
                <input
                  type="text"
                  required
                  value={editFullName}
                  onChange={(e) => setEditFullName(e.target.value)}
                  className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 text-xs"
                />
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                    Title
                  </label>
                  <input
                    type="text"
                    value={editTitle}
                    onChange={(e) => setEditTitle(e.target.value)}
                    className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 text-xs"
                  />
                </div>

                <div>
                  <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                    Role
                  </label>
                  <select
                    value={editRole}
                    onChange={(e) => setEditRole(e.target.value as UserRole)}
                    disabled={selectedUser.id === currentUser?.id}
                    className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 text-xs capitalize"
                  >
                    <option value="doctor">Doctor</option>
                    <option value="researcher">Researcher</option>
                    <option value="admin">Admin</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                  Specialty
                </label>
                <input
                  type="text"
                  value={editSpecialty}
                  onChange={(e) => setEditSpecialty(e.target.value)}
                  className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 text-xs"
                />
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">
                  Organization
                </label>
                <input
                  type="text"
                  value={editOrganization}
                  onChange={(e) => setEditOrganization(e.target.value)}
                  className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg px-3 py-1.5 text-xs"
                />
              </div>

              <div className="flex gap-2 pt-3">
                <button
                  type="button"
                  onClick={() => setEditUserModalOpen(false)}
                  className="flex-1 py-2 text-xs text-slate-600 border border-slate-200 rounded-lg"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="flex-1 py-2 text-xs font-semibold bg-teal-700 text-white rounded-lg hover:bg-teal-800 cursor-pointer"
                >
                  Save Changes
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* MODAL 3: ASSIGN CASES TO DOCTOR */}
      {assignModalOpen && selectedDoctorForCases && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-xs select-none">
          <div className="relative w-full max-w-lg bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl shadow-2xl p-6 overflow-hidden">
            <button
              onClick={() => setAssignModalOpen(false)}
              className="absolute top-4 right-4 p-1.5 text-slate-400 hover:text-slate-700 rounded-lg"
            >
              <X className="w-4 h-4" />
            </button>

            <h2 className="text-base font-bold text-slate-900 dark:text-slate-100 mb-1">
              Assign Cases to {selectedDoctorForCases.fullName}
            </h2>
            <p className="text-xs text-slate-500 mb-4">
              Select which clinical research cases this physician is permitted to review, plan, and analyze.
            </p>

            <form onSubmit={handleSaveCaseAssignment} className="space-y-4">
              <div className="max-h-60 overflow-y-auto border border-slate-200 dark:border-slate-800 rounded-xl p-3 space-y-2 bg-slate-50 dark:bg-slate-950">
                {cases.map((c) => {
                  const isChecked = assignedCaseIds.includes(c.id);
                  return (
                    <label
                      key={c.id}
                      className="flex items-start gap-2.5 p-2 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800/60 cursor-pointer transition-colors"
                    >
                      <input
                        type="checkbox"
                        checked={isChecked}
                        onChange={(e) => {
                          if (e.target.checked) {
                            setAssignedCaseIds([...assignedCaseIds, c.id]);
                          } else {
                            setAssignedCaseIds(assignedCaseIds.filter((id) => id !== c.id));
                          }
                        }}
                        className="mt-0.5 rounded text-teal-600 focus:ring-teal-500"
                      />
                      <div className="flex-1 min-w-0">
                        <div className="text-xs font-semibold text-slate-800 dark:text-slate-200 flex items-center gap-1.5">
                          <span>{c.name || c.id}</span>
                          {c.isDemo && (
                            <span className="text-[10px] px-1.5 py-0.2 rounded-sm bg-slate-200 text-slate-700">
                              Demo
                            </span>
                          )}
                        </div>
                        <div className="text-[11px] text-slate-500 font-mono">{c.id}</div>
                        <div className="text-[10.5px] text-slate-400">
                          {c.demographics?.ageBand} • {c.demographics?.affectedSide} side • Status: {c.status}
                        </div>
                      </div>
                    </label>
                  );
                })}
              </div>

              <div className="flex items-center justify-between text-xs text-slate-500">
                <span>{assignedCaseIds.length} case(s) selected</span>
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() => setAssignedCaseIds(cases.map((c) => c.id))}
                    className="text-[11px] text-teal-700 hover:underline"
                  >
                    Select All
                  </button>
                  <span>•</span>
                  <button
                    type="button"
                    onClick={() => setAssignedCaseIds([])}
                    className="text-[11px] text-slate-500 hover:underline"
                  >
                    Clear All
                  </button>
                </div>
              </div>

              <div className="flex gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setAssignModalOpen(false)}
                  className="flex-1 py-2 text-xs text-slate-600 border border-slate-200 rounded-lg"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="flex-1 py-2 text-xs font-semibold bg-teal-700 text-white rounded-lg hover:bg-teal-800 cursor-pointer"
                >
                  Save Assignments
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* MODAL 4: CONFIRM ADMINISTRATIVE ACTION */}
      {confirmAction && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-xs select-none">
          <div className="relative w-full max-w-md bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl shadow-2xl p-6 overflow-hidden">
            <button
              type="button"
              onClick={() => setConfirmAction(null)}
              disabled={isConfirmingAction}
              className="absolute top-4 right-4 p-1.5 text-slate-400 hover:text-slate-700 rounded-lg"
            >
              <X className="w-4 h-4" />
            </button>

            <h2 className="text-base font-bold text-slate-900 dark:text-slate-100 mb-2">
              {confirmAction.kind === 'toggle_user'
                ? confirmAction.nextStatus
                  ? 'Re-activate User Account'
                  : 'Deactivate User Account'
                : 'Revoke Invitation'}
            </h2>
            <p className="text-xs text-slate-600 dark:text-slate-400 leading-relaxed mb-5">
              {confirmAction.kind === 'toggle_user'
                ? confirmAction.nextStatus
                  ? `Re-activate account for ${confirmAction.user.fullName}?`
                  : `Deactivate ${confirmAction.user.fullName}? This will instantly revoke all their active sessions and disconnect their access.`
                : `Revoke invitation for ${confirmAction.email}? The invitation link will no longer work.`}
            </p>

            <div className="flex gap-2">
              <button
                type="button"
                disabled={isConfirmingAction}
                onClick={() => setConfirmAction(null)}
                className="flex-1 py-2 text-xs text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-slate-700 rounded-lg"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={isConfirmingAction}
                onClick={() => void handleConfirmAction()}
                className={`flex-1 py-2 text-xs font-semibold text-white rounded-lg cursor-pointer disabled:opacity-50 ${
                  confirmAction.kind === 'toggle_user' && confirmAction.nextStatus
                    ? 'bg-teal-700 hover:bg-teal-800'
                    : 'bg-rose-600 hover:bg-rose-700'
                }`}
              >
                {isConfirmingAction
                  ? 'Processing...'
                  : confirmAction.kind === 'toggle_user'
                  ? confirmAction.nextStatus
                    ? 'Re-activate'
                    : 'Deactivate'
                  : 'Revoke Invitation'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
