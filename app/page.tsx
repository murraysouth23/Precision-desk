"use client";

import { useEffect, useMemo, useState } from "react";
import type { SimResult } from "@/lib/sim";

function sparkPath(values: number[], width = 320, height = 64): string {
  if (!values.length) return "";
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const span = hi - lo || 1;
  return values
    .map((v, i) => {
      const x = (i / Math.max(values.length - 1, 1)) * width;
      const y = height - ((v - lo) / span) * (height - 8) - 4;
      return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
}

export default function HomePage() {
  const [result, setResult] = useState<SimResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  const run = async () => {
    setError(null);
    setPending(true);
    try {
      const res = await fetch("/api/simulate", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ startingBalance: 280 }),
      });
      if (!res.ok) throw new Error(`simulate_${res.status}`);
      setResult((await res.json()) as SimResult);
    } catch {
      setError("Simulation failed. Retry in a moment.");
    } finally {
      setPending(false);
    }
  };

  useEffect(() => {
    void run();
  }, []);

  const pnl = useMemo(() => {
    if (!result) return 0;
    return result.endingEquity - result.startingBalance;
  }, [result]);

  const path = useMemo(
    () => (result ? sparkPath(result.equityCurve) : ""),
    [result],
  );

  return (
    <main className="shell">
      <section className="hero">
        <p className="pill">Paper-first · Solana memecoin desk</p>
        <h1 className="brand">
          Precision
          <br />
          <span>Desk</span>
        </h1>
        <p className="lede">
          A veto pipeline that fixes the viral bot’s real failure modes: volume lag,
          tick whipsaws, and bundled wallets — then scores only what survives.
        </p>
        <div className="cta-row">
          <button className="btn" onClick={run} disabled={pending}>
            {pending ? "Running tape…" : "Run paper session"}
          </button>
          <a className="btn btn-ghost" href="#tape">
            Inspect sample tape
          </a>
          <span className="badge">
            <span className="dot" />
            Sample market tape · not live capital
          </span>
        </div>
        <div className="pipeline" aria-label="Agent pipeline">
          <span>Scout</span>
          <span>Filter</span>
          <span>Analyst</span>
          <span>Executor</span>
          <span>Risk</span>
          <span>Logger</span>
        </div>
      </section>

      <section className="panel" id="tape">
        <h2>Session tape</h2>
        <p className="sub">
          Deterministic sample book: young velocity entries, cluster vetoes, parabolic
          analyst rejects, and candle-close trailing exits.
        </p>

        {error && <p className="sub">{error}</p>}

        <div className="metrics">
          <div className="metric">
            <div className="label">Equity</div>
            <div className={`value ${pnl >= 0 ? "up" : "down"}`}>
              ${result ? result.endingEquity.toFixed(2) : "—"}
            </div>
          </div>
          <div className="metric">
            <div className="label">Cash</div>
            <div className="value">${result ? result.endingCash.toFixed(2) : "—"}</div>
          </div>
          <div className="metric">
            <div className="label">Entries / Exits</div>
            <div className="value">
              {result ? `${result.entries} / ${result.exits}` : "—"}
            </div>
          </div>
          <div className="metric">
            <div className="label">Whipsaw guard</div>
            <div className={`value ${result?.whipsawProtected ? "up" : "down"}`}>
              {result ? (result.whipsawProtected ? "ON" : "OFF") : "—"}
            </div>
          </div>
        </div>

        <svg className="spark" viewBox="0 0 320 64" role="img" aria-label="Equity curve">
          <path d={path} fill="none" stroke="#1c6e8c" strokeWidth="2.5" />
        </svg>

        <div className="split">
          <div>
            <h2>Vetoes</h2>
            <p className="sub">Any upstream agent can kill the trade.</p>
            <table className="table">
              <thead>
                <tr>
                  <th>Agent</th>
                  <th>Symbol</th>
                  <th>Reason</th>
                </tr>
              </thead>
              <tbody>
                {(result?.vetoes ?? []).map((v, i) => (
                  <tr key={`${v.symbol}-${i}`}>
                    <td>
                      <span className="agent">{v.agent}</span>
                    </td>
                    <td className="mono">{v.symbol}</td>
                    <td>{v.reason}</td>
                  </tr>
                ))}
                {!result?.vetoes?.length && (
                  <tr>
                    <td colSpan={3}>Waiting for tape…</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>

          <div>
            <h2>Fills</h2>
            <p className="sub">8% sizing, single entry, paper slippage applied.</p>
            <table className="table">
              <thead>
                <tr>
                  <th>Side</th>
                  <th>Symbol</th>
                  <th>USD</th>
                </tr>
              </thead>
              <tbody>
                {(result?.fills ?? []).map((f) => (
                  <tr key={f.id}>
                    <td className="mono">{f.side.toUpperCase()}</td>
                    <td className="mono">{f.symbol}</td>
                    <td className="mono">${f.sizeUsd.toFixed(2)}</td>
                  </tr>
                ))}
                {!result?.fills?.length && (
                  <tr>
                    <td colSpan={3}>No fills yet</td>
                  </tr>
                )}
              </tbody>
            </table>

            <h2 style={{ marginTop: 28 }}>Open positions</h2>
            <table className="table">
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Entry</th>
                  <th>Trail</th>
                </tr>
              </thead>
              <tbody>
                {(result?.positions ?? []).map((p) => (
                  <tr key={p.mint}>
                    <td className="mono">{p.symbol}</td>
                    <td className="mono">${p.entry.toPrecision(4)}</td>
                    <td className="mono">{p.trailing ? "ON" : "off"}</td>
                  </tr>
                ))}
                {!result?.positions?.length && (
                  <tr>
                    <td colSpan={3}>Flat</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <section className="panel">
        <h2>Precision upgrades</h2>
        <p className="sub">Built against the blueprint’s own critical reality check.</p>
        <ul className="fixes">
          {(
            result?.improvements ?? [
              "Adaptive volume lets young high-velocity pools through",
              "Cluster ownership vetoes bundled insider wallets",
              "TWAP / candle-close stops ignore single toxic ticks",
            ]
          ).map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      </section>

      <p className="footer-note">
        This app runs on a labeled sample tape by default. Optional model scoring reads{" "}
        <code>XAI_API_KEY</code> from app secrets when you bind it — never from the browser.
        Memecoins are adversarial; paper mode only until you deliberately wire live swaps.
      </p>
    </main>
  );
}
