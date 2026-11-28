import { NextResponse, type NextRequest } from "next/server";

import { proxyAuthCredentialRequest } from "@/lib/auth/session-cookies";

export async function POST(request: NextRequest): Promise<NextResponse> {
  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ detail: "Invalid JSON payload." }, { status: 400 });
  }
  return proxyAuthCredentialRequest("/api/v1/auth/register", body);
}
