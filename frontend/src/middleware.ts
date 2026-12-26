import { type NextRequest, NextResponse } from "next/server";

import { createMiddlewareClient } from "@/lib/supabase/middleware";
import { isSignInCookie, isSignInOver } from "@/lib/supabase/savedSignIn";

const PROTECTED_PREFIXES = [
  "/dashboard",
  "/upload",
  "/session",
  "/settings",
  "/results",
  "/onboarding",
];

export async function middleware(request: NextRequest) {
  const { supabase, response } = createMiddlewareClient(request);
  const {
    data: { user },
    error,
  } = await supabase.auth.getUser();

  const { pathname } = request.nextUrl;
  const isProtected = PROTECTED_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
  );

  let answer = response;
  if (isProtected && !user) {
    const loginUrl = request.nextUrl.clone();
    loginUrl.pathname = "/login";
    loginUrl.search = "";
    answer = NextResponse.redirect(loginUrl);
  }

  // The sign-in page trusts a saved session and sends the student to the dashboard, so one that is over
  // would bounce between the two.
  if (isSignInOver(error)) {
    for (const { name } of request.cookies.getAll()) {
      if (isSignInCookie(name)) answer.cookies.delete(name);
    }
  }

  return answer;
}

export const config = {
  matcher: [
    "/((?!_next/static|_next/image|favicon.ico|sitemap.xml|robots.txt|.*\\.(?:svg|png|jpg|jpeg|gif|webp)$).*)",
  ],
};
