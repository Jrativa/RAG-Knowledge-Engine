import { NextResponse, type NextRequest } from "next/server";

import { config } from "@/lib/config";
import { startLogin } from "@/lib/oidc";

export async function GET(request: NextRequest) {
  try {
    const url = await startLogin(request.nextUrl.searchParams.get("returnTo"));
    return NextResponse.redirect(url, 303);
  } catch (error) {
    console.error("Sign-in could not start:", (error as Error).name);
    return NextResponse.redirect(
      new URL("/signin?error=unavailable", config().publicUrl),
      303,
    );
  }
}
