import { cookies } from "next/headers";
import { NextResponse } from "next/server";

import {
  REFRESH_COOKIE_NAME,
  applySessionCookies,
  clearSessionCookies,
  getBackendInternalUrl,
  toClientAuthPayload,
} from "@/lib/auth/session-cookies";
import { extractErrorMessage } from "@/lib/utils/format";
import type { ApiErrorPayload, TokenPairResponse } from "@/types/api";

export async function POST(): Promise<NextResponse> {
  const cookieStore = await cookies();
  const refreshToken = cookieStore.get(REFRESH_COOKIE_NAME)?.value;

  if (!refreshToken) {
    const missingRes = NextResponse.json(
      { detail: "No active session found.", error_code: "NO_SESSION_COOKIE" },
      { status: 401 }
    );
    clearSessionCookies(missingRes);
    return missingRes;
  }

  let upstream: Response;
  try {
    upstream = await fetch(`${getBackendInternalUrl()}/api/v1/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
      cache: "no-store",
    });
  } catch {
    return NextResponse.json(
      { detail: "Unable to reach authentication service.", error_code: "BACKEND_UNREACHABLE" },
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
    const payload = (parsed ?? { detail: "Session expired." }) as ApiErrorPayload;
    const errorRes = NextResponse.json(
      {
        detail: extractErrorMessage(payload, "Session expired."),
        error_code: payload.error_code ?? "TOKEN_EXPIRED",
      },
      { status: upstream.status }
    );
    if (upstream.status === 401 || upstream.status === 400 || upstream.status === 403) {
      clearSessionCookies(errorRes);
    }
    return errorRes;
  }

  const pair = parsed as TokenPairResponse;
  const response = NextResponse.json(toClientAuthPayload(pair), { status: 200 });
  applySessionCookies(response, pair.refresh_token);
  return response;
}
