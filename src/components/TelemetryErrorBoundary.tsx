import { Component, ErrorInfo, ReactNode } from "react";
import i18n from "../i18n";
import { emitLog } from "../lib/telemetry";
import { noteLiveWireError } from "../lib/livewire/tracker";

import { windowAction } from "../api";

interface Props {
  children: ReactNode;
  fallback?: ReactNode;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

export class TelemetryErrorBoundary extends Component<Props, State> {
  public state: State = {
    hasError: false,
    error: null,
  };

  public static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  public componentDidCatch(error: Error, errorInfo: ErrorInfo): void {
    console.error("TelemetryErrorBoundary caught error:", error, errorInfo);
    emitLog(
      "ERROR",
      "ui:render_crash",
      error.message || "React Component Render Crash",
      {
        componentStack: errorInfo.componentStack,
      },
      error
    );
    if (import.meta.env.DEV) {
      noteLiveWireError(`React render crash: ${error.message || error.name}`);
    }
  }

  private handleReset = () => {
    this.setState({ hasError: false, error: null });
    window.location.reload();
  };

  public render(): ReactNode {
    if (this.state.hasError) {
      if (this.props.fallback) {
        return this.props.fallback;
      }
      return (
        <div style={{
          display: "flex",
          flexDirection: "column",
          height: "100vh",
          width: "100vw",
          backgroundColor: "#0f172a",
          color: "#f8fafc",
          fontFamily: "system-ui, -apple-system, sans-serif",
          boxSizing: "border-box",
        }}>
          <div
            onMouseDown={(e) => {
              if (e.button === 0 && !(e.target as HTMLElement).closest("button")) {
                void windowAction("start_dragging").catch((err) => console.warn("[ErrorBoundary] drag failed", err));
              }
            }}
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              height: "36px",
              padding: "0 8px 0 14px",
              borderBottom: "1px solid rgba(255,255,255,0.08)",
              userSelect: "none",
              flexShrink: 0,
            }}
          >
            <span style={{ fontSize: "12px", fontWeight: 600, color: "#94a3b8" }}>MossDL</span>
            <div style={{ display: "flex", gap: "4px" }}>
              <button
                type="button"
                aria-label="Minimize"
                onClick={() => void windowAction("minimize").catch((err) => console.warn("[ErrorBoundary] minimize failed", err))}
                style={{ background: "transparent", color: "#cbd5e1", border: "none", padding: "4px 10px", cursor: "pointer" }}
              >
                —
              </button>
              <button
                type="button"
                aria-label="Close"
                onClick={() => void windowAction("destroy").catch((err) => console.warn("[ErrorBoundary] destroy failed", err))}
                style={{ background: "transparent", color: "#fca5a5", border: "none", padding: "4px 10px", cursor: "pointer" }}
              >
                ✕
              </button>
            </div>
          </div>
          <div style={{
            flex: 1,
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            padding: "24px",
            textAlign: "center",
          }}>
          <div style={{
            fontSize: "48px",
            marginBottom: "16px",
          }}>⚠️</div>
          <h1 style={{
            fontSize: "20px",
            fontWeight: 600,
            marginBottom: "8px",
            color: "#ef4444",
          }}>
            {i18n.t("exploreExt.errorBoundaryTitle")}
          </h1>
          <p style={{
            fontSize: "14px",
            color: "#94a3b8",
            maxWidth: "480px",
            marginBottom: "20px",
            lineHeight: 1.5,
          }}>
            {i18n.t("exploreExt.errorBoundaryMessage")}
          </p>
          {this.state.error && (
            <pre style={{
              backgroundColor: "#1e293b",
              color: "#fca5a5",
              padding: "12px 16px",
              borderRadius: "6px",
              fontSize: "12px",
              maxWidth: "600px",
              maxHeight: "180px",
              overflowX: "auto",
              marginBottom: "24px",
              textAlign: "left",
            }}>
              {this.state.error.message}
            </pre>
          )}
          <button
            onClick={this.handleReset}
            style={{
              backgroundColor: "#3b82f6",
              color: "#ffffff",
              border: "none",
              borderRadius: "6px",
              padding: "10px 20px",
              fontSize: "14px",
              fontWeight: 500,
              cursor: "pointer",
              boxShadow: "0 2px 4px rgba(0,0,0,0.2)",
            }}
          >
            {i18n.t("exploreExt.errorBoundaryReload")}
          </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
