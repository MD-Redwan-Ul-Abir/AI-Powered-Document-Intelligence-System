import { apiDownloadBlob, apiRequest, apiUploadWithProgress } from "@/lib/apiClient";
import type {
  AdminUserResponse,
  AuditExportFormat,
  AuditLogResponse,
  DocumentDetailResponse,
  DocumentStatus,
  DocumentSummaryResponse,
  DocumentUploadResponse,
  ExportFormat,
  ExtractionResponse,
  ForgotPasswordResponse,
  HealthProbeResponse,
  HybridSearchRequest,
  HybridSearchResponse,
  JobStatus,
  JobStatusResponse,
  LoginRequest,
  LogoutResponse,
  ManualCorrectionRequest,
  PaginatedResponse,
  ReconciliationItemResponse,
  ReconciliationRecordStatus,
  ReconciliationResolveRequest,
  ReconciliationRunDetailResponse,
  ReconciliationRunRequest,
  ReconciliationRunResponse,
  ReconciliationRunStatus,
  ReconciliationRunSummaryResponse,
  RegisterRequest,
  ResetPasswordResponse,
  SecurityAuditLogResponse,
  SessionClientAuthResponse,
  SystemMetricsSummaryResponse,
  UserProfileResponse,
  UserRole,
} from "@/types/api";

async function bffSessionPost<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
  });
  let parsed: unknown = null;
  try {
    parsed = await response.json();
  } catch {
    parsed = null;
  }
  if (!response.ok) {
    const err = (parsed ?? {}) as { detail?: string; error_code?: string };
    const error = new Error(err.detail || "Authentication failed.") as Error & {
      status?: number;
      errorCode?: string;
    };
    error.status = response.status;
    error.errorCode = err.error_code;
    throw error;
  }
  return parsed as T;
}

export const authApi = {
  login(payload: LoginRequest): Promise<SessionClientAuthResponse> {
    return bffSessionPost<SessionClientAuthResponse>("/api/session/login", payload);
  },

  register(payload: RegisterRequest): Promise<SessionClientAuthResponse> {
    return bffSessionPost<SessionClientAuthResponse>("/api/session/register", payload);
  },

  refreshSession(): Promise<SessionClientAuthResponse> {
    return bffSessionPost<SessionClientAuthResponse>("/api/session/refresh");
  },

  logout(accessToken?: string | null): Promise<LogoutResponse> {
    return fetch("/api/session/logout", {
      method: "POST",
      headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : undefined,
      cache: "no-store",
    }).then((res) => res.json() as Promise<LogoutResponse>);
  },

  getMe(options?: { skipAuth?: boolean; skipAuthRefresh?: boolean }): Promise<UserProfileResponse> {
    return apiRequest<UserProfileResponse>("/api/v1/auth/me", {
      method: "GET",
      skipAuth: options?.skipAuth,
      skipAuthRefresh: options?.skipAuthRefresh,
    });
  },

  forgotPassword(email: string): Promise<ForgotPasswordResponse> {
    return apiRequest<ForgotPasswordResponse>("/api/v1/auth/forgot-password", {
      method: "POST",
      body: { email },
      skipAuth: true,
      skipAuthRefresh: true,
    });
  },

  resetPassword(token: string, new_password: string): Promise<ResetPasswordResponse> {
    return apiRequest<ResetPasswordResponse>("/api/v1/auth/reset-password", {
      method: "POST",
      body: { token, new_password },
      skipAuth: true,
      skipAuthRefresh: true,
    });
  },
};

export const healthApi = {
  live(): Promise<HealthProbeResponse> {
    return apiRequest<HealthProbeResponse>("/api/v1/health/live", {
      skipAuth: true,
      skipAuthRefresh: true,
    });
  },

  ready(includeWorkers = false): Promise<HealthProbeResponse> {
    return apiRequest<HealthProbeResponse>("/api/v1/health/ready", {
      query: { include_workers: includeWorkers },
    });
  },

  metricsSummary(): Promise<SystemMetricsSummaryResponse> {
    return apiRequest<SystemMetricsSummaryResponse>("/api/v1/metrics/summary");
  },
};

export const documentsApi = {
  upload(
    files: File[],
    idempotencyKey: string,
    onProgress?: (percent: number) => void
  ): Promise<DocumentUploadResponse[]> {
    return apiUploadWithProgress(files, idempotencyKey, onProgress);
  },

  list(params?: {
    status?: DocumentStatus | "";
    format?: string;
    limit?: number;
    offset?: number;
  }): Promise<PaginatedResponse<DocumentSummaryResponse>> {
    return apiRequest<PaginatedResponse<DocumentSummaryResponse>>("/api/v1/documents", {
      query: {
        status: params?.status || undefined,
        format: params?.format || undefined,
        limit: params?.limit ?? 20,
        offset: params?.offset ?? 0,
      },
    });
  },

  getById(documentId: string): Promise<DocumentDetailResponse> {
    return apiRequest<DocumentDetailResponse>(`/api/v1/documents/${documentId}`);
  },

  getStatus(documentId: string): Promise<JobStatusResponse> {
    return apiRequest<JobStatusResponse>(`/api/v1/documents/${documentId}/status`);
  },

  reprocess(documentId: string, force = true): Promise<JobStatusResponse> {
    return apiRequest<JobStatusResponse>(`/api/v1/documents/${documentId}/reprocess`, {
      method: "POST",
      body: { force },
    });
  },

  deleteDocument(documentId: string): Promise<void> {
    return apiRequest<void>(`/api/v1/documents/${documentId}`, {
      method: "DELETE",
    });
  },

  listExtractionsForDocument(documentId: string): Promise<ExtractionResponse[]> {
    return apiRequest<ExtractionResponse[]>(`/api/v1/documents/${documentId}/extractions`);
  },

  listAuditLogs(documentId: string): Promise<AuditLogResponse[]> {
    return apiRequest<AuditLogResponse[]>(`/api/v1/documents/${documentId}/audit-logs`);
  },

  exportAuditLogs(documentId: string, format: AuditExportFormat): Promise<string> {
    const ext = format === "markdown" ? "md" : format;
    return apiDownloadBlob(
      `/api/v1/documents/${documentId}/audit-logs/export`,
      `document-${documentId}-audit-logs.${ext}`,
      { format }
    );
  },
};

export const jobsApi = {
  list(params?: {
    status?: JobStatus | "";
    queue_name?: string;
    document_id?: string;
    limit?: number;
    offset?: number;
  }): Promise<PaginatedResponse<JobStatusResponse>> {
    return apiRequest<PaginatedResponse<JobStatusResponse>>("/api/v1/jobs", {
      query: {
        status: params?.status || undefined,
        queue_name: params?.queue_name || undefined,
        document_id: params?.document_id || undefined,
        limit: params?.limit ?? 20,
        offset: params?.offset ?? 0,
      },
    });
  },

  getById(jobId: string): Promise<JobStatusResponse> {
    return apiRequest<JobStatusResponse>(`/api/v1/jobs/${jobId}`);
  },

  reprocess(jobId: string, force = true): Promise<JobStatusResponse> {
    return apiRequest<JobStatusResponse>(`/api/v1/jobs/${jobId}/reprocess`, {
      method: "POST",
      body: { force },
    });
  },
};

export const extractionsApi = {
  list(params?: {
    is_valid?: boolean;
    needs_manual_review?: boolean;
    supplier_name?: string;
    invoice_number?: string;
    limit?: number;
    offset?: number;
  }): Promise<PaginatedResponse<ExtractionResponse>> {
    return apiRequest<PaginatedResponse<ExtractionResponse>>("/api/v1/extractions", {
      query: {
        is_valid: params?.is_valid,
        needs_manual_review: params?.needs_manual_review,
        supplier_name: params?.supplier_name || undefined,
        invoice_number: params?.invoice_number || undefined,
        limit: params?.limit ?? 20,
        offset: params?.offset ?? 0,
      },
    });
  },

  correct(extractionId: string, payload: ManualCorrectionRequest): Promise<ExtractionResponse> {
    return apiRequest<ExtractionResponse>(`/api/v1/extractions/${extractionId}`, {
      method: "PATCH",
      body: payload,
    });
  },

  history(extractionId: string): Promise<AuditLogResponse[]> {
    return apiRequest<AuditLogResponse[]>(`/api/v1/extractions/${extractionId}/history`);
  },

  export(params: {
    format: ExportFormat;
    is_valid?: boolean;
    needs_manual_review?: boolean;
    supplier_name?: string;
    invoice_number?: string;
    document_id?: string;
  }): Promise<string> {
    return apiDownloadBlob(
      "/api/v1/extractions/export",
      `extractions-export.${params.format}`,
      {
        format: params.format,
        is_valid: params.is_valid,
        needs_manual_review: params.needs_manual_review,
        supplier_name: params.supplier_name || undefined,
        invoice_number: params.invoice_number || undefined,
        document_id: params.document_id || undefined,
      }
    );
  },
};

export const reconciliationApi = {
  run(payload: ReconciliationRunRequest): Promise<ReconciliationRunResponse> {
    return apiRequest<ReconciliationRunResponse>("/api/v1/reconciliation/run", {
      method: "POST",
      body: payload,
    });
  },

  listRuns(params?: {
    status?: ReconciliationRunStatus | "";
    limit?: number;
    offset?: number;
  }): Promise<PaginatedResponse<ReconciliationRunSummaryResponse>> {
    return apiRequest<PaginatedResponse<ReconciliationRunSummaryResponse>>(
      "/api/v1/reconciliation/runs",
      {
        query: {
          status: params?.status || undefined,
          limit: params?.limit ?? 20,
          offset: params?.offset ?? 0,
        },
      }
    );
  },

  getRunById(runId: string): Promise<ReconciliationRunDetailResponse> {
    return apiRequest<ReconciliationRunDetailResponse>(`/api/v1/reconciliation/runs/${runId}`);
  },

  listRecords(params?: {
    run_id?: string;
    status?: ReconciliationRecordStatus | "";
    needs_manual_review?: boolean;
    limit?: number;
    offset?: number;
  }): Promise<PaginatedResponse<ReconciliationItemResponse>> {
    return apiRequest<PaginatedResponse<ReconciliationItemResponse>>("/api/v1/reconciliation", {
      query: {
        run_id: params?.run_id || undefined,
        status: params?.status || undefined,
        needs_manual_review: params?.needs_manual_review,
        limit: params?.limit ?? 20,
        offset: params?.offset ?? 0,
      },
    });
  },

  reviewRecord(
    recordId: string,
    payload: ReconciliationResolveRequest
  ): Promise<ReconciliationItemResponse> {
    return apiRequest<ReconciliationItemResponse>(`/api/v1/reconciliation/${recordId}/review`, {
      method: "PATCH",
      body: payload,
    });
  },

  resolveRecord(
    recordId: string,
    payload: ReconciliationResolveRequest
  ): Promise<ReconciliationItemResponse> {
    return apiRequest<ReconciliationItemResponse>(`/api/v1/reconciliation/${recordId}/resolve`, {
      method: "PATCH",
      body: payload,
    });
  },

  export(params: {
    format: ExportFormat;
    run_id?: string;
    status?: ReconciliationRecordStatus | "";
    needs_manual_review?: boolean;
  }): Promise<string> {
    return apiDownloadBlob(
      "/api/v1/reconciliation/export",
      `reconciliation-export.${params.format}`,
      {
        format: params.format,
        run_id: params.run_id || undefined,
        status: params.status || undefined,
        needs_manual_review: params.needs_manual_review,
      }
    );
  },
};

export const searchApi = {
  search(payload: HybridSearchRequest): Promise<HybridSearchResponse> {
    return apiRequest<HybridSearchResponse>("/api/v1/search", {
      method: "POST",
      body: payload,
    });
  },
};

export const adminApi = {
  listUsers(params?: {
    role?: UserRole | "";
    is_active?: boolean;
    search?: string;
    tenant_id?: string;
    include_deleted?: boolean;
    limit?: number;
    offset?: number;
  }): Promise<PaginatedResponse<AdminUserResponse>> {
    return apiRequest<PaginatedResponse<AdminUserResponse>>("/api/v1/admin/users", {
      query: {
        role: params?.role || undefined,
        is_active: params?.is_active,
        search: params?.search || undefined,
        tenant_id: params?.tenant_id || undefined,
        include_deleted: params?.include_deleted,
        limit: params?.limit ?? 25,
        offset: params?.offset ?? 0,
      },
    });
  },

  getUser(userId: string): Promise<AdminUserResponse> {
    return apiRequest<AdminUserResponse>(`/api/v1/admin/users/${userId}`);
  },

  updateRole(userId: string, role: UserRole, reason?: string): Promise<AdminUserResponse> {
    return apiRequest<AdminUserResponse>(`/api/v1/admin/users/${userId}/role`, {
      method: "PATCH",
      body: reason ? { role, reason } : { role },
    });
  },

  updateStatus(userId: string, is_active: boolean, reason?: string): Promise<AdminUserResponse> {
    return apiRequest<AdminUserResponse>(`/api/v1/admin/users/${userId}/status`, {
      method: "PATCH",
      body: reason ? { is_active, reason } : { is_active },
    });
  },

  listAuditLogs(params?: {
    action?: string;
    target_user_id?: string;
    tenant_id?: string;
    limit?: number;
    offset?: number;
  }): Promise<PaginatedResponse<SecurityAuditLogResponse>> {
    return apiRequest<PaginatedResponse<SecurityAuditLogResponse>>("/api/v1/admin/audit-logs", {
      query: {
        action: params?.action || undefined,
        target_user_id: params?.target_user_id || undefined,
        tenant_id: params?.tenant_id || undefined,
        limit: params?.limit ?? 25,
        offset: params?.offset ?? 0,
      },
    });
  },
};
