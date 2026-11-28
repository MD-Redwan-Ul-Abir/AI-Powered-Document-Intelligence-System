import type { UserProfileResponse } from "@/types/api";

export type SessionExpiredReason = "TOKEN_EXPIRED" | "TOKEN_REVOKED" | "TOKEN_INVALID" | "SESSION_ENDED";

type AuthListener = () => void;
type ExpiryListener = (reason: SessionExpiredReason, message: string) => void;

let inMemoryAccessToken: string | null = null;
let currentUser: UserProfileResponse | null = null;
let refreshInFlight: Promise<string | null> | null = null;

const authListeners = new Set<AuthListener>();
const expiryListeners = new Set<ExpiryListener>();

export function getAccessToken(): string | null {
  return inMemoryAccessToken;
}

export function getStoredUserSnapshot(): UserProfileResponse | null {
  return currentUser;
}

export function setMemorySession(accessToken: string | null, user: UserProfileResponse | null): void {
  inMemoryAccessToken = accessToken;
  currentUser = user;
  authListeners.forEach((listener) => listener());
}

export function clearMemorySession(): void {
  inMemoryAccessToken = null;
  currentUser = null;
  authListeners.forEach((listener) => listener());
}

export function subscribeSessionChanges(listener: AuthListener): () => void {
  authListeners.add(listener);
  return () => {
    authListeners.delete(listener);
  };
}

export function subscribeSessionExpiry(listener: ExpiryListener): () => void {
  expiryListeners.add(listener);
  return () => {
    expiryListeners.delete(listener);
  };
}

export function notifySessionExpired(reason: SessionExpiredReason, message: string): void {
  clearMemorySession();
  expiryListeners.forEach((listener) => listener(reason, message));
}

export function getOrStartRefresh(runner: () => Promise<string | null>): Promise<string | null> {
  if (!refreshInFlight) {
    refreshInFlight = runner().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}
