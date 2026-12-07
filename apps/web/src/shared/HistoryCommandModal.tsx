import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router";
import { deleteRunApi, isMockMode } from "./api";
import { useNotificationsStore } from "./notificationsStore";
import { withViewTransition } from "./theme";

interface HistoryCommandModalProps {
  open: boolean;
  onClose: () => void;
}

export function HistoryCommandModal({ open, onClose }: HistoryCommandModalProps) {
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const { runs, runOrder, removeRun, renameRun, markRunRead } = useNotificationsStore();

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, open]);

  const filteredRuns = useMemo(() => {
    const q = query.trim().toLowerCase();
    return runOrder
      .map((id) => runs[id])
      .filter((r): r is NonNullable<typeof r> => Boolean(r))
      .filter((r) => !q || r.title.toLowerCase().includes(q) || r.question.toLowerCase().includes(q));
  }, [query, runOrder, runs]);

  if (!open) return null;

  const go = (path: string) => {
    onClose();
    withViewTransition(() => navigate(path));
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Run history and quick commands"
      className="fixed inset-0 z-50 flex items-start justify-center pt-16 px-4"
      style={{ backgroundColor: "rgba(10, 14, 10, 0.55)" }}
      onClick={onClose}
    >
      <div
        className="w-full max-w-[560px] overflow-hidden"
        style={{
          backgroundColor: "var(--surface)",
          border: "1px solid var(--hairline-strong)",
          borderRadius: "var(--radius-card)",
          boxShadow: "var(--shadow-overlay)",
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="p-3" style={{ borderBottom: "1px solid var(--hairline)" }}>
          <input
            type="search"
            autoFocus
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search run history or jump to a page..."
            aria-label="Search run history"
            className="w-full px-3 py-2 text-sm bg-transparent border-0 outline-none"
            style={{ color: "var(--ink)" }}
          />
        </div>

        <div className="px-3 py-2 flex flex-wrap gap-2" style={{ borderBottom: "1px solid var(--hairline)" }}>
          <button type="button" onClick={() => go("/")} className="btn-tertiary-pill !py-1 !px-3 !text-xs">
            New question
          </button>
          <button type="button" onClick={() => go("/sources")} className="btn-tertiary-pill !py-1 !px-3 !text-xs">
            Sources
          </button>
          <button type="button" onClick={() => go("/report")} className="btn-tertiary-pill !py-1 !px-3 !text-xs">
            Latest report
          </button>
        </div>

        <div className="max-h-[55vh] overflow-y-auto p-3 space-y-2">
          {filteredRuns.length === 0 ? (
            <p className="m-0 py-8 text-center text-xs" style={{ color: "var(--muted)" }}>
              No matching runs in history yet.
            </p>
          ) : (
            filteredRuns.map((run) => (
              <div
                key={run.id}
                className="p-3 rounded-xl flex items-center justify-between gap-3"
                style={{
                  backgroundColor: "var(--surface-raised)",
                  border: "1px solid var(--hairline)",
                }}
              >
                <div className="min-w-0 flex-1">
                  {editingId === run.id ? (
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        renameRun(run.id, draftTitle);
                        setEditingId(null);
                      }}
                    >
                      <input
                        value={draftTitle}
                        onChange={(e) => setDraftTitle(e.target.value)}
                        onBlur={() => setEditingId(null)}
                        autoFocus
                        className="w-full px-2 py-1 text-xs rounded"
                        style={{
                          backgroundColor: "var(--surface)",
                          color: "var(--ink)",
                          border: "1px solid var(--sage-mint)",
                        }}
                      />
                    </form>
                  ) : (
                    <button
                      type="button"
                      onClick={() => {
                        markRunRead(run.id);
                        const target =
                          run.status === "ready" && run.mode === "investigate"
                            ? `/report?run=${encodeURIComponent(run.id)}`
                            : `/investigate?q=${encodeURIComponent(run.question)}&mode=${run.mode}&depth=${run.depth}&run=${encodeURIComponent(run.id)}`;
                        go(target);
                      }}
                      className="text-left bg-transparent border-0 p-0 cursor-pointer w-full"
                    >
                      <div className="text-sm font-medium truncate" style={{ color: "var(--ink)" }}>
                        {run.title}
                      </div>
                      <div className="text-[11px] mt-0.5 flex items-center gap-2" style={{ color: "var(--muted)" }}>
                        <span>{run.mode === "investigate" ? "Investigate" : "Ask"}</span>
                        <span>•</span>
                        <span>{run.status}</span>
                        <span>•</span>
                        <span>{new Date(run.startedAt).toLocaleString()}</span>
                      </div>
                    </button>
                  )}
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <button
                    type="button"
                    aria-label="Rename run"
                    onClick={() => {
                      setEditingId(run.id);
                      setDraftTitle(run.title);
                    }}
                    className="px-2 py-1 text-xs bg-transparent border-0 cursor-pointer"
                    style={{ color: "var(--muted)" }}
                  >
                    Rename
                  </button>
                  <button
                    type="button"
                    aria-label="Delete run"
                    onClick={() => {
                      removeRun(run.id);
                      void deleteRunApi(run.id, isMockMode()).catch(() => undefined);
                    }}
                    className="px-2 py-1 text-xs bg-transparent border-0 cursor-pointer"
                    style={{ color: "var(--error)" }}
                  >
                    Delete
                  </button>
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
