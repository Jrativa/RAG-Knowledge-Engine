import "server-only";

import { cache } from "react";

import { api, expectOk } from "@/lib/api";

export type Me = { id: string; email: string | null; displayName: string | null };

/** The signed-in human, read once per request. */
export const currentUser = cache(async (): Promise<Me> => {
  const profile = await expectOk(await (await api()).GET("/v1/me"));
  if (!("email" in profile)) {
    // A service key never reaches the dashboard session.
    throw new Error("The session does not belong to a human");
  }
  return { id: profile.id, email: profile.email, displayName: profile.display_name };
});
