import { Component } from "react";
import type { ErrorInfo, ReactNode } from "react";

interface Props {
  children: ReactNode;
  title?: string;
  /** When this value changes, a failed boundary retries instead of staying failed. */
  resetKey?: unknown;
}

interface State {
  error: Error | null;
}

/**
 * Keeps a render error inside one section. React 18 unmounts the whole root
 * when a render throws, which used to leave the dark body as a black screen.
 */
export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("DevAI render error:", error, info.componentStack);
  }

  componentDidUpdate(prev: Props): void {
    if (this.state.error && prev.resetKey !== this.props.resetKey) {
      this.setState({ error: null });
    }
  }

  render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <section className="card">
        <header className="card-head">
          <h2>{this.props.title ?? "Something went wrong"}</h2>
        </header>
        <div className="card-body">
          <p className="bad-text">{error.message || String(error)}</p>
          <p className="hint">
            This section failed to render, but the rest of the interface is still running.
            The full stack trace is in the browser console.
          </p>
          <div className="row-actions">
            <button className="primary" onClick={() => this.setState({ error: null })}>
              try again
            </button>
            <button className="ghost-button" onClick={() => window.location.reload()}>
              reload page
            </button>
          </div>
        </div>
      </section>
    );
  }
}
