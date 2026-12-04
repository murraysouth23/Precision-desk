import { NextResponse } from "next/server";
import { z } from "zod";
import { quantScore, type Candidate } from "@/lib/sim";

export const dynamic = "force-dynamic";

const Body = z.object({
  symbol: z.string().min(1).max(32),
  mint: z.string().min(1).max(128),
  priceUsd: z.number().nonnegative(),
  liquidityUsd: z.number().nonnegative(),
  volumeH1: z.number().nonnegative(),
  volumeM5: z.number().nonnegative(),
  uniqueBuys15m: z.number().int().nonnegative(),
  buysH1: z.number().int().nonnegative(),
  sellsH1: z.number().int().nonnegative(),
  priceChangeM5: z.number(),
  poolAgeMin: z.number().nonnegative(),
  safety: z.object({
    mintRevoked: z.boolean(),
    freezeRevoked: z.boolean(),
    lpLockedPct: z.number().nullable(),
    top10Pct: z.number().nullable(),
    clusterPct: z.number().nullable(),
    fundingClusterSize: z.number().nullable(),
    honeypotOk: z.boolean(),
    verified: z.boolean(),
  }),
});

export async function POST(request: Request) {
  let parsed: z.infer<typeof Body>;
  try {
    parsed = Body.parse(await request.json());
  } catch {
    return NextResponse.json({ error: "invalid_body" }, { status: 400 });
  }

  const candidate = parsed as Candidate;
  const quant = quantScore(candidate);
  const key = process.env.XAI_API_KEY?.trim();

  if (!key) {
    return NextResponse.json(
      {
        quantScore: quant,
        grokScore: null,
        compositeScore: quant,
        usedGrok: false,
        rationale: "Sample / quant-only — set XAI_API_KEY in app secrets for live model scoring",
        sampleData: true,
      },
      { headers: { "cache-control": "private, no-store" } },
    );
  }

  try {
    const resp = await fetch("https://api.x.ai/v1/chat/completions", {
      method: "POST",
      headers: {
        authorization: `Bearer ${key}`,
        "content-type": "application/json",
      },
      body: JSON.stringify({
        model: "grok-3",
        temperature: 0.1,
        messages: [
          {
            role: "system",
            content:
              'Score Solana memecoin momentum vs rug risk. Return ONLY JSON: {"score":0-1,"rationale":"one sentence"}',
          },
          {
            role: "user",
            content: JSON.stringify({ ...parsed, quant_score_hint: quant }),
          },
        ],
      }),
    });
    if (!resp.ok) {
      throw new Error(`xai_${resp.status}`);
    }
    const data = (await resp.json()) as {
      choices?: { message?: { content?: string } }[];
    };
    const text = data.choices?.[0]?.message?.content ?? "";
    const match = text.match(/\{[\s\S]*\}/);
    const grok = match ? (JSON.parse(match[0]) as { score?: number; rationale?: string }) : {};
    const grokScore = Math.max(0, Math.min(1, Number(grok.score ?? quant)));
    const composite = 0.45 * quant + 0.55 * grokScore;
    return NextResponse.json(
      {
        quantScore: quant,
        grokScore,
        compositeScore: Math.round(composite * 10000) / 10000,
        usedGrok: true,
        rationale: grok.rationale ?? "model scored",
        sampleData: false,
      },
      { headers: { "cache-control": "private, no-store" } },
    );
  } catch {
    return NextResponse.json(
      {
        quantScore: quant,
        grokScore: null,
        compositeScore: quant,
        usedGrok: false,
        rationale: "model unreachable — quant fallback",
        sampleData: false,
      },
      { headers: { "cache-control": "private, no-store" } },
    );
  }
}
