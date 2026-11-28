export type UserRole = "viewer" | "operator" | "reviewer" | "admin";

export type DocumentStatus =
  | "pending"
  | "queued"
  | "processing"
  | "completed"
  | "needs_review"
  | "failed";

export type JobStatus = "queued" | "running" | "completed" | "failed" | "cancelled";

export type ReconciliationRunStatus = "running" | "completed" | "partial" | "failed";

export type ReconciliationRecordStatus =
  | "matched"
  | "partial_match"
  | "mismatch"
  | "missing_document"
  | "pending";

export type VerificationType = "pdf_to_pdf" | "pdf_to_spreadsheet";

export type SearchMode = "keyword" | "semantic" | "hybrid";

export type ExportFormat = "csv" | "json";
export type AuditExportFormat = "csv" | "json" | "markdown";

export type DetectedFormat = "pdf" | "jpeg" | "png" | "tiff" | "xlsx" | "xls" | "csv";

export type DecimalValue = number | string;

export interface ValidationErrorDetail {
  loc?: Array<string | number>;
  msg?: string;
  type?: string;
}

export interface ApiErrorPayload {
  detail?: string | ValidationErrorDetail[];
  error_code?: string;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface UserProfileResponse {
  id: string | null;
  registration_id: string | null;
  subject: string;
  email: string | null;
  phone_number: string | null;
  full_name: string | null;
  role: UserRole;
  tenant_id: string | null;
  manager_id: string | null;
  is_active: boolean;
  is_email_verified: boolean;
  auth_method: "jwt" | "disabled" | string | null;
  last_login_at: string | null;
}

export interface TokenPairResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  session_id: string;
  user: UserProfileResponse;
}

export interface SessionClientAuthResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  session_id: string;
  user: UserProfileResponse;
}

export interface RegisterRequest {
  full_name: string;
  email: string;
  phone_number: string;
  password: string;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface LogoutResponse {
  revoked: boolean;
  message: string;
}

export interface ForgotPasswordResponse {
  accepted: boolean;
  message: string;
  expires_in_minutes: number;
  debug_reset_token: string | null;
}

export interface ResetPasswordResponse {
  reset: boolean;
  sessions_revoked: number;
  message: string;
}

export interface AdminUserResponse {
  id: string;
  registration_id: string | null;
  email: string;
  phone_number: string | null;
  full_name: string | null;
  role: UserRole;
  tenant_id: string | null;
  manager_id: string | null;
  is_active: boolean;
  is_email_verified: boolean;
  last_login_at: string | null;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface SecurityAuditLogResponse {
  id: string;
  target_user_id: string | null;
  actor_user_id: string | null;
  actor: string;
  tenant_id: string | null;
  action: string;
  details: Record<string, unknown>;
  ip_address: string | null;
  created_at: string;
}

export interface HealthProbeCheck {
  status: string;
  detail?: string | null;
}

export interface HealthProbeResponse {
  status: string;
  service: string;
  version: string;
  checks: Record<string, HealthProbeCheck>;
}

export interface SystemMetricsSummaryResponse {
  total_documents: number;
  documents_by_status: Record<string, number>;
  total_extractions: number;
  pending_review_extractions: number;
  total_jobs: number;
  jobs_by_status: Record<string, number>;
  unresolved_reconciliations: number;
}

export interface DocumentUploadResponse {
  document_id: string;
  job_id: string | null;
  filename: string;
  sha256_hash: string;
  detected_format: DetectedFormat | string;
  file_size_bytes: number;
  status: DocumentStatus | string;
  queue_name: string | null;
  deduplicated: boolean;
}

export interface DocumentSummaryResponse {
  id: string;
  filename: string;
  original_filename: string;
  detected_format: DetectedFormat | string;
  file_size_bytes: number;
  sha256_hash: string;
  status: DocumentStatus;
  page_count: number | null;
  ocr_confidence: number | null;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface LineItemResponse {
  id: string;
  line_index: number;
  description: string | null;
  quantity: DecimalValue | null;
  unit_price: DecimalValue | null;
  amount: DecimalValue | null;
}

export interface LineItemCorrectionInput {
  description: string | null;
  quantity: number | null;
  unit_price: number | null;
  amount: number | null;
}

export interface ValidationIssueResponse {
  id: string;
  rule_code: string;
  severity: "error" | "warning" | "info" | string;
  field_name: string | null;
  message: string;
  resolved: boolean;
  created_at: string;
}

export interface ExtractionResponse {
  id: string;
  document_id: string;
  record_index: number;
  source_location: string | null;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  currency: string | null;
  subtotal: DecimalValue | null;
  tax: DecimalValue | null;
  total: DecimalValue | null;
  uncertain_fields: string[];
  is_valid: boolean;
  needs_manual_review: boolean;
  is_manually_corrected: boolean;
  version: number;
  line_items: LineItemResponse[];
  validation_issues: ValidationIssueResponse[];
  updated_at: string;
}

export interface ManualCorrectionRequest {
  expected_version: number;
  invoice_number?: string | null;
  invoice_date?: string | null;
  supplier_name?: string | null;
  customer_name?: string | null;
  currency?: string | null;
  subtotal?: number | null;
  tax?: number | null;
  total?: number | null;
  line_items?: LineItemCorrectionInput[];
  resolution_note?: string | null;
  reconcile_after_save?: boolean;
}

export interface JobStatusResponse {
  id: string;
  document_id: string;
  celery_task_id: string | null;
  queue_name: string;
  status: JobStatus;
  progress_percent: number;
  current_stage: string | null;
  attempt_count: number;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface DocumentDetailResponse extends DocumentSummaryResponse {
  mime_type: string;
  storage_key: string;
  error_message: string | null;
  extractions: ExtractionResponse[];
  jobs: JobStatusResponse[];
}

export interface AuditLogResponse {
  id: string;
  document_id: string;
  extraction_id: string | null;
  stage: string;
  action: string;
  actor: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface ReconciliationItemResponse {
  id: string;
  run_id: string;
  source_document_id: string;
  target_document_id: string | null;
  target_provenance: string | null;
  verification_type: VerificationType | string;
  status: ReconciliationRecordStatus | string;
  needs_manual_review: boolean;
  discrepancies: string[];
  reviewed_by: string | null;
  resolution_note: string | null;
  created_at: string;
  updated_at: string;
}

export interface ReconciliationRunRequest {
  document_ids?: string[];
  include_pdf_to_pdf: boolean;
  include_pdf_to_spreadsheet: boolean;
}

export interface ReconciliationRunSummaryResponse {
  run_id: string;
  status: ReconciliationRunStatus;
  triggered_by: string;
  requested_document_ids: string[];
  include_pdf_to_pdf: boolean;
  include_pdf_to_spreadsheet: boolean;
  total_checked: number;
  matched_count: number;
  mismatch_count: number;
  needs_review_count: number;
  error_summary: string | null;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
}

export interface ReconciliationRunDetailResponse extends ReconciliationRunSummaryResponse {
  items: ReconciliationItemResponse[];
}

export interface ReconciliationRunResponse {
  run_id: string;
  status: ReconciliationRunStatus;
  total_checked: number;
  matched_count: number;
  discrepancy_count: number;
  mismatch_count: number;
  needs_review_count: number;
  requested_document_ids: string[];
  include_pdf_to_pdf: boolean;
  include_pdf_to_spreadsheet: boolean;
  error_summary: string | null;
  created_at: string | null;
  completed_at: string | null;
  items: ReconciliationItemResponse[];
}

export interface ReconciliationResolveRequest {
  needs_manual_review: boolean;
  resolution_note?: string | null;
}

export interface HybridSearchRequest {
  query: string;
  mode: SearchMode;
  supplier_name?: string | null;
  status?: DocumentStatus | null;
  needs_review?: boolean | null;
  date_from?: string | null;
  date_to?: string | null;
  semantic_weight: number;
  limit: number;
  offset: number;
}

export interface SearchHitResponse {
  document_id: string;
  filename: string;
  status: DocumentStatus | string;
  detected_format: string;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  total: DecimalValue | null;
  needs_manual_review: boolean;
  keyword_score: number;
  semantic_score: number;
  combined_score: number;
  snippet: string | null;
}

export interface HybridSearchResponse {
  query: string;
  mode: SearchMode | string;
  total: number;
  limit: number;
  offset: number;
  cache_hit: boolean;
  items: SearchHitResponse[];
}
