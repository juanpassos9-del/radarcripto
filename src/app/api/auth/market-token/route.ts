import { NextRequest, NextResponse } from "next/server";
import { randomUUID } from "node:crypto";
import { COOKIE_NAME, createMarketToken, verifySession } from "@/lib/auth";

export const dynamic = "force-dynamic";
const GUEST_COOKIE_NAME = "nexus_guest_id";
const GUEST_COOKIE_SECONDS = 60 * 60 * 24 * 30;

export async function GET(request: NextRequest) {
  const session = request.cookies.get(COOKIE_NAME)?.value;
  const sessionEmail = session ? await verifySession(session) : null;
  const publicMode = process.env.NEXUS_PUBLIC_MODE === "true";
  if (!sessionEmail && !publicMode) return NextResponse.json({ error: "Sessão inválida." }, { status: 401, headers: { "Cache-Control": "no-store" } });

  const use = request.nextUrl.searchParams.get("use");
  if (use !== "api" && use !== "ws") return NextResponse.json({ error: "Tipo de token inválido." }, { status: 400, headers: { "Cache-Control": "no-store" } });

  try {
    const existingGuestId = request.cookies.get(GUEST_COOKIE_NAME)?.value;
    const guestId = existingGuestId && /^[0-9a-f-]{36}$/i.test(existingGuestId) ? existingGuestId : randomUUID();
    const email = sessionEmail ?? `guest-${guestId}@nexus.local`;
    const expiresIn = use === "api" ? 60 : 45;
    const token = await createMarketToken(email, use, expiresIn);
    const response = NextResponse.json({ token, expiresIn }, { headers: { "Cache-Control": "no-store, private" } });
    if (!sessionEmail && guestId !== existingGuestId) {
      response.cookies.set(GUEST_COOKIE_NAME, guestId, {
        httpOnly: true,
        secure: request.nextUrl.protocol === "https:",
        sameSite: "lax",
        path: "/",
        maxAge: GUEST_COOKIE_SECONDS,
      });
    }
    return response;
  } catch {
    return NextResponse.json({ error: "Autenticação da API não configurada." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
