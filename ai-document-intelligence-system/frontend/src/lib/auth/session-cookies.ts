import type { NextResponse } from "next/server";
import { NextResponse as NextResponseConstructor } from "next/server";

import { extractErrorMessage } from "@/lib/utils/format";
import type { ApiErrorPayload, SessionClientAuthResponse, TokenPairResponse } from "@/types/api";

export const REFRESH_COOKIE_NAME = "docintel_rt";
export const SESSION_HINT_COOKIE_NAME = "docintel_session_hint";
const REFRESH_MAX_AGE_SECONDS = 60 * 60 * 24 * 7;

export function getBackendInternalUrl(): string {
  const raw =
    process.env.BACKEND_INTERNAL_URL ||
    process.env.NEXT_PUBLIC_API_BASE_URL ||
    "http://localhost:8000";
  return raw.replace(/\/+$/, "");
}

function isSecureCookie(): boolean {
  return process.env.NODE_ENV === "production";
}

export function applySessionCookies(response: NextResponse, refreshToken: string): void {
  const secure = isSecureCookie();
  response.cookies.set(REFRESH_COOKIE_NAME, refreshToken, {
    httpOnly: true,
    sameSite: "lax",
    path: "/",
    secure,
    maxAge: REFRESH_MAX_AGE_SECONDS,
  });
  response.cookies.set(SESSION_HINT_COOKIE_NAME, "1", {
    httpOnly: false,
    sameSite: "lax",
    path: "/",
    secure,
    maxAge: REFRESH_MAX_AGE_SECONDS,
  });
}

export function clearSessionCookies(response: NextResponse): void {
  const secure = isSecureCookie();
  response.cookies.set(REFRESH_COOKIE_NAME, "", {
    httpOnly: true,
    sameSite: "lax",
    path: "/",
    secure,
    maxAge: 0,
  });
  response.cookies.set(SESSION_HINT_COOKIE_NAME, "", {
    httpOnly: false,
    sameSite: "lax",
    path: "/",
    secure,
    maxAge: 0,
  });
}

export function toClientAuthPayload(pair: TokenPairResponse): SessionClientAuthResponse {
  return {
    access_token: pair.access_token,
    token_type: pair.token_type,
    expires_in: pair.expires_in,
    session_id: pair.session_id,
    user: pair.user,
  };
}

export async function proxyAuthCredentialRequest(
  backendPath: string,
  body: unknown
): Promise<NextResponse> {
  const backendUrl = `${getBackendInternalUrl()}${backendPath}`;
  let upstream: Response;

  try {
    upstream = await fetch(backendUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      cache: "no-store",
    });
  } catch {
    return NextResponseConstructor.json(
      {
        detail: "Authentication service is temporarily unreachable.",
        error_code: "BACKEND_UNREACHABLE",
      },
      { status: 502 }
    );
  }

  let parsed: unknown = null;
  try {
    parsed = await upstream.json();
  } catch {
    parsed = null;
  }

  if (!upstream.ok) {
    const errorBody = (parsed ?? {
      detail: "Authentication request failed.",
    }) as ApiErrorPayload;
    return NextResponseConstructor.json(
      {
        detail: extractErrorMessage(errorBody, "Authentication request failed."),
        error_code: errorBody.error_code,
      },
      { status: upstream.status }
    );
  }

  const pair = parsed as TokenPairResponse;
  const response = NextResponseConstructor.json(toClientAuthPayload(pair), {
    status: upstream.status,
  });
  applySessionCookies(response, pair.refresh_token);
  return response;
}
