import { Activity, Code2, FlaskConical, RotateCcw, Trophy } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { ArenaScreen } from "./components/ArenaScreen";
import { HomeScreen } from "./components/HomeScreen";
import { InspectorScreen } from "./components/InspectorScreen";
import type {
  BenchmarkResponse,
  FunnelStage,
  OverviewKPIs,
  OverviewResponse,
  ScreenId,
  TaskBundle,
} from "./types";

export function App() {
  const [screen, setScreen] = useState<ScreenId>("home");
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [tasks, setTasks] = useState<TaskBundle[]>([]);
  const [selectedTaskId, setSelectedTaskId] = useState<string>("");
  const [benchmark, setBenchmark] = useState<BenchmarkResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    try {
      setError(null);
      const [ovRes, tRes, bRes] = await Promise.all([
        fetch("/api/overview"),
        fetch("/api/tasks"),
        fetch("/api/benchmark"),
      ]);
      if (!ovRes.ok || !tRes.ok || !bRes.ok) {
        throw new Error("Failed to fetch Observatory API telemetry.");
      }
      const [ovJson, tJson, bJson] = (await Promise.all([
        ovRes.json(),
        tRes.json(),
        bRes.json(),
      ])) as [OverviewResponse, { tasks: TaskBundle[] }, BenchmarkResponse];

      setOverview(ovJson);
      setTasks(tJson.tasks);
      setSelectedTaskId((prev) => prev || tJson.tasks[0]?.id || "");
      setBenchmark(bJson);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unexpected dashboard load error.");
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    const titles: Record<ScreenId, string> = {
      home: "Pipeline Control | Observatory Dashboard",
      inspector: "Task Inspector | Observatory Dashboard",
      arena: "Model Arena | Observatory Dashboard",
    };
    document.title = titles[screen];
  }, [screen]);

  const handleTaskGenerated = (
    task: TaskBundle,
    kpis: OverviewKPIs,
    funnel: FunnelStage[]
  ) => {
    setTasks((prev) => [task, ...prev]);
    setSelectedTaskId(task.id);
    setOverview((prev) => (prev ? { ...prev, kpis, funnel } : prev));
  };

  const handleInspectTask = (taskId: string) => {
    setSelectedTaskId(taskId);
    setScreen("inspector");
  };

  const handleRefreshData = async () => {
    setSelectedTaskId("");
    await loadAll();
  };

  return (
    <div className="obs-shell">
      <a href="#main-content" className="skip-link">
        Skip to main content
      </a>

      <header className="obs-header">
        <div className="obs-header-inner">
          <div className="obs-brand">
            <div className="obs-brand-mark" aria-hidden="true">
              <FlaskConical size={18} />
            </div>
            <div>
              <div className="obs-brand-title">
                <span>OBSERVATORY</span>
                <span className="obs-brand-tag">DEMO DAY</span>
              </div>
              <div className="obs-brand-sub">VERIFIED BENCHMARK CONTROL ROOM</div>
            </div>
          </div>

          <nav className="obs-nav" aria-label="Primary screens">
            <button
              type="button"
              className="obs-nav-btn"
              aria-current={screen === "home" ? "page" : undefined}
              onClick={() => setScreen("home")}
            >
              <Activity size={15} aria-hidden="true" />
              <span>Pipeline &amp; Funnel</span>
            </button>

            <button
              type="button"
              className="obs-nav-btn"
              aria-current={screen === "inspector" ? "page" : undefined}
              onClick={() => setScreen("inspector")}
            >
              <Code2 size={15} aria-hidden="true" />
              <span>Task Inspector</span>
            </button>

            <button
              type="button"
              className="obs-nav-btn"
              aria-current={screen === "arena" ? "page" : undefined}
              onClick={() => setScreen("arena")}
            >
              <Trophy size={15} aria-hidden="true" />
              <span>Model Arena</span>
            </button>
          </nav>

          <div className="obs-header-meta">
            <span className="obs-live-pill">
              <span className="obs-pulse-dot" aria-hidden="true" />
              <span>LIVE WORKFLOW DATA</span>
            </span>
            <button
              type="button"
              className="obs-reset-btn"
              onClick={handleRefreshData}
              title="Reload task bundles and evaluation records"
            >
              <RotateCcw size={13} aria-hidden="true" />
              <span>Refresh Data</span>
            </button>
          </div>
        </div>
      </header>

      <main id="main-content" className="obs-main" tabIndex={-1}>
        {error && (
          <div
            role="alert"
            className="obs-card"
            style={{ borderColor: "var(--status-crimson-border)", color: "#fca5a5" }}
          >
            {error}
          </div>
        )}

        {!error && (!overview || !benchmark) && (
          <div className="obs-card" style={{ color: "var(--text-muted)" }}>
            Loading Observatory control room telemetry...
          </div>
        )}

        {overview && benchmark && screen === "home" && (
          <HomeScreen
            overview={overview}
            onTaskGenerated={handleTaskGenerated}
            onInspectTask={handleInspectTask}
          />
        )}

        {overview && benchmark && screen === "inspector" && (
          <InspectorScreen
            tasks={tasks}
            selectedTaskId={selectedTaskId}
            onSelectTask={setSelectedTaskId}
          />
        )}

        {overview && benchmark && screen === "arena" && (
          <ArenaScreen benchmark={benchmark} />
        )}
      </main>
    </div>
  );
}

export default App;
