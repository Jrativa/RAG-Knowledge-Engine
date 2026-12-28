import "server-only";

import * as client from "openid-client";

import { config } from "@/lib/config";
import { safeReturnTo } from "@/lib/return-to";
import { takeLogin, writeLogin, writeSession } from "@/lib/session";

/** Without expires_in, assume a short lifetime rather than trust the cookie. */
const DEFAULT_LIFETIME = 300;
const MAX_LIFETIME = 12 * 60 * 60;

export class LoginFailed extends Error {}

let discovered: Promise<client.Configuration> | undefined;

function oidc(): Promise<client.Configuration> {
  const { oidc: settings } = config();
  discovered ??= client
    .discovery(
      settings.issuer,
      settings.clientId,
      undefined,
      settings.clientSecret
        ? client.ClientSecretPost(settings.clientSecret)
        : client.None(),
    )
    .catch((error: unknown) => {
      discovered = undefined;
      throw error;
    });
  return discovered;
}

export function redirectUri(): string {
  return new URL("/auth/callback", config().publicUrl).href;
}

/** Start an authorization code flow with PKCE and return the issuer URL. */
export async function startLogin(returnTo: string | null): Promise<URL> {
  const settings = config().oidc;
  const verifier = client.randomPKCECodeVerifier();
  const transaction = {
    state: client.randomState(),
    nonce: client.randomNonce(),
    verifier,
    returnTo: safeReturnTo(returnTo),
  };
  const parameters: Record<string, string> = {
    redirect_uri: redirectUri(),
    scope: settings.scope,
    code_challenge: await client.calculatePKCECodeChallenge(verifier),
    code_challenge_method: "S256",
    state: transaction.state,
    nonce: transaction.nonce,
  };
  if (settings.audience) {
    parameters.audience = settings.audience;
  }
  const url = client.buildAuthorizationUrl(await oidc(), parameters);
  await writeLogin(transaction);
  return url;
}

/**
 * Redeem the callback once, store the access token, and return where to go.
 * The callback URL is rebuilt on the public origin so that it matches the
 * registered redirect URI behind a reverse proxy.
 */
export async function finishLogin(search: string): Promise<string> {
  const transaction = await takeLogin();
  if (!transaction) {
    throw new LoginFailed("The sign-in attempt expired or was already used");
  }
  const callback = new URL(`/auth/callback${search}`, config().publicUrl);
  const tokens = await client.authorizationCodeGrant(await oidc(), callback, {
    pkceCodeVerifier: transaction.verifier,
    expectedState: transaction.state,
    expectedNonce: transaction.nonce,
    idTokenExpected: true,
  });
  const lifetime = Math.min(tokens.expiresIn() ?? DEFAULT_LIFETIME, MAX_LIFETIME);
  if (lifetime <= 0) {
    throw new LoginFailed("The issuer returned an expired access token");
  }
  await writeSession({
    accessToken: tokens.access_token,
    expiresAt: Math.floor(Date.now() / 1000) + lifetime,
  });
  return transaction.returnTo;
}
