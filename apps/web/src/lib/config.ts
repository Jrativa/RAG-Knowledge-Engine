import "server-only";

/** Server-side settings for the dashboard, read once from the environment. */
export type WebConfig = {
  /** Base URL of the Knowledge Engine API, reached from this server only. */
  apiUrl: string;
  /** Public origin of this dashboard, used to build the OIDC redirect URI. */
  publicUrl: URL;
  oidc: {
    issuer: URL;
    clientId: string;
    clientSecret: string | null;
    scope: string;
    /** Extra authorization parameter some issuers need to mint API tokens. */
    audience: string | null;
  };
  /** Key material for encrypting session cookies. */
  sessionSecret: string;
};

export class ConfigError extends Error {}

type Environment = Readonly<Record<string, string | undefined>>;

const LOOPBACK = new Set(["127.0.0.1", "localhost", "[::1]"]);

function required(env: Environment, name: string): string {
  const value = env[name]?.trim();
  if (!value) {
    throw new ConfigError(`Set ${name}`);
  }
  return value;
}

function optional(env: Environment, name: string): string | null {
  return env[name]?.trim() || null;
}

function flag(env: Environment, name: string): boolean {
  const value = optional(env, name);
  if (value === null || value === "false") return false;
  if (value === "true") return true;
  throw new ConfigError(`${name} must be true or false`);
}

/**
 * Parse a URL that must use HTTPS, except on a loopback host or when the
 * operator allows HTTP for a private network such as a Compose network.
 */
export function secureUrl(value: string, name: string, allowHttp = false): URL {
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new ConfigError(`${name} must be an absolute URL`);
  }
  const http = url.protocol === "http:" && (allowHttp || LOOPBACK.has(url.hostname));
  if (!(url.protocol === "https:" || http)) {
    throw new ConfigError(`${name} must use HTTPS unless it is a loopback URL`);
  }
  if (url.username || url.password || url.search || url.hash) {
    throw new ConfigError(`${name} must not contain credentials, a query, or a fragment`);
  }
  return url;
}

export function parseConfig(env: Environment): WebConfig {
  // Access tokens travel to the API, so plain HTTP needs an explicit opt-in.
  const apiUrl = secureUrl(
    required(env, "KE_WEB_API_URL"),
    "KE_WEB_API_URL",
    flag(env, "KE_WEB_API_ALLOW_HTTP"),
  );
  const publicUrl = secureUrl(
    required(env, "KE_WEB_PUBLIC_URL"),
    "KE_WEB_PUBLIC_URL",
  );
  if (publicUrl.pathname !== "/") {
    throw new ConfigError("KE_WEB_PUBLIC_URL must be an origin without a path");
  }
  const issuer = new URL(required(env, "KE_WEB_OIDC_ISSUER"));
  if (issuer.protocol !== "https:") {
    throw new ConfigError("KE_WEB_OIDC_ISSUER must use HTTPS");
  }
  const sessionSecret = required(env, "KE_WEB_SESSION_SECRET");
  if (sessionSecret.length < 32) {
    throw new ConfigError("KE_WEB_SESSION_SECRET must have at least 32 characters");
  }
  return {
    apiUrl: apiUrl.href.replace(/\/$/, ""),
    publicUrl,
    oidc: {
      issuer,
      clientId: required(env, "KE_WEB_OIDC_CLIENT_ID"),
      clientSecret: optional(env, "KE_WEB_OIDC_CLIENT_SECRET"),
      scope: optional(env, "KE_WEB_OIDC_SCOPE") ?? "openid profile email",
      audience: optional(env, "KE_WEB_OIDC_AUDIENCE"),
    },
    sessionSecret,
  };
}

let cached: WebConfig | undefined;

export function config(): WebConfig {
  cached ??= parseConfig(process.env);
  return cached;
}
