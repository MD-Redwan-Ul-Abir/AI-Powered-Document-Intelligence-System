import { cookies } from "next/headers";
import { NextResponse } from "next/server";

import {
  REFRESH_COOKIE_NAME,
  applySessionCookies,
  clearSessionCookies,
  getBackendInternalUrl,
  toClientAuthPayload,
} from "@/lib/auth/session-cookies";
import type { TokenPairResponse, UserProfileResponse } from "@/types/api";

export async function GET(): Promise<NextResponse> {
  const cookieStore = await cookies();
  const refreshToken = cookieStore.get(REFRESH_COOKIE_NAME)?.value;
  const backendUrl = getBackendInternalUrl();

  if (refreshToken) {
    try {
      const upstream = await fetch(`${backendUrl}/api/v1/auth/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refreshToken }),
        cache: "no-store",
      });

      if (upstream.ok) {
        const pair = (await upstream.json()) as TokenPairResponse;
        const response = NextResponse.json({
          authenticated: true,
          authMode: pair.user.auth_method === "disabled" ? "disabled" : "jwt",
          session: toClientAuthPayload(pair),
        });
        applySessionCookies(response, pair.refresh_token);
        return response;
      }
    } catch {
      // Fall through to check backend auth mode cleanly.
    }
  }

  try {
    const meRes = await fetch(`${backendUrl}/api/v1/auth/me`, {
      method: "GET",
      cache: "no-store",
    });
    if (meRes.ok) {
      const profile = (await meRes.json()) as UserProfileResponse;
      if (profile.auth_method === "disabled") {
        return NextResponse.json({
          authenticated: true,
          authMode: "disabled",
          user: profile,
        });
      }
    }
  } catch {
    // Backend may enforce auth or be starting up.
  }

  const unauthRes = NextResponse.json({
    authenticated: false,
    authMode: "jwt",
  });
  clearSessionCookies(unauthRes);
  return unauthRes;
}
