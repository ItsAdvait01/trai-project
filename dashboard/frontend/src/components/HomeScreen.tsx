import {
  Activity,
  ArrowRight,
  CheckCircle2,
  Cpu,
  Filter,
  GitBranch,
  Play,
  ShieldCheck,
  Terminal,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type {
  FactoryLogEntry,
  FunnelStage,
  OverviewKPIs,
  OverviewResponse,
  TaskBundle,
  TaskMode,
} from "../types";
import { ModeBadge } from "./ModeBadge";

interface HomeScreenProps {
  overview: OverviewResponse;
  onTaskGenerated: (task: TaskBundle, kpis: OverviewKPIs, funnel: FunnelStage[]) => void;
  onInspectTask: (taskId: string) => void;
}

export function HomeScreen({ overview, onTaskGenerated, onInspectTask }: HomeScreenProps) {
  const { kpis, funnel, options } = overview;

  const [repo, setRepo] = useState<string>(options.repos[0] ?? "pallets/click");
  const [mode, setMode] = useState<TaskMode>(options.modes[0] ?? "Ablation");
  const [category, setCategory] = useState<string>(
    options.categories[0] ?? "CLI Option Parsing & Defaults"
  );

  const [isStreaming, setIsStreaming] = useState(false);
  const [logs, setLogs] = useState<FactoryLogEntry[]>([
    {
      stage: "ready",
      level: "INFO",
      timestamp: "20:00:00.000",
        message: "[factory] Live task generation and verification workflow ready.",
    },
  ]);
  const [latestGenerated, setLatestGenerated] = useState<TaskBundle | null>(null);
  const terminalRef = useRef<HTMLDivElement | null>(null);
  const eventSourceRef = useRef<EventSource | null>(null);

  useEffect(() => {
    if (terminalRef.current) {
      terminalRef.current.scrollTop = terminalRef.current.scrollHeight;
    }
  }, [logs]);

  useEffect(() => {
    return () => {
      eventSourceRef.current?.close();
    };
  }, []);

  const handleGenerate = () => {
    if (isStreaming) return;
    eventSourceRef.current?.close();
    setIsStreaming(true);
    setLatestGenerated(null);
    setLogs([
      {
        stage: "connect",
        level: "INFO",
        timestamp: new Date().toISOString().slice(11, 23),
        message: `[factory] Connecting stream for ${repo} (${mode} / ${category})...`,
      },
    ]);

    const params = new URLSearchParams({ repo, mode, category });
    const es = new EventSource(`/api/factory/generate?${params.toString()}`);
    eventSourceRef.current = es;

    es.addEventListener("log", (ev) => {
      const entry = JSON.parse((ev as MessageEvent).data) as FactoryLogEntry;
      setLogs((prev) => [...prev, entry]);
    });

    es.addEventListener("complete", (ev) => {
      const payload = JSON.parse((ev as MessageEvent).data) as {
        task: TaskBundle;
        kpis: OverviewKPIs;
        funnel: FunnelStage[];
      };
      setLogs((prev) => [
        ...prev,
        {
          stage: "done",
          level: "PASS",
          timestamp: new Date().toISOString().slice(11, 23),
          message: `[registry] TaskBundle ${payload.task.id} persisted & indexed for Benchmark Arena.`,
        },
      ]);
      setLatestGenerated(payload.task);
      onTaskGenerated(payload.task, payload.kpis, payload.funnel);
      setIsStreaming(false);
      es.close();
    });

    es.addEventListener("failed", (ev) => {
      const payload = JSON.parse((ev as MessageEvent).data) as { message: string };
      setLogs((prev) => [...prev, {
        stage: "failed",
        level: "ERROR",
        timestamp: new Date().toISOString().slice(11, 23),
        message: `[factory] ${payload.message}`,
      }]);
      setIsStreaming(false);
      es.close();
    });

    es.onerror = () => {
      setLogs((prev) => [
        ...prev,
        {
          stage: "error",
          level: "ERROR",
          timestamp: new Date().toISOString().slice(11, 23),
          message: "[factory] Stream connection interrupted.",
        },
      ]);
      setIsStreaming(false);
      es.close();
    };
  };

  const maxCount = funnel[0]?.count || 1;
  const resolveFunnelColor = (stage: string, fallback: string) => {
    if (stage.includes("Base FAIL")) return "var(--status-amber)";
    if (stage.includes("PASS") || stage.includes("Mutation")) return "var(--status-pass)";
    if (stage.includes("Raw")) return "var(--text-muted)";
    return fallback;
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "20px" }}>
      <div className="obs-page-header">
        <div>
          <h1 className="obs-page-title">Pipeline Control &amp; Generation Funnel</h1>
          <p className="obs-page-subtitle">
            Automated AST synthesis, three-gate Docker verification, and mutation kill auditing.
          </p>
        </div>
      </div>

      {/* Top KPI Strip (4 Cards) */}
      <section aria-label="Pipeline key metrics" className="obs-kpi-grid">
        <article className="obs-kpi-card obs-kpi-emerald">
          <div className="obs-kpi-label">
            <span>Total Verified Tasks</span>
            <span className="obs-kpi-icon-well" aria-hidden="true">
              <ShieldCheck size={15} color="var(--status-pass)" />
            </span>
          </div>
          <div className="obs-kpi-value">
            {kpis.verified_tasks} Verified{" "}
            <span style={{ fontSize: "16px", color: "var(--text-muted)", fontWeight: 500 }}>
              / {kpis.raw_candidates} Raw
            </span>
          </div>
          <div className="obs-kpi-foot" style={{ color: "var(--status-pass)" }}>
            {kpis.verified_tasks ? "Passed all four recorded verification gates" : "No bundles have a complete verification record yet"}
          </div>
        </article>

        <article className="obs-kpi-card obs-kpi-blue">
          <div className="obs-kpi-label">
            <span>Gate Pass Validity Rate</span>
            <span className="obs-kpi-icon-well" aria-hidden="true">
              <Activity size={15} color="var(--accent-primary)" />
            </span>
          </div>
          <div className="obs-kpi-value">{kpis.gate_pass_validity_rate.toFixed(1)}%</div>
          <div className="obs-kpi-foot">
            {kpis.inspectable_bundles} task bundles loaded from the project workspace
          </div>
        </article>

        <article className="obs-kpi-card obs-kpi-cyan">
          <div className="obs-kpi-label">
            <span>Avg Mutation Kill Score</span>
            <span className="obs-kpi-icon-well" aria-hidden="true">
              <Cpu size={15} color="var(--mode-rule-mixer)" />
            </span>
          </div>
          <div className="obs-kpi-value">{kpis.avg_mutation_kill_score.toFixed(1)}%</div>
          <div className="obs-kpi-foot">Based on recorded mutation audits</div>
        </article>

        <article className="obs-kpi-card obs-kpi-purple">
          <div className="obs-kpi-label">
            <span>Repos Supported</span>
            <span className="obs-kpi-icon-well" aria-hidden="true">
              <GitBranch size={15} color="var(--mode-time-machine)" />
            </span>
          </div>
          <div className="obs-kpi-value" style={{ fontSize: "20px", lineHeight: "34px" }}>
            {kpis.repos_supported.join(", ")}
          </div>
          <div className="obs-kpi-foot">Repository presets: Click · Zod</div>
        </article>
      </section>

      {/* Main Two-Column Control Room */}
      <div className="obs-home-grid">
        {/* Live Factory Trigger Panel */}
        <section className="obs-card" aria-labelledby="factory-heading">
          <div className="obs-card-header">
            <h2 id="factory-heading" className="obs-card-title">
              <Terminal size={17} color="var(--accent-primary)" aria-hidden="true" />
              <span>Live Factory Trigger</span>
            </h2>
            <ModeBadge mode={mode} />
          </div>

          <div className="obs-form-grid">
            <div className="obs-field">
              <label htmlFor="factory-repo" className="obs-label">
                Repository
              </label>
              <select
                id="factory-repo"
                className="obs-select"
                value={repo}
                onChange={(e) => setRepo(e.target.value)}
                disabled={isStreaming}
              >
                {options.repos.map((r) => (
                  <option key={r} value={r}>
                    {r}
                  </option>
                ))}
              </select>
            </div>

            <div className="obs-field">
              <label htmlFor="factory-mode" className="obs-label">
                Generation Mode
              </label>
              <select
                id="factory-mode"
                className="obs-select"
                value={mode}
                onChange={(e) => setMode(e.target.value as TaskMode)}
                disabled={isStreaming}
              >
                {options.modes.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </div>

            <div className="obs-field">
              <label htmlFor="factory-category" className="obs-label">
                Behavioral Category
              </label>
              <select
                id="factory-category"
                className="obs-select"
                value={category}
                onChange={(e) => setCategory(e.target.value)}
                disabled={isStreaming}
              >
                {options.categories.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="obs-cta-row">
            <button
              type="button"
              className="obs-cta-btn"
              onClick={handleGenerate}
              disabled={isStreaming}
            >
              <Play size={15} fill="currentColor" aria-hidden="true" />
              <span>{isStreaming ? "Running generation and verification..." : "Generate & Verify New Task"}</span>
            </button>

            {latestGenerated && (
              <button
                type="button"
                className="obs-secondary-btn"
                onClick={() => onInspectTask(latestGenerated.id)}
              >
                <CheckCircle2 size={14} color="var(--status-pass)" aria-hidden="true" />
                <span>Inspect {latestGenerated.id}</span>
                <ArrowRight size={14} aria-hidden="true" />
              </button>
            )}
          </div>

          <div className="obs-terminal">
            <div className="obs-terminal-bar">
              <div style={{ display: "inline-flex", alignItems: "center", gap: "10px" }}>
                <span className="obs-terminal-dots" aria-hidden="true">
                  <span className="obs-terminal-dot" style={{ background: "var(--status-crimson)" }} />
                  <span className="obs-terminal-dot" style={{ background: "var(--status-amber)" }} />
                  <span className="obs-terminal-dot" style={{ background: "var(--status-pass)" }} />
                </span>
                <span>DOCKER VERIFICATION STREAM</span>
              </div>
              <span>{isStreaming ? "● STREAMING" : "IDLE"}</span>
            </div>
            <div
              ref={terminalRef}
              className="obs-terminal-body obs-scroll"
              role="log"
              aria-live="polite"
              aria-label="Live factory verification logs"
              tabIndex={0}
            >
              {logs.map((entry, idx) => (
                <div key={idx} className="obs-log-line">
                  <span className="obs-log-ts">{entry.timestamp}</span>
                  <span className={`obs-log-${entry.level}`}>{entry.message}</span>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* Generation Funnel Chart */}
        <section className="obs-card" aria-labelledby="funnel-heading">
          <div className="obs-card-header">
            <h2 id="funnel-heading" className="obs-card-title">
              <Filter size={17} color="var(--mode-rule-mixer)" aria-hidden="true" />
              <span>Generation &amp; Gate Funnel</span>
            </h2>
            <span
              style={{
                fontFamily: "var(--font-mono)",
                fontSize: "11px",
                color: "var(--text-muted)",
              }}
            >
              {kpis.verified_tasks}/{kpis.raw_candidates} yielded ({kpis.gate_pass_validity_rate}%)
            </span>
          </div>

          <ul className="obs-funnel-list">
            {funnel.map((step, i) => {
              const widthPct = Math.max(8, (step.count / maxCount) * 100);
              const prevCount = i > 0 ? funnel[i - 1].count : step.count;
              const drop = prevCount - step.count;

              return (
                <li key={step.stage} className="obs-funnel-row">
                  <div className="obs-funnel-meta">
                    <span className="obs-funnel-stage">{step.stage}</span>
                    <span className="obs-funnel-nums">
                      {step.count} ({step.rate.toFixed(1)}%)
                      {drop > 0 && (
                        <span style={{ color: "var(--status-crimson)", marginInlineStart: "8px" }}>
                          -{drop}
                        </span>
                      )}
                    </span>
                  </div>
                  <div className="obs-funnel-track" aria-hidden="true">
                    <div
                      className="obs-funnel-fill"
                      style={{
                        width: `${widthPct}%`,
                        backgroundColor: resolveFunnelColor(step.stage, step.color),
                      }}
                    />
                  </div>
                  <p className="obs-funnel-desc">{step.description}</p>
                </li>
              );
            })}
          </ul>
        </section>
      </div>
    </div>
  );
}
