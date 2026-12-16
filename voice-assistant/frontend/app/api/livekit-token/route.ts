import { NextRequest, NextResponse } from "next/server";
import { AccessToken } from "livekit-server-sdk";

export async function GET(req: NextRequest) {
  const apiKey = process.env.LIVEKIT_API_KEY;
  const apiSecret = process.env.LIVEKIT_API_SECRET;
  if (!apiKey || !apiSecret) {
    return NextResponse.json(
      { error: "LiveKit credentials are not configured" },
      { status: 500 },
    );
  }

  const authHeader = req.headers.get("authorization");
  if (!authHeader || !authHeader.startsWith("Bearer ")) {
    return NextResponse.json({ error: "Authentication required" }, { status: 401 });
  }

  const apiBase =
    process.env.NEXT_PUBLIC_API_URL?.trim().replace(/\/+$/, "") ||
    (process.env.NODE_ENV !== "production" ? "http://localhost:8000/api/v1" : "");
  if (!apiBase) {
    return NextResponse.json(
      { error: "NEXT_PUBLIC_API_URL is not configured" },
      { status: 500 },
    );
  }

  const userRes = await fetch(`${apiBase}/users/me`, {
    headers: { Authorization: authHeader },
    cache: "no-store",
  });
  if (!userRes.ok) {
    return NextResponse.json({ error: "Invalid or expired token" }, { status: 401 });
  }
  const user = (await userRes.json()) as { id: number; full_name?: string; username?: string };

  const url = new URL(req.url);
  const room = url.searchParams.get("room") || `interview_${user.id}_${Date.now()}`;

  const at = new AccessToken(apiKey, apiSecret, {
    identity: `user_${user.id}`,
    name: user.full_name || user.username || "candidate",
    metadata: JSON.stringify({ user_id: user.id }),
    ttl: "15m",
  });
  at.addGrant({ roomJoin: true, room, canPublish: true, canPublishData: true, canSubscribe: true });

  const token = await at.toJwt();
  return new Response(token, { status: 200 });
}
