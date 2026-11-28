import { cookies } from "next/headers";
import { NextResponse, type NextRequest } from "next/server";

import {
  REFRESH_COOKIE_NAME,
  clearSessionCookies,
  getBackendInternalUrl,
} from "@/lib/auth/session-cookies";

export async function POST(request: NextRequest): Promise<NextResponse> {
  const cookieStore = await cookies();
  const refreshToken = cookieStore.get(REFRESH_COOKIE_NAME)?.value;
  const authHeader = request.headers.get("authorization");

  if (refreshToken || authHeader) {
    try {
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      if (authHeader) {
        headers.Authorization = authHeader;
      }
      await fetch(`${getBackendInternalUrl()}/api/v1/auth/logout`, {
        method: "POST",
        headers,
        body: JSON.stringify(refreshToken ? { refresh_token: refreshToken } : {}),
        cache: "no-store",
      });
    } catch {
      // Clear browser session cookies even if upstream logout fails.
    }
  }

  const response = NextResponse.json({
    revoked: true,
    message: "Session closed successfully.",
  });
  clearSessionCookies(response);
  return response;
}
