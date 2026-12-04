import { NextResponse } from "next/server";
import { runPaperSimulation } from "@/lib/sim";

export const dynamic = "force-dynamic";

export async function POST(request: Request) {
  let startingBalance = 280;
  try {
    const body = (await request.json()) as { startingBalance?: number };
    if (typeof body.startingBalance === "number" && body.startingBalance > 0) {
      startingBalance = Math.min(body.startingBalance, 1_000_000);
    }
  } catch {
    // empty body is fine
  }
  const result = runPaperSimulation(startingBalance);
  return NextResponse.json(result, {
    headers: { "cache-control": "private, no-store" },
  });
}

export async function GET() {
  const result = runPaperSimulation(280);
  return NextResponse.json(result, {
    headers: { "cache-control": "private, no-store" },
  });
}
