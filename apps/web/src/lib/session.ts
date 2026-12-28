import "server-only";

import { cookies } from "next/headers";

import { config } from "@/lib/config";
import { seal, unseal } from "@/lib/seal";

/** Browsers cap a cookie near 4 KiB; refuse rather than drop it silently. */
export const MAX_COOKIE_BYTES = 3_800;
const LOGIN_MAX_AGE = 600;

export type Session = { accessToken: string; expiresAt: number };
export type LoginTransaction = {
  state: string;
  nonce: string;
  verifier: string;
  returnTo: string;
};

export class SessionTooLarge extends Error {}

function secure(): boolean {
  return config().publicUrl.protocol === "https:";
}

/** `__Host-` binds the cookie to this origin, which browsers allow only over HTTPS. */
export function sessionCookieName(isSecure: boolean): string {
  return isSecure ? "__Host-ke_session" : "ke_session";
}

function loginCookieName(isSecure: boolean): string {
  return isSecure ? "__Host-ke_login" : "ke_login";
}

function options(maxAge: number) {
  return {
    httpOnly: true,
    secure: secure(),
    sameSite: "lax" as const,
    path: "/",
    maxAge,
  };
}

export async function readSession(): Promise<Session | null> {
  const value = (await cookies()).get(sessionCookieName(secure()))?.value;
  if (!value) {
    return null;
  }
  const payload = await unseal(value, "session", config().sessionSecret);
  if (
    typeof payload?.accessToken !== "string" ||
    typeof payload.expiresAt !== "number" ||
    payload.expiresAt * 1000 <= Date.now()
  ) {
    return null;
  }
  return { accessToken: payload.accessToken, expiresAt: payload.expiresAt };
}

export async function writeSession(session: Session): Promise<void> {
  const maxAge = session.expiresAt - Math.floor(Date.now() / 1000);
  const value = await seal(session, "session", maxAge, config().sessionSecret);
  if (value.length > MAX_COOKIE_BYTES) {
    throw new SessionTooLarge("The access token is too large for a session cookie");
  }
  (await cookies()).set(sessionCookieName(secure()), value, options(maxAge));
}

export async function clearSession(): Promise<void> {
  (await cookies()).delete({ name: sessionCookieName(secure()), path: "/" });
}

export async function writeLogin(transaction: LoginTransaction): Promise<void> {
  const value = await seal(
    transaction,
    "login",
    LOGIN_MAX_AGE,
    config().sessionSecret,
  );
  (await cookies()).set(loginCookieName(secure()), value, options(LOGIN_MAX_AGE));
}

/** Read and delete the login transaction, so each one completes at most once. */
export async function takeLogin(): Promise<LoginTransaction | null> {
  const jar = await cookies();
  const name = loginCookieName(secure());
  const value = jar.get(name)?.value;
  jar.delete({ name, path: "/" });
  if (!value) {
    return null;
  }
  const payload = await unseal(value, "login", config().sessionSecret);
  const { state, nonce, verifier, returnTo } = payload ?? {};
  if (
    typeof state !== "string" ||
    typeof nonce !== "string" ||
    typeof verifier !== "string" ||
    typeof returnTo !== "string"
  ) {
    return null;
  }
  return { state, nonce, verifier, returnTo };
}
