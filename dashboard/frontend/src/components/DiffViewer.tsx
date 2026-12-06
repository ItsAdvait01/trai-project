import { Check, Copy } from "lucide-react";
import { useId, useState } from "react";

interface DiffViewerProps {
  patch: string;
  label: string;
}

export function DiffViewer({ patch, label }: DiffViewerProps) {
  const [copied, setCopied] = useState(false);
  const captionId = useId();
  const lines = patch.split("\n");

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(patch);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          marginBlockEnd: "8px",
          gap: "8px",
        }}
      >
        <span
          id={captionId}
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: "12px",
            color: "var(--text-muted)",
          }}
        >
          {label} ({lines.length} lines)
        </span>
        <button
          type="button"
          className="obs-secondary-btn"
          onClick={handleCopy}
          aria-label={`Copy ${label}`}
        >
          {copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
          <span>{copied ? "Copied" : "Copy diff"}</span>
        </button>
      </div>

      <pre
        className="obs-diff-pre obs-scroll"
        role="region"
        aria-labelledby={captionId}
        tabIndex={0}
      >
        <code>
          {lines.map((line, index) => {
            let lineClass = "";
            if (line.startsWith("+") && !line.startsWith("+++")) {
              lineClass = "obs-diff-add";
            } else if (line.startsWith("-") && !line.startsWith("---")) {
              lineClass = "obs-diff-del";
            } else if (line.startsWith("@@")) {
              lineClass = "obs-diff-hunk";
            } else if (
              line.startsWith("diff --git") ||
              line.startsWith("index ") ||
              line.startsWith("---") ||
              line.startsWith("+++")
            ) {
              lineClass = "obs-diff-meta";
            }

            return (
              <span key={index} className={`obs-diff-line ${lineClass}`}>
                <span className="obs-diff-ln" aria-hidden="true">
                  {index + 1}
                </span>
                <span>{line || " "}</span>
              </span>
            );
          })}
        </code>
      </pre>
    </div>
  );
}
