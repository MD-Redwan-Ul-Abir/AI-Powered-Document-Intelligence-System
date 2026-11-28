import {
  SESSION_HINT_COOKIE_NAME,
} from "@/lib/auth/session-cookies";
import {
  getAccessToken,
  getOrStartRefresh,
  notifySessionExpired,
  setMemorySession,
  type SessionExpiredReason,
} from "@/lib/auth/session-store";
import {
  extractErrorMessage,
  extractFilenameFromDisposition,
} from "@/lib/utils/format";
import type {
  ApiErrorPayload,
  DocumentUploadResponse,
  SessionClientAuthResponse,
} from "@/types/api";

export class ApiError extends Error {
  readonly status: number;
  readonly errorCode?: string;
  readonly retryAfter?: number;
  readonly payload?: ApiErrorPayload;

  constructor(
    message: string,
    status: number,
    options?: {
      errorCode?: string;
      retryAfter?: number;
      payload?: ApiErrorPayload;
    }
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.errorCode = options?.errorCode;
    this.retryAfter = options?.retryAfter;
    this.payload = options?.payload;
  }
}

export function getApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
  return configured.replace(/\/+$/, "");
}

export function hasSessionCookieHint(): boolean {
  if (typeof document === "undefined") return false;
  return document.cookie
    .split(";")
    .some((part) => part.trim().startsWith(`${SESSION_HINT_COOKIE_NAME}=1`));
}

export type QueryValue = string | number | boolean | null | undefined;

export function buildQueryString(params?: Record<string, QueryValue>): string {
  if (!params) return "";
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value === undefined || value === null || value === "") return;
    search.set(key, String(value));
  });
  const encoded = search.toString();
  return encoded ? `?${encoded}` : "";
}

async function parseErrorResponse(response: Response): Promise<ApiError> {
  let payload: ApiErrorPayload | undefined;
  try {
    payload = (await response.json()) as ApiErrorPayload;
  } catch {
    payload = undefined;
  }
  const retryHeader = response.headers.get("Retry-After");
  const retryAfter = retryHeader ? Number(retryHeader) : undefined;
  const fallback =
    response.status === 429
      ? "Too many requests right now. Please pause briefly and try again."
      : `Request failed with status ${response.status}.`;
  return new ApiError(extractErrorMessage(payload, fallback), response.status, {
    errorCode: payload?.error_code,
    retryAfter: retryAfter && Number.isFinite(retryAfter) ? retryAfter : undefined,
    payload,
  });
}

function toExpiredReason(code: string | undefined): SessionExpiredReason {
  if (code === "TOKEN_REVOKED") return "TOKEN_REVOKED";
  if (code === "TOKEN_INVALID") return "TOKEN_INVALID";
  return "TOKEN_EXPIRED";
}

export async function silentRefreshAccessToken(options?: {
  notifyOnFailure?: boolean;
}): Promise<string | null> {
  return getOrStartRefresh(async () => {
    try {
      const response = await fetch("/api/session/refresh", {
        method: "POST",
        cache: "no-store",
      });
      if (!response.ok) {
        if (options?.notifyOnFailure) {
          let payload: ApiErrorPayload | undefined;
          try {
            payload = (await response.json()) as ApiErrorPayload;
          } catch {
            payload = undefined;
          }
          notifySessionExpired(
            toExpiredReason(payload?.error_code),
            extractErrorMessage(payload, "Your session has expired. Please sign in again.")
          );
        }
        return null;
      }
      const data = (await response.json()) as SessionClientAuthResponse;
      setMemorySession(data.access_token, data.user);
      return data.access_token;
    } catch {
      return null;
    }
  });
}

export interface ApiRequestOptions extends Omit<RequestInit, "body"> {
  body?: unknown;
  query?: Record<string, QueryValue>;
  skipAuth?: boolean;
  skipAuthRefresh?: boolean;
}

async function executeAuthorizedFetch(
  path: string,
  options: ApiRequestOptions = {},
  isRetry = false
): Promise<Response> {
  const { body, query, skipAuth, skipAuthRefresh, headers: customHeaders, ...rest } = options;
  const headers = new Headers(customHeaders);
  const token = skipAuth ? null : getAccessToken();

  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  let preparedBody: BodyInit | undefined;
  if (body instanceof FormData || typeof body === "string" || body instanceof Blob) {
    preparedBody = body;
  } else if (body !== undefined) {
    if (!headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    preparedBody = JSON.stringify(body);
  }

  const url = `${getApiBaseUrl()}${path}${buildQueryString(query)}`;
  let response: Response;
  try {
    response = await fetch(url, {
      cache: "no-store",
      ...rest,
      headers,
      body: preparedBody,
    });
  } catch {
    throw new ApiError(
      "Could not reach the Document Intelligence API. Confirm the backend server is running.",
      0,
      { errorCode: "NETWORK_ERROR" }
    );
  }

  if (response.status === 401 && !skipAuth && !skipAuthRefresh) {
    const error = await parseErrorResponse(response.clone());
    const code = error.errorCode;

    if (!isRetry && (code === "TOKEN_EXPIRED" || (code !== "TOKEN_REVOKED" && hasSessionCookieHint()))) {
      const refreshedToken = await silentRefreshAccessToken({ notifyOnFailure: true });
      if (refreshedToken) {
        return executeAuthorizedFetch(path, options, true);
      }
      throw error;
    }

    if (code === "TOKEN_REVOKED" || code === "TOKEN_INVALID" || code === "TOKEN_EXPIRED") {
      notifySessionExpired(toExpiredReason(code), error.message);
    }
    throw error;
  }

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  return response;
}

export async function apiRequest<T>(path: string, options?: ApiRequestOptions): Promise<T> {
  const response = await executeAuthorizedFetch(path, options);
  if (response.status === 204) {
    return undefined as T;
  }
  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return (await response.json()) as T;
  }
  return (await response.text()) as unknown as T;
}

export async function apiDownloadBlob(
  path: string,
  defaultFilename: string,
  query?: Record<string, QueryValue>
): Promise<string> {
  const response = await executeAuthorizedFetch(path, { method: "GET", query });
  const blob = await response.blob();
  const filename = extractFilenameFromDisposition(
    response.headers.get("Content-Disposition"),
    defaultFilename
  );

  if (typeof window !== "undefined") {
    const objectUrl = window.URL.createObjectURL(blob);
    const link = window.document.createElement("a");
    link.href = objectUrl;
    link.download = filename;
    window.document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => window.URL.revokeObjectURL(objectUrl), 1000);
  }

  return filename;
}

function sendUploadXhr(
  url: string,
  files: File[],
  idempotencyKey: string,
  accessToken: string | null,
  onProgress?: (percent: number) => void
): Promise<DocumentUploadResponse[]> {
  return new Promise((resolve, reject) => {
    const formData = new FormData();
    files.forEach((file) => {
      formData.append("files", file);
    });

    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("Idempotency-Key", idempotencyKey);
    if (accessToken) {
      xhr.setRequestHeader("Authorization", `Bearer ${accessToken}`);
    }

    xhr.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable && onProgress) {
        onProgress(Math.round((event.loaded / event.total) * 100));
      }
    });

    xhr.addEventListener("load", () => {
      let parsed: unknown = null;
      try {
        parsed = xhr.responseText ? JSON.parse(xhr.responseText) : null;
      } catch {
        parsed = null;
      }

      if (xhr.status >= 200 && xhr.status < 300) {
        resolve((parsed ?? []) as DocumentUploadResponse[]);
        return;
      }

      const payload = (parsed ?? undefined) as ApiErrorPayload | undefined;
      const retryAfterHeader = xhr.getResponseHeader("Retry-After");
      const retryAfter = retryAfterHeader ? Number(retryAfterHeader) : undefined;
      reject(
        new ApiError(
          extractErrorMessage(payload, `Upload failed with status ${xhr.status}.`),
          xhr.status,
          {
            errorCode: payload?.error_code,
            retryAfter: retryAfter && Number.isFinite(retryAfter) ? retryAfter : undefined,
            payload,
          }
        )
      );
    });

    xhr.addEventListener("error", () => {
      reject(
        new ApiError("Network error while uploading documents.", 0, {
          errorCode: "NETWORK_ERROR",
        })
      );
    });

    xhr.send(formData);
  });
}

export async function apiUploadWithProgress(
  files: File[],
  idempotencyKey: string,
  onProgress?: (percent: number) => void
): Promise<DocumentUploadResponse[]> {
  const url = `${getApiBaseUrl()}/api/v1/documents/upload`;
  const currentToken = getAccessToken();

  try {
    return await sendUploadXhr(url, files, idempotencyKey, currentToken, onProgress);
  } catch (error) {
    if (
      error instanceof ApiError &&
      error.status === 401 &&
      (error.errorCode === "TOKEN_EXPIRED" ||
        (error.errorCode !== "TOKEN_REVOKED" && hasSessionCookieHint()))
    ) {
      const refreshedToken = await silentRefreshAccessToken({ notifyOnFailure: true });
      if (refreshedToken) {
        return sendUploadXhr(url, files, idempotencyKey, refreshedToken, onProgress);
      }
    }
    throw error;
  }
}
