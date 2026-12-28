import { EncryptJWT, jwtDecrypt, type JWTPayload } from "jose";

/** What a sealed value is for. Unsealing checks it, so values cannot be swapped. */
export type Purpose = "session" | "login";

const ISSUER = "knowledge-engine-web";

async function key(secret: string): Promise<Uint8Array> {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(`knowledge-engine-web:${secret}`),
  );
  return new Uint8Array(digest);
}

/** Encrypt and authenticate a payload that expires after maxAge seconds. */
export async function seal(
  payload: Record<string, unknown>,
  purpose: Purpose,
  maxAge: number,
  secret: string,
): Promise<string> {
  return new EncryptJWT(payload as JWTPayload)
    .setProtectedHeader({ alg: "dir", enc: "A256GCM" })
    .setIssuer(ISSUER)
    .setAudience(purpose)
    .setIssuedAt()
    .setExpirationTime(`${Math.max(1, Math.floor(maxAge))}s`)
    .encrypt(await key(secret));
}

/** Return the payload, or null if the value is forged, expired, or misused. */
export async function unseal(
  value: string,
  purpose: Purpose,
  secret: string,
): Promise<JWTPayload | null> {
  try {
    const { payload } = await jwtDecrypt(value, await key(secret), {
      issuer: ISSUER,
      audience: purpose,
      keyManagementAlgorithms: ["dir"],
      contentEncryptionAlgorithms: ["A256GCM"],
    });
    return payload;
  } catch {
    // Any failure means the browser holds no usable value.
    return null;
  }
}
