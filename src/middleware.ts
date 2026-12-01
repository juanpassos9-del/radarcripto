import { NextRequest, NextResponse } from "next/server";
import { COOKIE_NAME, verifySession } from "@/lib/auth";

export async function middleware(request: NextRequest) {
  if (process.env.NEXUS_PUBLIC_MODE === "true") {
    if (request.nextUrl.pathname === "/login") return NextResponse.redirect(new URL("/", request.url));
    return NextResponse.next();
  }

  const token = request.cookies.get(COOKIE_NAME)?.value;
  const email = token ? await verifySession(token) : null;
  const isLogin = request.nextUrl.pathname === "/login";

  if (email && isLogin) return NextResponse.redirect(new URL("/", request.url));
  if (!email && !isLogin) return NextResponse.redirect(new URL("/login", request.url));
  return NextResponse.next();
}

// API endpoints must return their own JSON 401/4xx responses. Redirecting
// market fetches to /login makes the browser receive HTML where charts expect JSON.
export const config = { matcher: ["/((?!api/(?:auth|market)(?:/|$)|health|_next/static|_next/image|favicon.ico).*)"] };
