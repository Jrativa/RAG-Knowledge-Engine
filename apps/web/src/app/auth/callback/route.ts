import { NextResponse, type NextRequest } from "next/server";

import { config } from "@/lib/config";
import { finishLogin } from "@/lib/oidc";
import { SessionTooLarge } from "@/lib/session";

function signIn(error: string): NextResponse {
  return NextResponse.redirect(
    new URL(`/signin?error=${error}`, config().publicUrl),
    303,
  );
}

export async function GET(request: NextRequest) {
  if (request.nextUrl.searchParams.has("error")) {
    return signIn("denied");
  }
  try {
    const returnTo = await finishLogin(request.nextUrl.search);
    return NextResponse.redirect(new URL(returnTo, config().publicUrl), 303);
  } catch (error) {
    // Log only the error class: messages may echo issuer responses.
    console.error("Sign-in failed:", (error as Error).name);
    return signIn(error instanceof SessionTooLarge ? "token_too_large" : "failed");
  }
}
