"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldCheck, UserCheck, UserCog, UserX } from "lucide-react";
import { useState } from "react";

import {
  Button,
  Card,
  CardBody,
  ConfirmDialog,
  EmptyState,
  Input,
  Modal,
  PaginationControls,
  ResponsiveTable,
  Select,
  StatusBadge,
  Textarea,
  type TableColumn,
} from "@/components/ui";
import { adminApi } from "@/lib/api/endpoints";
import { formatDateTime } from "@/lib/utils/format";
import { useAuth } from "@/providers/auth-provider";
import { useToast } from "@/providers/toast-provider";
import type {
  AdminUserResponse,
  SecurityAuditLogResponse,
  UserRole,
} from "@/types/api";

const ROLE_OPTIONS = [
  { value: "viewer", label: "Viewer (Read-only & Search)" },
  { value: "operator", label: "Operator (Upload & Inspect)" },
  { value: "reviewer", label: "Reviewer (Corrections, Reconcile, Exports)" },
  { value: "admin", label: "Admin (Full Governance & User Control)" },
];

export function AdminUsersConsole() {
  const { user: currentUser } = useAuth();
  const queryClient = useQueryClient();
  const toast = useToast();

  const [tab, setTab] = useState<"users" | "audit">("users");

  const [search, setSearch] = useState("");
  const [roleFilter, setRoleFilter] = useState<UserRole | "">("");
  const [activeFilter, setActiveFilter] = useState<"" | "true" | "false">("");
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const [usersOffset, setUsersOffset] = useState(0);

  const [auditActionFilter, setAuditActionFilter] = useState("");
  const [auditOffset, setAuditOffset] = useState(0);

  const [roleTarget, setRoleTarget] = useState<AdminUserResponse | null>(null);
  const [nextRole, setNextRole] = useState<UserRole>("operator");
  const [roleReason, setRoleReason] = useState("");

  const [statusTarget, setStatusTarget] = useState<AdminUserResponse | null>(null);
  const [statusReason, setStatusReason] = useState("");

  const isActiveParam = activeFilter === "" ? undefined : activeFilter === "true";

  const usersQuery = useQuery({
    queryKey: [
      "admin-users",
      {
        search: search.trim(),
        role: roleFilter,
        is_active: isActiveParam,
        include_deleted: includeDeleted,
        offset: usersOffset,
      },
    ],
    queryFn: () =>
      adminApi.listUsers({
        search: search.trim() || undefined,
        role: roleFilter,
        is_active: isActiveParam,
        include_deleted: includeDeleted,
        limit: 25,
        offset: usersOffset,
      }),
    enabled: tab === "users",
  });

  const auditQuery = useQuery({
    queryKey: [
      "admin-audit-logs",
      {
        action: auditActionFilter.trim(),
        offset: auditOffset,
      },
    ],
    queryFn: () =>
      adminApi.listAuditLogs({
        action: auditActionFilter.trim() || undefined,
        limit: 25,
        offset: auditOffset,
      }),
    enabled: tab === "audit",
  });

  const updateRoleMutation = useMutation({
    mutationFn: ({
      userId,
      role,
      reason,
    }: {
      userId: string;
      role: UserRole;
      reason?: string;
    }) => adminApi.updateRole(userId, role, reason),
    onSuccess: (updated) => {
      toast.success("Role updated", `${updated.email} now has role "${updated.role}".`);
      setRoleTarget(null);
      setRoleReason("");
      void queryClient.invalidateQueries({ queryKey: ["admin-users"] });
      void queryClient.invalidateQueries({ queryKey: ["admin-audit-logs"] });
    },
    onError: (err) => {
      toast.error("Role update rejected", err instanceof Error ? err.message : undefined);
    },
  });

  const updateStatusMutation = useMutation({
    mutationFn: ({
      userId,
      isActive,
      reason,
    }: {
      userId: string;
      isActive: boolean;
      reason?: string;
    }) => adminApi.updateStatus(userId, isActive, reason),
    onSuccess: (updated) => {
      toast.success(
        updated.is_active ? "User activated" : "User deactivated",
        `${updated.email} status updated.`
      );
      setStatusTarget(null);
      setStatusReason("");
      void queryClient.invalidateQueries({ queryKey: ["admin-users"] });
      void queryClient.invalidateQueries({ queryKey: ["admin-audit-logs"] });
    },
    onError: (err) => {
      toast.error("Status update rejected", err instanceof Error ? err.message : undefined);
    },
  });

  const userColumns: Array<TableColumn<AdminUserResponse>> = [
    {
      key: "user",
      label: "User",
      render: (row) => (
        <div>
          <p className="font-semibold text-[#0F172A]">
            {row.full_name || "Unnamed User"}
            {currentUser?.id === row.id ? (
              <span className="ml-2 rounded bg-[#E6F4F1] px-1.5 py-0.5 text-[10px] font-semibold text-[#0F4C5C]">
                You
              </span>
            ) : null}
          </p>
          <p className="text-xs text-[#475569]">{row.email}</p>
          {row.registration_id ? (
            <p className="text-[11px] font-mono text-[#64748B]">{row.registration_id}</p>
          ) : null}
        </div>
      ),
    },
    {
      key: "role",
      label: "Role",
      render: (row) => <StatusBadge status={row.role} />,
    },
    {
      key: "status",
      label: "Status",
      render: (row) => (
        <div className="flex flex-wrap gap-1.5">
          <StatusBadge status={row.is_active ? "active" : "inactive"} />
          {row.deleted_at ? <StatusBadge status="cancelled" /> : null}
        </div>
      ),
    },
    {
      key: "last_login",
      label: "Last Login",
      render: (row) => (
        <span className="text-xs text-[#475569]">{formatDateTime(row.last_login_at)}</span>
      ),
    },
    {
      key: "actions",
      label: "Governance",
      align: "right",
      render: (row) => {
        const isSelf = currentUser?.id === row.id;
        const isDeleted = Boolean(row.deleted_at);
        return (
          <div className="inline-flex flex-wrap items-center justify-end gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={isSelf || isDeleted}
              title={isSelf ? "Admins cannot change or demote their own role" : undefined}
              onClick={() => {
                setRoleTarget(row);
                setNextRole(row.role);
                setRoleReason("");
              }}
              leftIcon={<UserCog className="h-3.5 w-3.5" aria-hidden="true" />}
            >
              Change Role
            </Button>

            <Button
              variant={row.is_active ? "ghost" : "secondary"}
              size="sm"
              disabled={isSelf || isDeleted}
              title={isSelf ? "Admins cannot deactivate their own account" : undefined}
              onClick={() => {
                setStatusTarget(row);
                setStatusReason("");
              }}
              className={
                row.is_active
                  ? "text-[#DC2626] hover:bg-[#FEF2F2] hover:text-[#B91C1C]"
                  : undefined
              }
              leftIcon={
                row.is_active ? (
                  <UserX className="h-3.5 w-3.5" aria-hidden="true" />
                ) : (
                  <UserCheck className="h-3.5 w-3.5" aria-hidden="true" />
                )
              }
            >
              {row.is_active ? "Deactivate" : "Activate"}
            </Button>
          </div>
        );
      },
    },
  ];

  const auditColumns: Array<TableColumn<SecurityAuditLogResponse>> = [
    {
      key: "action",
      label: "Security Event",
      render: (row) => (
        <span className="rounded-md bg-[#E6F4F1] px-2 py-0.5 text-xs font-mono font-semibold text-[#0F4C5C]">
          {row.action}
        </span>
      ),
    },
    {
      key: "actor",
      label: "Actor",
      render: (row) => (
        <span className="text-xs text-[#0F172A]">{row.actor || row.actor_user_id || "—"}</span>
      ),
    },
    {
      key: "target",
      label: "Target User",
      render: (row) => (
        <span className="font-mono text-xs text-[#0F172A]">{row.target_user_id || "—"}</span>
      ),
    },
    {
      key: "details",
      label: "Details",
      render: (row) => (
        <span className="font-mono text-[11px] text-[#334155] break-all">
          {JSON.stringify(row.details ?? {})}
        </span>
      ),
    },
    {
      key: "ip_address",
      label: "IP",
      render: (row) => <span className="font-mono text-xs text-[#475569]">{row.ip_address || "—"}</span>,
    },
    {
      key: "created_at",
      label: "Timestamp",
      render: (row) => (
        <span className="text-xs text-[#475569]">{formatDateTime(row.created_at)}</span>
      ),
    },
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap gap-2 border-b border-[#E2E8F0] pb-3">
        <button
          type="button"
          onClick={() => setTab("users")}
          className={[
            "min-h-10 rounded-[10px] px-4 py-2 text-sm font-medium transition-colors cursor-pointer",
            tab === "users"
              ? "bg-[#0F4C5C] text-white"
              : "bg-white text-[#475569] border border-[#E2E8F0] hover:bg-[#F1F5F9]",
          ].join(" ")}
        >
          User Directory ({usersQuery.data?.total ?? 0})
        </button>
        <button
          type="button"
          onClick={() => setTab("audit")}
          className={[
            "min-h-10 rounded-[10px] px-4 py-2 text-sm font-medium transition-colors cursor-pointer",
            tab === "audit"
              ? "bg-[#0F4C5C] text-white"
              : "bg-white text-[#475569] border border-[#E2E8F0] hover:bg-[#F1F5F9]",
          ].join(" ")}
        >
          Security Audit Logs
        </button>
      </div>

      {tab === "users" ? (
        <div className="space-y-6">
          <Card>
            <CardBody className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4 items-end">
              <Input
                label="Search Users"
                placeholder="Email, full name, or REG ID"
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value);
                  setUsersOffset(0);
                }}
              />
              <Select
                label="Role"
                value={roleFilter}
                placeholder="All roles"
                options={ROLE_OPTIONS}
                onChange={(e) => {
                  setRoleFilter(e.target.value as UserRole | "");
                  setUsersOffset(0);
                }}
              />
              <Select
                label="Account Status"
                value={activeFilter}
                placeholder="All statuses"
                options={[
                  { value: "true", label: "Active only" },
                  { value: "false", label: "Deactivated only" },
                ]}
                onChange={(e) => {
                  setActiveFilter(e.target.value as "" | "true" | "false");
                  setUsersOffset(0);
                }}
              />
              <label className="flex min-h-11 items-center gap-2.5 text-sm text-[#1E293B] cursor-pointer">
                <input
                  type="checkbox"
                  checked={includeDeleted}
                  onChange={(e) => {
                    setIncludeDeleted(e.target.checked);
                    setUsersOffset(0);
                  }}
                  className="h-4 w-4 rounded border-[#CBD5E1] text-[#0F4C5C]"
                />
                <span>Include soft-deleted accounts</span>
              </label>
            </CardBody>
          </Card>

          <ResponsiveTable
            caption="Registered users and roles"
            columns={userColumns}
            data={usersQuery.data?.items ?? []}
            rowKey={(row) => row.id}
            loading={usersQuery.isLoading}
            emptyState={
              <EmptyState
                icon={<ShieldCheck className="h-6 w-6" />}
                title="No matching users"
                description="Try clearing search or role filters."
              />
            }
          />

          <PaginationControls
            total={usersQuery.data?.total ?? 0}
            limit={25}
            offset={usersOffset}
            onOffsetChange={setUsersOffset}
          />
        </div>
      ) : (
        <div className="space-y-6">
          <Card>
            <CardBody className="max-w-md">
              <Input
                label="Filter by Action"
                placeholder="e.g. USER_ROLE_UPDATED"
                value={auditActionFilter}
                onChange={(e) => {
                  setAuditActionFilter(e.target.value);
                  setAuditOffset(0);
                }}
              />
            </CardBody>
          </Card>

          <ResponsiveTable
            caption="Security governance audit logs"
            columns={auditColumns}
            data={auditQuery.data?.items ?? []}
            rowKey={(row) => row.id}
            loading={auditQuery.isLoading}
            emptyState={
              <EmptyState
                icon={<ShieldCheck className="h-6 w-6" />}
                title="No security audit entries"
                description="Role changes, status updates, and password reset events appear here."
              />
            }
          />

          <PaginationControls
            total={auditQuery.data?.total ?? 0}
            limit={25}
            offset={auditOffset}
            onOffsetChange={setAuditOffset}
          />
        </div>
      )}

      {/* Update Role Modal */}
      <Modal
        open={Boolean(roleTarget)}
        onClose={() => setRoleTarget(null)}
        title="Update User Role"
        description={
          roleTarget ? `Adjust permissions for ${roleTarget.full_name} (${roleTarget.email})` : undefined
        }
        size="sm"
        footer={
          <>
            <Button variant="outline" onClick={() => setRoleTarget(null)}>
              Cancel
            </Button>
            <Button
              variant="primary"
              loading={updateRoleMutation.isPending}
              disabled={!roleTarget || nextRole === roleTarget.role}
              onClick={() => {
                if (!roleTarget) return;
                updateRoleMutation.mutate({
                  userId: roleTarget.id,
                  role: nextRole,
                  reason: roleReason,
                });
              }}
            >
              Save Role Change
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <Select
            label="Target Role"
            value={nextRole}
            options={ROLE_OPTIONS}
            onChange={(e) => setNextRole(e.target.value as UserRole)}
          />
          <Textarea
            label="Governance Audit Reason (Optional)"
            rows={2}
            placeholder="e.g. Promoted to financial reconciliation reviewer"
            value={roleReason}
            onChange={(e) => setRoleReason(e.target.value)}
          />
        </div>
      </Modal>

      {/* Update Status Confirm Dialog */}
      <ConfirmDialog
        open={Boolean(statusTarget)}
        onClose={() => setStatusTarget(null)}
        onConfirm={() => {
          if (!statusTarget) return;
          updateStatusMutation.mutate({
            userId: statusTarget.id,
            isActive: !statusTarget.is_active,
            reason: statusReason,
          });
        }}
        title={statusTarget?.is_active ? "Deactivate User Account?" : "Activate User Account?"}
        description={
          statusTarget?.is_active
            ? `${statusTarget.email} will immediately lose API access and existing sessions will be revoked.`
            : `${statusTarget?.email ?? ""} will regain active access according to their assigned role.`
        }
        confirmLabel={statusTarget?.is_active ? "Deactivate User" : "Activate User"}
        tone={statusTarget?.is_active ? "danger" : "primary"}
        loading={updateStatusMutation.isPending}
      >
        <Textarea
          label="Governance Audit Reason (Optional)"
          rows={2}
          placeholder="Document the administrative reason..."
          value={statusReason}
          onChange={(e) => setStatusReason(e.target.value)}
        />
      </ConfirmDialog>
    </div>
  );
}
