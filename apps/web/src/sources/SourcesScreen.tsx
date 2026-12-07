import { DragEvent, useEffect, useRef, useState } from "react";
import { IconCloudAlert, IconSync } from "../shared/Icons";
import { useInvestigatorStore } from "../shared/store";
import { SOURCE_COLOR_VAR } from "../shared/types";

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function SourcesScreen() {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const { sources, loadSources, addFiles } = useInvestigatorStore();

  useEffect(() => {
    void loadSources(true);
    const timer = window.setInterval(() => {
      void loadSources(true);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [loadSources]);

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(false);
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      void addFiles(e.dataTransfer.files);
    }
  };

  return (
    <main className="px-6 md:px-14 py-12 pb-32 max-w-[820px]">
      <div className="flex items-end justify-between gap-4 mb-8">
        <h1
          className="font-display m-0"
          style={{
            fontSize: "clamp(2.25rem, 5vw, 3.75rem)",
            color: "var(--ink)",
          }}
        >
          Sources
        </h1>
        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          className="btn-tertiary-pill"
        >
          Add files
        </button>
      </div>

      <div
        role="button"
        tabIndex={0}
        aria-label="Drop files here or press Enter to choose files"
        onClick={() => inputRef.current?.click()}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            inputRef.current?.click();
          }
        }}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={handleDrop}
        className="ui-card orbit-border spring-interactive p-8 md:p-12 cursor-pointer"
        style={{
          borderStyle: "dashed",
          borderColor: dragging ? "var(--sage-mint)" : "var(--hairline-strong)",
        }}
      >
        <input
          ref={inputRef}
          type="file"
          multiple
          className="hidden"
          onChange={(e) => {
            if (e.target.files && e.target.files.length > 0) {
              void addFiles(e.target.files);
              e.target.value = "";
            }
          }}
        />

        <div className="flex items-center gap-4">
          <span
            className="w-12 h-12 rounded-full flex items-center justify-center shrink-0"
            style={{ backgroundColor: "var(--surface-badge)", color: "var(--sage-mint)" }}
          >
            <IconSync width={20} height={20} />
          </span>
          <div>
            <p className="m-0 text-base font-medium" style={{ color: "var(--ink)" }}>
              Drop files here to ingest into the investigation workspace, or click to browse.
            </p>
            <p className="m-0 mt-1 text-sm" style={{ color: "var(--muted)" }}>
              Supports documents (PDF, DOCX, MD, TXT), structured data (CSV, DuckDB, SQLite), logs (JSON, LOG), and communications (EML, Slack exports).
            </p>
          </div>
        </div>
      </div>

      <section aria-labelledby="source-list-heading" className="mt-8 ui-card p-6 kinetic-reveal">
        <div className="flex items-center justify-between gap-3 mb-3">
          <h2
            id="source-list-heading"
            className="text-base font-medium m-0"
            style={{ color: "var(--ink)" }}
          >
            Indexed sources
          </h2>
          <span className="inline-flex items-center gap-1.5 text-xs" style={{ color: "var(--muted)" }}>
            <span className="w-1.5 h-1.5 rounded-full idle-node-dot" style={{ backgroundColor: "var(--sage-mint)" }} aria-hidden="true" />
            Auto-syncing
          </span>
        </div>

        {sources.length === 0 ? (
          <p className="m-0" style={{ color: "var(--muted)" }}>
            No files uploaded yet. Drop files above to start.
          </p>
        ) : (
          <ul className="list-none p-0 m-0">
            {sources.map((src) => {
              const hue = SOURCE_COLOR_VAR[src.detectedType];
              return (
                <li
                  key={src.id}
                  className="py-4"
                  style={{ borderTop: "1px solid var(--hairline)" }}
                >
                  <div className="flex items-center justify-between gap-4">
                    <div className="flex items-center gap-3 min-w-0">
                      <span
                        className="font-citation px-2.5 py-0.5"
                        style={{
                          color: hue,
                          border: `1px solid color-mix(in srgb, ${hue} 35%, transparent)`,
                          borderRadius: "var(--radius-pill)",
                        }}
                      >
                        {src.detectedType}
                      </span>
                      <span className="truncate" style={{ color: "var(--ink)" }}>
                        {src.name}
                      </span>
                    </div>

                    <div className="flex items-center gap-3 shrink-0 text-xs">
                      <span style={{ color: "var(--muted)" }}>{formatBytes(src.sizeBytes)}</span>
                      {src.status === "ready" ? (
                        <span
                          className="px-2.5 py-1 font-medium"
                          style={{
                            backgroundColor: "var(--sage-mint)",
                            color: "var(--sage-mint-ink)",
                            borderRadius: "var(--radius-pill)",
                          }}
                        >
                          Indexed
                        </span>
                      ) : src.status === "error" ? (
                        <span
                          className="inline-flex items-center gap-1 px-2.5 py-1"
                          style={{
                            color: "var(--amber-outline)",
                            border: "1px solid var(--amber-outline)",
                            borderRadius: "var(--radius-pill)",
                          }}
                        >
                          <IconCloudAlert width={13} height={13} />
                          Failed
                        </span>
                      ) : (
                        <span style={{ color: "var(--muted)" }}>Ingesting</span>
                      )}
                    </div>
                  </div>

                  {src.status !== "ready" && (
                    <div
                      className="mt-3 w-full h-[2px] rounded-full overflow-hidden"
                      style={{ backgroundColor: "var(--surface-badge)" }}
                      aria-label={`Ingestion progress ${src.progress}%`}
                    >
                      <div
                        className="h-full transition-all duration-200"
                        style={{
                          width: `${src.progress}%`,
                          backgroundColor: src.status === "error" ? "var(--log)" : hue,
                        }}
                      />
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </main>
  );
}
