export const DEFAULT_RETURN_TO = "/workspaces";

/**
 * Accept only a local path for post-login navigation, so a crafted link
 * cannot send a signed-in user to another site.
 */
export function safeReturnTo(value: string | null | undefined): string {
  if (
    !value ||
    value.length > 2048 ||
    !value.startsWith("/") ||
    value.startsWith("//") ||
    value.startsWith("/\\") ||
    /[\u0000-\u001f\u007f\\]/.test(value) ||
    value.startsWith("/auth/")
  ) {
    return DEFAULT_RETURN_TO;
  }
  return value;
}
