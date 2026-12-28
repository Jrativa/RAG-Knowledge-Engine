/** True when a state-changing request comes from a page on this origin. */
export function isSameOrigin(headers: Headers, origin: string): boolean {
  const site = headers.get("sec-fetch-site");
  if (site !== null) {
    return site === "same-origin";
  }
  return headers.get("origin") === origin;
}
