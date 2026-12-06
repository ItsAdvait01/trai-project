import { BarChart3, Bug, PieChart, AlertOctagon } from "lucide-react";
import { useId, useMemo, useState } from "react";
import type { BenchmarkResponse } from "../types";
import { DiffViewer } from "./DiffViewer";
import { ModeBadge } from "./ModeBadge";

interface ArenaScreenProps {
  benchmark: BenchmarkResponse;
}

export function ArenaScreen({ benchmark }: ArenaScreenProps) {
  const { models, failure_taxonomy, autopsies } = benchmark;
  const [selectedAutopsyId, setSelectedAutopsyId] = useState<string>(
    autopsies[0]?.id ?? ""
  );
  const [hoveredModel, setHoveredModel] = useState<string | null>(null);
  const autopsySelectId = useId();

  const currentAutopsy = useMemo(
    () => autopsies.find((a) => a.id === selectedAutopsyId) ?? autopsies[0],
    [autopsies, selectedAutopsyId]
  );

  // Donut Chart geometry
  const totalFailures = failure_taxonomy.reduce((acc, item) => acc + item.count, 0);
  const radius = 56;
  const circumference = 2 * Math.PI * radius;
  let runningOffset = 0;

  const resolveTaxonomyColor = (category: string, fallback: string) => {
    if (category.includes("Happy-Path")) return "var(--status-amber)";
    if (category.includes("Regression")) return "var(--status-crimson)";
    if (category.includes("Edge-Case")) return "var(--mode-time-machine)";
    if (category.includes("Invalid")) return "var(--text-muted)";
    return fallback;
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "20px" }}>
      <div className="obs-page-header">
        <div>
          <h1 className="obs-page-title">Frontier Model Benchmark Arena</h1>
          <p className="obs-page-subtitle">
            Pass@1 and failure analysis from recorded model evaluations.
          </p>
        </div>
      </div>

      {/* Top Row: Model Comparison Matrix + Failure Taxonomy Breakdown */}
      <div className="obs-arena-top">
        {/* Model Comparison Matrix */}
        <section className="obs-card" aria-labelledby="matrix-heading">
          <div className="obs-card-header">
            <h2 id="matrix-heading" className="obs-card-title">
              <BarChart3 size={17} color="var(--mode-ablation)" aria-hidden="true" />
              <span>Model Comparison Matrix (Pass@1 by Mode)</span>
            </h2>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "10px", fontSize: "11px" }}>
              <span style={{ display: "inline-flex", alignItems: "center", gap: "5px", color: "#e4be90" }}>
                <span style={{ inlineSize: "10px", blockSize: "10px", background: "var(--mode-ablation)", borderRadius: "2px" }} />
                Ablation
              </span>
              <span style={{ display: "inline-flex", alignItems: "center", gap: "5px", color: "#d3b6cb" }}>
                <span style={{ inlineSize: "10px", blockSize: "10px", background: "var(--mode-time-machine)", borderRadius: "2px" }} />
                Time-Machine
              </span>
              <span style={{ display: "inline-flex", alignItems: "center", gap: "5px", color: "#adc6d6" }}>
                <span style={{ inlineSize: "10px", blockSize: "10px", background: "var(--mode-rule-mixer)", borderRadius: "2px" }} />
                Rule-Mixer
              </span>
            </div>
          </div>

        {models.length === 0 ? (
          <p className="obs-empty-state">No model evaluation records found. Add Workflow 2 JSONL logs to the configured evaluation directory.</p>
        ) : null}
        {/* Grouped Bar Chart SVG */}
          <figure style={{ margin: 0, marginBlockEnd: "16px" }}>
            <svg
              viewBox="0 0 640 215"
              role="img"
              aria-label="Grouped bar chart comparing Pass@1 across Ablation, Time-Machine, and Rule-Mixer for frontier models"
              style={{ width: "100%", height: "auto", display: "block" }}
            >
              <title>Frontier Model Pass@1 by Generation Mode</title>
              {[0, 25, 50, 75, 100].map((tick) => {
                const y = 175 - (tick / 100) * 145;
                return (
                  <g key={tick}>
                    <line
                      x1="44"
                      x2="620"
                      y1={y}
                      y2={y}
                      stroke="#2B2621"
                      strokeDasharray={tick === 0 ? undefined : "3 3"}
                    />
                    <text
                      x="36"
                      y={y + 4}
                      textAnchor="end"
                      fill="#91867A"
                      fontSize="10"
                      fontFamily="JetBrains Mono, monospace"
                    >
                      {tick}%
                    </text>
                  </g>
                );
              })}

              {models.map((m, i) => {
                const groupX = 68 + i * 138;
                const bars = [
                  { label: "Ablation", val: m.ablation_pass1, color: "var(--mode-ablation)", dx: 0 },
                  { label: "Time-Machine", val: m.time_machine_pass1, color: "var(--mode-time-machine)", dx: 30 },
                  { label: "Rule-Mixer", val: m.rule_mixer_pass1, color: "var(--mode-rule-mixer)", dx: 60 },
                ];
                const isDimmed = hoveredModel !== null && hoveredModel !== m.model;

                return (
                  <g
                    key={m.model}
                    style={{ opacity: isDimmed ? 0.45 : 1, transition: "opacity 0.15s ease" }}
                    onMouseEnter={() => setHoveredModel(m.model)}
                    onMouseLeave={() => setHoveredModel(null)}
                  >
                    {bars.map((b) => {
                      const h = (b.val / 100) * 145;
                      const y = 175 - h;
                      return (
                        <g key={b.label}>
                          <rect
                            x={groupX + b.dx}
                            y={y}
                            width="24"
                            height={h}
                            rx="4"
                            fill={b.color}
                          />
                          <text
                            x={groupX + b.dx + 12}
                            y={y - 5}
                            textAnchor="middle"
                            fill="#C7BDB1"
                            fontSize="9"
                            fontFamily="JetBrains Mono, monospace"
                          >
                            {Math.round(b.val)}
                          </text>
                        </g>
                      );
                    })}
                    <text
                      x={groupX + 42}
                      y="196"
                      textAnchor="middle"
                      fill="#F0EBE3"
                      fontSize="11"
                      fontWeight="600"
                    >
                      {m.model}
                    </text>
                  </g>
                );
              })}
            </svg>
          </figure>

          {/* Accessible Matrix Table */}
          <div
            className="obs-table-wrapper obs-scroll"
            role="region"
            aria-label="Model benchmark results table"
            tabIndex={0}
          >
            <table className="obs-table">
              <caption
                style={{
                  textAlign: "start",
                  padding: "8px 12px",
                  fontSize: "12px",
                  color: "var(--text-muted)",
                }}
              >
                Pass@1 (%) by Mode and Regression Break Rate across 42 verified TaskBundles
              </caption>
              <thead>
                <tr>
                  <th scope="col">Model</th>
                  <th scope="col">Ablation</th>
                  <th scope="col">Time-Machine</th>
                  <th scope="col">Rule-Mixer</th>
                  <th scope="col">Overall Pass@1</th>
                  <th scope="col">Regression Break</th>
                  <th scope="col">Avg Latency</th>
                </tr>
              </thead>
              <tbody>
                {models.map((m) => (
                  <tr
                    key={m.model}
                    onMouseEnter={() => setHoveredModel(m.model)}
                    onMouseLeave={() => setHoveredModel(null)}
                  >
                    <th scope="row">
                      <div>{m.model}</div>
                      <div style={{ fontSize: "11px", color: "var(--text-muted)", fontWeight: 400 }}>
                        {m.provider}
                      </div>
                    </th>
                    <td className="obs-mono-num" style={{ color: "#e4be90" }}>
                      {m.ablation_pass1.toFixed(1)}%
                    </td>
                    <td className="obs-mono-num" style={{ color: "#d3b6cb" }}>
                      {m.time_machine_pass1.toFixed(1)}%
                    </td>
                    <td className="obs-mono-num" style={{ color: "#adc6d6" }}>
                      {m.rule_mixer_pass1.toFixed(1)}%
                    </td>
                    <td className="obs-mono-num" style={{ color: "var(--status-pass)", fontWeight: 700 }}>
                      {m.overall_pass1.toFixed(1)}%
                    </td>
                    <td>
                      <span className="obs-badge obs-pill-crimson">
                        <AlertOctagon size={11} aria-hidden="true" />
                        <span>{m.regression_break_rate.toFixed(1)}%</span>
                      </span>
                    </td>
                    <td className="obs-mono-num" style={{ color: "var(--text-secondary)" }}>
                      {m.avg_latency_s.toFixed(1)}s
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        {/* Failure Taxonomy Breakdown */}
        <section className="obs-card" aria-labelledby="taxonomy-heading">
          <div className="obs-card-header">
            <h2 id="taxonomy-heading" className="obs-card-title">
              <PieChart size={17} color="var(--status-crimson)" aria-hidden="true" />
              <span>Failure Taxonomy</span>
            </h2>
            <span
              style={{
                fontFamily: "var(--font-mono)",
                fontSize: "11px",
                color: "var(--text-muted)",
              }}
            >
              {totalFailures} failed runs recorded
            </span>
          </div>

          <div style={{ display: "flex", justifyContent: "center", marginBlockEnd: "16px" }}>
            <svg
              width="160"
              height="160"
              viewBox="0 0 160 160"
              role="img"
              aria-label={`Failure taxonomy donut chart across ${totalFailures} failed model attempts`}
            >
              <title>Failure Taxonomy Distribution</title>
              <circle
                cx="80"
                cy="80"
                r={radius}
                fill="none"
                stroke="#2B2621"
                strokeWidth="18"
              />
              {failure_taxonomy.map((item) => {
                const dash = (item.count / totalFailures) * circumference;
                const dashOffset = -runningOffset;
                runningOffset += dash;
                return (
                  <circle
                    key={item.category}
                    cx="80"
                    cy="80"
                    r={radius}
                    fill="none"
                    stroke={resolveTaxonomyColor(item.category, item.color)}
                    strokeWidth="18"
                    strokeDasharray={`${dash} ${circumference - dash}`}
                    strokeDashoffset={dashOffset}
                    transform="rotate(-90 80 80)"
                  />
                );
              })}
              <text
                x="80"
                y="76"
                textAnchor="middle"
                fill="#F0EBE3"
                fontSize="22"
                fontWeight="700"
                fontFamily="JetBrains Mono, monospace"
              >
                {totalFailures}
              </text>
              <text
                x="80"
                y="94"
                textAnchor="middle"
                fill="#91867A"
                fontSize="11"
              >
                Failures
              </text>
            </svg>
          </div>

          <ul style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
            {failure_taxonomy.map((item) => (
              <li
                key={item.category}
                style={{
                  padding: "10px 12px",
                  borderRadius: "8px",
                  background: "var(--bg-canvas)",
                  border: "1px solid var(--border-subtle)",
                }}
              >
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    marginBlockEnd: "4px",
                  }}
                >
                  <span
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: "8px",
                      fontWeight: 600,
                      fontSize: "13px",
                    }}
                  >
                    <span
                      style={{
                        inlineSize: "10px",
                        blockSize: "10px",
                        borderRadius: "3px",
                        background: resolveTaxonomyColor(item.category, item.color),
                      }}
                    />
                    {item.category}
                  </span>
                  <span className="obs-mono-num" style={{ fontSize: "12px", color: "var(--text-secondary)" }}>
                    {item.count} ({item.percentage.toFixed(1)}%)
                  </span>
                </div>
                <p style={{ fontSize: "11px", color: "var(--text-muted)" }}>{item.description}</p>
              </li>
            ))}
          </ul>
        </section>
      </div>

      {/* Bottom: Side-by-Side Autopsy Viewer */}
      {currentAutopsy && (
        <section className="obs-card" aria-labelledby="autopsy-heading">
          <div className="obs-card-header">
            <h2 id="autopsy-heading" className="obs-card-title">
              <Bug size={17} color="var(--status-amber)" aria-hidden="true" />
              <span>Side-by-Side Autopsy Viewer</span>
            </h2>

            <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "10px" }}>
              <label htmlFor={autopsySelectId} className="obs-label">
                Failed Run:
              </label>
              <select
                id={autopsySelectId}
                className="obs-select"
                value={currentAutopsy.id}
                onChange={(e) => setSelectedAutopsyId(e.target.value)}
              >
                {autopsies.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.id} · {a.model} on {a.task_id} ({a.failure_category})
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              gap: "8px",
              marginBlockEnd: "12px",
            }}
          >
            <span className="obs-badge obs-badge-neutral" style={{ fontFamily: "var(--font-mono)" }}>
              {currentAutopsy.task_id}
            </span>
            <ModeBadge mode={currentAutopsy.mode} />
            <span className="obs-badge obs-pill-crimson">
              <AlertOctagon size={12} aria-hidden="true" />
              <span>{currentAutopsy.failure_category}</span>
            </span>
            <span className="obs-badge obs-badge-neutral">{currentAutopsy.model}</span>
            <span className="obs-badge obs-badge-neutral" style={{ fontFamily: "var(--font-mono)" }}>
              {currentAutopsy.repo}
            </span>
          </div>

          <p style={{ fontSize: "13px", color: "var(--text-secondary)", marginBlockEnd: "14px" }}>
            {currentAutopsy.summary}
          </p>

          <div className="obs-autopsy-grid" style={{ marginBlockEnd: "16px" }}>
            <div>
              <h3
                style={{
                  fontSize: "13px",
                  fontWeight: 600,
                  color: "var(--status-pass)",
                  marginBlockEnd: "8px",
                }}
              >
                ✓ Reference Solution (gold.patch)
              </h3>
              <DiffViewer patch={currentAutopsy.gold_patch} label="gold.patch" />
            </div>

            <div>
              <h3
                style={{
                  fontSize: "13px",
                  fontWeight: 600,
                  color: "var(--status-crimson)",
                  marginBlockEnd: "8px",
                }}
              >
                ✕ AI Attempt (ai_generated.patch — {currentAutopsy.model})
              </h3>
              <DiffViewer patch={currentAutopsy.ai_generated_patch} label="ai_generated.patch" />
            </div>
          </div>

          <div>
            <h3
              id="traceback-label"
              style={{
                fontSize: "13px",
                fontWeight: 600,
                color: "#e4a8ab",
                marginBlockEnd: "8px",
              }}
            >
              Exact Grading Failure Traceback (Caught by Hidden test.patch)
            </h3>
            <pre
              className="obs-traceback-pre obs-scroll"
              role="region"
              aria-labelledby="traceback-label"
              tabIndex={0}
            >
              <code>{currentAutopsy.traceback}</code>
            </pre>
          </div>
        </section>
      )}
    </div>
  );
}
