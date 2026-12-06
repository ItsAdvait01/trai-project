import {
  AlertTriangle,
  CheckCircle2,
  Eye,
  EyeOff,
  FileCode2,
  ShieldAlert,
} from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { TaskBundle, TaskMode } from "../types";
import { DiffViewer } from "./DiffViewer";
import { ModeBadge } from "./ModeBadge";

interface InspectorScreenProps {
  tasks: TaskBundle[];
  selectedTaskId: string;
  onSelectTask: (id: string) => void;
}

type DiffTabKey = "base" | "gold" | "test";

const DIFF_TABS: { key: DiffTabKey; label: string; subtitle: string }[] = [
  { key: "base", label: "base.patch", subtitle: "Starting repository mutation / ablation" },
  { key: "gold", label: "gold.patch", subtitle: "Verified reference solution" },
  { key: "test", label: "test.patch", subtitle: "Hidden grading & mutation assertions" },
];

export function InspectorScreen({
  tasks,
  selectedTaskId,
  onSelectTask,
}: InspectorScreenProps) {
  const [query, setQuery] = useState("");
  const [modeFilter, setModeFilter] = useState<"All" | TaskMode>("All");
  const [repoFilter, setRepoFilter] = useState<string>("All");
  const [showScrubbed, setShowScrubbed] = useState(false);
  const [activeTab, setActiveTab] = useState<DiffTabKey>("gold");

  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const searchId = useId();
  const modeSelectId = useId();
  const repoSelectId = useId();

  const filteredTasks = useMemo(() => {
    const q = query.trim().toLowerCase();
    return tasks.filter((t) => {
      if (modeFilter !== "All" && t.mode !== modeFilter) return false;
      if (repoFilter !== "All" && t.repo !== repoFilter) return false;
      if (!q) return true;
      return (
        t.id.toLowerCase().includes(q) ||
        t.title.toLowerCase().includes(q) ||
        t.category.toLowerCase().includes(q)
      );
    });
  }, [tasks, query, modeFilter, repoFilter]);

  const currentTask = useMemo(() => {
    return (
      tasks.find((t) => t.id === selectedTaskId) ??
      filteredTasks[0] ??
      tasks[0]
    );
  }, [tasks, filteredTasks, selectedTaskId]);

  useEffect(() => {
    setShowScrubbed(false);
  }, [currentTask?.id]);

  const handleTabKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>, idx: number) => {
    let nextIdx: number | null = null;
    if (e.key === "ArrowRight") nextIdx = (idx + 1) % DIFF_TABS.length;
    else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + DIFF_TABS.length) % DIFF_TABS.length;
    else if (e.key === "Home") nextIdx = 0;
    else if (e.key === "End") nextIdx = DIFF_TABS.length - 1;

    if (nextIdx !== null) {
      e.preventDefault();
      const target = DIFF_TABS[nextIdx];
      setActiveTab(target.key);
      tabRefs.current[nextIdx]?.focus();
    }
  };

  if (!currentTask) {
    return (
      <div className="obs-card">
        <h1 className="obs-page-title">Task Inspector &amp; Verification Proof</h1>
        <p className="obs-page-subtitle">No TaskBundles found in the configured project tasks directory.</p>
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "20px" }}>
      <div className="obs-page-header">
        <div>
          <h1 className="obs-page-title">Task Inspector &amp; Verification Proof</h1>
          <p className="obs-page-subtitle">
            Inspect Docker gate evidence, AST scrubbed symbols, and unified base/gold/test diffs.
          </p>
        </div>
      </div>

      <div className="obs-inspector-layout">
        {/* Left Sidebar: Filterable TaskBundle List */}
        <aside className="obs-sidebar" aria-label="Verified TaskBundles">
          <search>
            <div className="obs-field">
              <label htmlFor={searchId} className="obs-label">
                Filter TaskBundles ({filteredTasks.length}/{tasks.length})
              </label>
              <input
                id={searchId}
                type="search"
                className="obs-input"
                placeholder="Search ID, category, title..."
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
          </search>

          <div className="obs-sidebar-filters">
            <div className="obs-field">
              <label htmlFor={modeSelectId} className="obs-label">
                Mode
              </label>
              <select
                id={modeSelectId}
                className="obs-select"
                value={modeFilter}
                onChange={(e) => setModeFilter(e.target.value as "All" | TaskMode)}
              >
                <option value="All">All Modes</option>
                <option value="Ablation">Ablation</option>
                <option value="Time-Machine">Time-Machine</option>
                <option value="Rule-Mixer">Rule-Mixer</option>
              </select>
            </div>

            <div className="obs-field">
              <label htmlFor={repoSelectId} className="obs-label">
                Repo
              </label>
              <select
                id={repoSelectId}
                className="obs-select"
                value={repoFilter}
                onChange={(e) => setRepoFilter(e.target.value)}
              >
                <option value="All">All Repos</option>
                <option value="pallets/click">pallets/click</option>
                <option value="colinhacks/zod">colinhacks/zod</option>
              </select>
            </div>
          </div>

          <ul className="obs-task-list obs-scroll">
            {filteredTasks.map((task) => {
              const selected = task.id === currentTask.id;
              return (
                <li key={task.id}>
                  <button
                    type="button"
                    className="obs-task-item"
                    aria-current={selected ? "true" : undefined}
                    onClick={() => onSelectTask(task.id)}
                  >
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: "6px",
                      }}
                    >
                      <span className="obs-task-id">{task.id}</span>
                      <span className="obs-badge obs-badge-neutral">{task.difficulty}</span>
                    </div>
                    <span className="obs-task-title">{task.title}</span>
                    <div className="obs-task-badges">
                      <ModeBadge mode={task.mode} />
                      <span
                        className="obs-badge obs-badge-neutral"
                        style={{ fontFamily: "var(--font-mono)" }}
                      >
                        {task.repo}
                      </span>
                    </div>
                  </button>
                </li>
              );
            })}
            {filteredTasks.length === 0 && (
              <li style={{ padding: "16px", textAlign: "center", color: "var(--text-muted)" }}>
                No TaskBundles match the active filters.
              </li>
            )}
          </ul>
        </aside>

        {/* Main Workspace */}
        <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
          {/* Header Card */}
          <section className="obs-card" aria-labelledby="inspector-task-id">
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "flex-start",
                justifyContent: "space-between",
                gap: "12px",
              }}
            >
              <div>
                <div
                  style={{
                    display: "flex",
                    flexWrap: "wrap",
                    alignItems: "center",
                    gap: "8px",
                    marginBlockEnd: "6px",
                  }}
                >
                  <h2
                    id="inspector-task-id"
                    style={{
                      fontFamily: "var(--font-mono)",
                      fontSize: "17px",
                      fontWeight: 700,
                      color: "var(--text-primary)",
                    }}
                  >
                    {currentTask.id}
                  </h2>
                  <ModeBadge mode={currentTask.mode} />
                  <span className="obs-badge obs-badge-neutral">{currentTask.category}</span>
                  <span
                    className="obs-badge obs-badge-neutral"
                    style={{ fontFamily: "var(--font-mono)" }}
                  >
                    {currentTask.repo}
                  </span>
                </div>
                <p style={{ fontSize: "15px", fontWeight: 600, color: "var(--text-primary)" }}>
                  {currentTask.title}
                </p>
              </div>
              <span
                style={{
                  fontFamily: "var(--font-mono)",
                  fontSize: "11px",
                  color: "var(--text-muted)",
                }}
              >
                Difficulty: {currentTask.difficulty}
              </span>
            </div>

            {/* 4 Green/Amber Verification Pills */}
            <div className="obs-gate-strip" aria-label="Verification gate proofs">
              <span
                className={`obs-badge ${currentTask.gates.gate1_base_fail.status === "pending" ? "obs-badge-neutral" : currentTask.gates.gate1_base_fail.status === "pass" ? "obs-pill-amber" : "obs-pill-crimson"}`}
                title={currentTask.gates.gate1_base_fail.detail}
              >
                <AlertTriangle size={12} aria-hidden="true" />
                <span>{currentTask.gates.gate1_base_fail.label}</span>
              </span>

              <span
                className={`obs-badge ${currentTask.gates.gate2_gold_pass.status === "pending" ? "obs-badge-neutral" : currentTask.gates.gate2_gold_pass.status === "pass" ? "obs-pill-pass" : "obs-pill-crimson"}`}
                title={currentTask.gates.gate2_gold_pass.detail}
              >
                <CheckCircle2 size={12} aria-hidden="true" />
                <span>{currentTask.gates.gate2_gold_pass.label}</span>
              </span>

              <span
                className={`obs-badge ${currentTask.gates.gate3_regression_pass.status === "pending" ? "obs-badge-neutral" : currentTask.gates.gate3_regression_pass.status === "pass" ? "obs-pill-pass" : "obs-pill-crimson"}`}
                title={currentTask.gates.gate3_regression_pass.detail}
              >
                <CheckCircle2 size={12} aria-hidden="true" />
                <span>{currentTask.gates.gate3_regression_pass.label}</span>
              </span>

              <span
                className={`obs-badge ${currentTask.gates.mutation.status === "pending" ? "obs-badge-neutral" : currentTask.gates.mutation.status === "pass" ? "obs-pill-pass" : "obs-pill-crimson"}`}
                title={currentTask.gates.mutation.detail}
              >
                <CheckCircle2 size={12} aria-hidden="true" />
                <span>{currentTask.gates.mutation.label}</span>
              </span>
            </div>

            <div
              style={{
                marginBlockStart: "10px",
                display: "flex",
                flexWrap: "wrap",
                gap: "16px",
                fontFamily: "var(--font-mono)",
                fontSize: "11px",
                color: "var(--text-muted)",
              }}
            >
              <span>G1: {currentTask.gates.gate1_base_fail.detail}</span>
              <span>G2: {currentTask.gates.gate2_gold_pass.detail}</span>
              <span>G3: {currentTask.gates.gate3_regression_pass.detail}</span>
              <span>
                Mutmut: {currentTask.gates.mutation.killed}/{currentTask.gates.mutation.total} killed
              </span>
            </div>
          </section>

          {/* Problem Statement Box + Scrubbed Symbols Toggle */}
          <section className="obs-card" aria-labelledby="problem-heading">
            <div className="obs-card-header">
              <h2 id="problem-heading" className="obs-card-title">
                <ShieldAlert size={16} color="var(--mode-ablation)" aria-hidden="true" />
                <span>Problem Statement (AI-Visible Prompt)</span>
              </h2>
              <button
                type="button"
                className="obs-secondary-btn"
                aria-expanded={showScrubbed}
                onClick={() => setShowScrubbed((s) => !s)}
              >
                {showScrubbed ? (
                  <EyeOff size={14} aria-hidden="true" />
                ) : (
                  <Eye size={14} aria-hidden="true" />
                )}
                <span>
                  {showScrubbed ? "Hide" : "Inspect"} Scrubbed Symbols (
                  {currentTask.scrubbed_symbols.length})
                </span>
              </button>
            </div>

            <div className="obs-problem-body">{currentTask.problem_statement}</div>

            {showScrubbed && (
              <div className="obs-scrubbed-drawer" aria-label="Scrubbed AST symbols hidden from AI">
                <div
                  style={{
                    fontSize: "12px",
                    fontWeight: 600,
                    color: "#ecc483",
                    display: "flex",
                    alignItems: "center",
                    gap: "6px",
                  }}
                >
                  <AlertTriangle size={14} aria-hidden="true" />
                  <span>Scrubbed Symbols (Withheld from Model Context)</span>
                </div>
                {currentTask.scrubbed_symbols.map((sym, idx) => (
                  <div key={idx} className="obs-scrubbed-item">
                    <div
                      style={{
                        display: "flex",
                        flexWrap: "wrap",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: "8px",
                      }}
                    >
                      <code
                        style={{
                          fontFamily: "var(--font-mono)",
                          fontSize: "12px",
                          color: "var(--text-primary)",
                          fontWeight: 600,
                        }}
                      >
                        {sym.symbol}
                      </code>
                      <span
                        style={{
                          fontFamily: "var(--font-mono)",
                          fontSize: "11px",
                          color: "var(--text-muted)",
                        }}
                      >
                        {sym.file} · {sym.kind}
                      </span>
                    </div>
                    <p style={{ fontSize: "12px", color: "var(--text-muted)" }}>{sym.reason}</p>
                    <pre
                      style={{
                        fontFamily: "var(--font-mono)",
                        fontSize: "11px",
                        color: "#ecc483",
                        overflowX: "auto",
                      }}
                    >
                      <code>{sym.snippet}</code>
                    </pre>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* Tabbed Diff Viewer */}
          <section className="obs-card" aria-labelledby="diff-heading">
            <div className="obs-card-header" style={{ marginBlockEnd: "8px" }}>
              <h2 id="diff-heading" className="obs-card-title">
                <FileCode2 size={16} color="var(--mode-rule-mixer)" aria-hidden="true" />
                <span>Unified Patch Artifacts</span>
              </h2>
              <span style={{ fontSize: "12px", color: "var(--text-muted)" }}>
                {DIFF_TABS.find((t) => t.key === activeTab)?.subtitle}
              </span>
            </div>

            <div className="obs-tablist" role="tablist" aria-label="TaskBundle patch files">
              {DIFF_TABS.map((tab, idx) => {
                const selected = activeTab === tab.key;
                return (
                  <button
                    key={tab.key}
                    ref={(el) => {
                      tabRefs.current[idx] = el;
                    }}
                    type="button"
                    role="tab"
                    id={`diff-tab-${tab.key}`}
                    className="obs-tab"
                    aria-selected={selected}
                    tabIndex={selected ? 0 : -1}
                    onClick={() => setActiveTab(tab.key)}
                    onKeyDown={(e) => handleTabKeyDown(e, idx)}
                  >
                    {tab.label}
                  </button>
                );
              })}
            </div>

            <div
              role="tabpanel"
              aria-labelledby="diff-tab-base"
              hidden={activeTab !== "base"}
            >
              <DiffViewer patch={currentTask.patches.base_patch} label="base.patch" />
            </div>
            <div
              role="tabpanel"
              aria-labelledby="diff-tab-gold"
              hidden={activeTab !== "gold"}
            >
              <DiffViewer patch={currentTask.patches.gold_patch} label="gold.patch" />
            </div>
            <div
              role="tabpanel"
              aria-labelledby="diff-tab-test"
              hidden={activeTab !== "test"}
            >
              <DiffViewer patch={currentTask.patches.test_patch} label="test.patch" />
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
