import { Component, ErrorInfo, ReactNode } from "react";

interface ErrorBoundaryProps {
  children: ReactNode;
  scope?: string;
}

interface ErrorBoundaryState {
  hasError: boolean;
  refId: string;
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = {
    hasError: false,
    refId: "",
  };

  static getDerivedStateFromError(): ErrorBoundaryState {
    const refId = `err-${Date.now().toString(36)}`;
    return { hasError: true, refId };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    if (import.meta.env.DEV) {
      console.error(`[ErrorBoundary:${this.props.scope ?? "app"}]`, error, info);
    }
  }

  private handleCopy = () => {
    const details = JSON.stringify(
      {
        reference_id: this.state.refId,
        scope: this.props.scope ?? "app",
        route: typeof window !== "undefined" ? window.location.pathname : "/",
        timestamp_utc: new Date().toISOString(),
      },
      null,
      2,
    );
    void navigator.clipboard?.writeText(details).catch(() => undefined);
  };

  render() {
    if (!this.state.hasError) {
      return this.props.children;
    }

    return (
      <main className="px-6 py-16 mx-auto w-full max-w-[600px]" role="alert">
        <div
          className="ui-card p-8 space-y-4"
          style={{ borderColor: "color-mix(in srgb, var(--error) 45%, var(--hairline))" }}
        >
          <span
            className="inline-block px-3 py-1 text-xs font-medium rounded-full"
            style={{ backgroundColor: "var(--error-bg)", color: "var(--error)" }}
          >
            Something went wrong
          </span>
          <h1 className="font-display text-3xl m-0" style={{ color: "var(--ink)" }}>
            We hit an unexpected display issue
          </h1>
          <p className="m-0 text-sm" style={{ color: "var(--muted)" }}>
            Your active investigations continue running safely in the background. You can retry rendering this view or return home.
          </p>
          <div className="text-xs font-citation" style={{ color: "var(--muted)" }}>
            Reference ID: {this.state.refId}
          </div>
          <div className="flex flex-wrap items-center gap-2 pt-2">
            <button
              type="button"
              onClick={() => this.setState({ hasError: false, refId: "" })}
              className="btn-primary-pill"
            >
              Try again
            </button>
            <a href="/" className="btn-tertiary-pill no-underline">
              Go home
            </a>
            <button type="button" onClick={this.handleCopy} className="btn-tertiary-pill">
              Copy details
            </button>
          </div>
        </div>
      </main>
    );
  }
}
