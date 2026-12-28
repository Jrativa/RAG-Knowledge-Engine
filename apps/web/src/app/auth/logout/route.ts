import { NextResponse, type NextRequest } from "next/server";

import { config } from "@/lib/config";
import { isSameOrigin } from "@/lib/same-origin";
import { clearSession } from "@/lib/session";

/** Sign out with a POST from this origin, so other sites cannot sign users out. */
export async function POST(request: NextRequest) {
  const { publicUrl } = config();
  if (!isSameOrigin(request.headers, publicUrl.origin)) {
    return new NextResponse("Cross-origin sign-out refused", { status: 403 });
  }
  await clearSession();
  return NextResponse.redirect(new URL("/signin?signedOut=1", publicUrl), 303);
}
