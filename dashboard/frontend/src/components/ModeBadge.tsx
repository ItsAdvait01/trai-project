import { Clock, Layers, Scissors } from "lucide-react";
import type { TaskMode } from "../types";

export function ModeBadge({ mode }: { mode: TaskMode }) {
  if (mode === "Ablation") {
    return (
      <span className="obs-badge obs-badge-ablation">
        <Scissors size={12} aria-hidden="true" />
        <span>Ablation</span>
      </span>
    );
  }
  if (mode === "Time-Machine") {
    return (
      <span className="obs-badge obs-badge-time-machine">
        <Clock size={12} aria-hidden="true" />
        <span>Time-Machine</span>
      </span>
    );
  }
  return (
    <span className="obs-badge obs-badge-rule-mixer">
      <Layers size={12} aria-hidden="true" />
      <span>Rule-Mixer</span>
    </span>
  );
}
