import "server-only";

import createClient from "openapi-fetch";
import { headers } from "next/headers";
import { notFound, redirect } from "next/navigation";

import type { paths } from "@/lib/api-schema";
import { config } from "@/lib/config";
import { readSession } from "@/lib/session";

export type Api = ReturnType<typeof createClient<paths>>;

/** An unsuccessful API response that the page cannot recover from. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {
    super(`Knowledge Engine API returned ${status}: ${detail}`);
  }
}

export function detailOf(error: unknown): string {
  if (error && typeof error === "object" && "detail" in error) {
    const detail = (error as { detail: unknown }).detail;
    if (typeof detail === "string") {
      return detail;
    }
    if (Array.isArray(detail)) {
      return "The request is invalid";
    }
  }
  return "Unexpected response";
}

async function signInPath(): Promise<string> {
  const path = (await headers()).get("x-ke-path") ?? "/workspaces";
  return `/signin?returnTo=${encodeURIComponent(path)}`;
}

/** An API client acting as the signed-in human. Redirects to sign-in otherwise. */
export async function api(): Promise<Api> {
  const session = await readSession();
  if (!session) {
    redirect(await signInPath());
  }
  return createClient<paths>({
    baseUrl: config().apiUrl,
    headers: { Authorization: `Bearer ${session.accessToken}` },
    // Responses are per user and tenant: never let a cache share them.
    fetch: (request) => fetch(request, { cache: "no-store", redirect: "manual" }),
  });
}

type Result<T> = { data?: T; error?: unknown; response: Response };

/** Like expectOk, but returns null for 403 so the page can explain the restriction. */
export async function expectAllowed<T>(result: Result<T>): Promise<T | null> {
  if (result.response.status === 403) {
    return null;
  }
  return expectOk(result);
}

/** Return the data, or leave the page: sign-in for 401 and not-found for 404. */
export async function expectOk<T>(result: Result<T>): Promise<T> {
  const { response } = result;
  if (response.ok && result.data !== undefined) {
    return result.data;
  }
  if (response.status === 401) {
    redirect(await signInPath());
  }
  if (response.status === 404) {
    notFound();
  }
  throw new ApiError(response.status, detailOf(result.error));
}

/** Outcome of a form submission, shown next to the form. */
export type FormState = {
  error?: string;
  ok?: string;
  /** A follow-up page for the outcome, such as the job an upload queued. */
  link?: { href: string; label: string };
  /**
   * A one-time secret, such as a new API key. It reaches the browser only in
   * this action response and is never stored by the dashboard.
   */
  secret?: string;
};

const MESSAGES: Record<number, string> = {
  403: "You do not have permission to do that in this workspace.",
  404: "It no longer exists, or you cannot access it.",
  409: "That conflicts with the current state. Refresh and try again.",
  413: "The file exceeds the upload size limit.",
  415: "Only PDF and TXT files are supported.",
  429: "Too many requests. Wait a minute and try again.",
  503: "The service is temporarily unavailable. Try again shortly.",
};

/** Turn a failed mutation into a message, or leave the page on 401. */
export async function formError(result: Result<unknown>): Promise<FormState> {
  const status = result.response.status;
  if (status === 401) {
    redirect(await signInPath());
  }
  if (status === 400 || status === 409 || status === 422) {
    const detail = detailOf(result.error);
    const generic = detail === "The request is invalid" || detail === "Unexpected response";
    return { error: generic ? "Check the values and try again." : detail };
  }
  return { error: MESSAGES[status] ?? "Something went wrong. Try again." };
}
