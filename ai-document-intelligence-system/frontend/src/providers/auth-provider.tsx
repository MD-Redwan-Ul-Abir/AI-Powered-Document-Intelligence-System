"use client";

import { useQueryClient } from "@tanstack/react-query";
import { ShieldAlert } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { authApi } from "@/lib/api/endpoints";
import {
  clearMemorySession,
  getAccessToken,
  getStoredUserSnapshot,
  setMemorySession,
  subscribeSessionChanges,
  subscribeSessionExpiry,
  type SessionExpiredReason,
} from "@/lib/auth/session-store";
import { hasMinRole } from "@/lib/utils/format";
import { useToast } from "@/providers/toast-provider";
import type {
  LoginRequest,
  RegisterRequest,
  SessionClientAuthResponse,
  UserProfileResponse,
  UserRole,
} from "@/types/api";

export type AuthStatus = "loading" | "authenticated" | "unauthenticated";

export interface AuthContextValue {
  status: AuthStatus;
  user: UserProfileResponse | null;
  authMode: "jwt" | "disabled";
  isAuthenticated: boolean;
  login: (payload: LoginRequest) => Promise<UserProfileResponse>;
  register: (payload: RegisterRequest) => Promise<UserProfileResponse>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<UserProfileResponse | null>;
  hasRole: (required: UserRole) => boolean;
}

const AuthContext = createContext<AuthContextValue | null>(null);

const PUBLIC_AUTH_ROUTES = new Set(["/login", "/register", "/forgot-password", "/reset-password"]);

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const pathname = usePathname();
  const toast = useToast();

  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<UserProfileResponse | null>(null);
  const [authMode, setAuthMode] = useState<"jwt" | "disabled">("jwt");
  const [expiredPrompt, setExpiredPrompt] = useState<{
    reason: SessionExpiredReason;
    message: string;
  } | null>(null);

  useEffect(() => {
    const unsubscribeChanges = subscribeSessionChanges(() => {
      const snapshot = getStoredUserSnapshot();
      setUser(snapshot);
      if (snapshot) {
        setStatus("authenticated");
        setAuthMode(snapshot.auth_method === "disabled" ? "disabled" : "jwt");
      } else if (authMode !== "disabled") {
        setStatus("unauthenticated");
      }
    });

    const unsubscribeExpiry = subscribeSessionExpiry((reason, message) => {
      if (PUBLIC_AUTH_ROUTES.has(pathname)) {
        return;
      }
      setUser(null);
      setStatus("unauthenticated");
      setExpiredPrompt({ reason, message });
    });

    return () => {
      unsubscribeChanges();
      unsubscribeExpiry();
    };
  }, [authMode, pathname]);

  useEffect(() => {
    let cancelled = false;

    async function bootstrapSession() {
      try {
        const res = await fetch("/api/session/bootstrap", {
          method: "GET",
          cache: "no-store",
        });
        if (cancelled) return;
        if (res.ok) {
          const data = (await res.json()) as {
            authenticated?: boolean;
            authMode?: "jwt" | "disabled";
            session?: SessionClientAuthResponse;
            user?: UserProfileResponse;
          };
          if (data.authenticated && data.session) {
            setAuthMode(data.authMode === "disabled" ? "disabled" : "jwt");
            setMemorySession(data.session.access_token, data.session.user);
            setUser(data.session.user);
            setStatus("authenticated");
            return;
          }
          if (data.authenticated && data.authMode === "disabled" && data.user) {
            setAuthMode("disabled");
            setMemorySession(null, data.user);
            setUser(data.user);
            setStatus("authenticated");
            return;
          }
        }
      } catch {
        // Fallback cleanly to unauthenticated JWT state below.
      }

      if (!cancelled) {
        clearMemorySession();
        setAuthMode("jwt");
        setUser(null);
        setStatus("unauthenticated");
      }
    }

    void bootstrapSession();

    return () => {
      cancelled = true;
    };
  }, []);

  const login = useCallback(
    async (payload: LoginRequest): Promise<UserProfileResponse> => {
      const session = await authApi.login(payload);
      setExpiredPrompt(null);
      setAuthMode(session.user.auth_method === "disabled" ? "disabled" : "jwt");
      setMemorySession(session.access_token, session.user);
      setUser(session.user);
      setStatus("authenticated");
      queryClient.clear();
      return session.user;
    },
    [queryClient]
  );

  const register = useCallback(
    async (payload: RegisterRequest): Promise<UserProfileResponse> => {
      const session = await authApi.register(payload);
      setExpiredPrompt(null);
      setAuthMode(session.user.auth_method === "disabled" ? "disabled" : "jwt");
      setMemorySession(session.access_token, session.user);
      setUser(session.user);
      setStatus("authenticated");
      queryClient.clear();
      return session.user;
    },
    [queryClient]
  );

  const logout = useCallback(async () => {
    const token = getAccessToken();
    try {
      await authApi.logout(token);
    } finally {
      setExpiredPrompt(null);
      clearMemorySession();
      setUser(null);
      setStatus(authMode === "disabled" ? "authenticated" : "unauthenticated");
      queryClient.clear();
      toast.info("Signed out", "Your active session has been closed.");
      if (authMode !== "disabled") {
        router.push("/login");
      }
    }
  }, [authMode, queryClient, router, toast]);

  const refreshUser = useCallback(async (): Promise<UserProfileResponse | null> => {
    const profile = await authApi.getMe();
    setMemorySession(getAccessToken(), profile);
    setUser(profile);
    return profile;
  }, []);

  const hasRole = useCallback(
    (required: UserRole): boolean => {
      return hasMinRole(user?.role, required);
    },
    [user?.role]
  );

  const handleSessionExpiredRedirect = useCallback(() => {
    const currentPath =
      typeof window !== "undefined"
        ? `${window.location.pathname}${window.location.search}`
        : pathname;
    const reason = expiredPrompt?.reason ?? "TOKEN_EXPIRED";
    setExpiredPrompt(null);
    queryClient.clear();
    router.push(`/login?next=${encodeURIComponent(currentPath || "/")}&reason=${reason}`);
  }, [expiredPrompt?.reason, pathname, queryClient, router]);

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      user,
      authMode,
      isAuthenticated: status === "authenticated" && (Boolean(user) || authMode === "disabled"),
      login,
      register,
      logout,
      refreshUser,
      hasRole,
    }),
    [authMode, hasRole, login, logout, refreshUser, register, status, user]
  );

  return (
    <AuthContext.Provider value={value}>
      {children}

      <Modal
        open={Boolean(expiredPrompt)}
        onClose={() => setExpiredPrompt(null)}
        title="Your session has expired"
        description="For your security, active sessions expire or revoke when credentials change."
        size="sm"
        closeOnBackdropClick={false}
        footer={
          <>
            <Button variant="outline" onClick={() => setExpiredPrompt(null)}>
              Stay Here
            </Button>
            <Button variant="primary" onClick={handleSessionExpiredRedirect}>
              Sign In Again
            </Button>
          </>
        }
      >
        <div className="flex items-start gap-3 rounded-[10px] border border-[#FDE68A] bg-[#FFFBEB] p-4 text-[#92400E]">
          <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-[#D97706]" aria-hidden="true" />
          <div className="text-sm leading-relaxed">
            <p className="font-medium">{expiredPrompt?.message}</p>
            <p className="mt-1 opacity-90">
              Sign in again to resume right where you left off.
            </p>
          </div>
        </div>
      </Modal>
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used within an AuthProvider.");
  }
  return context;
}
