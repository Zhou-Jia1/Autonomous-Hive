import { Component, Suspense } from "react";
import type { ReactNode } from "react";

type Props = { name: string; children: ReactNode };

/** Keep the rest of the page usable if a release changes during a session. */
export class DeferredSection extends Component<Props, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }

  render() {
    if (this.state.failed) return <section role="alert">
      <p>Could not open {this.props.name}. Save any changes on the page before reloading.</p>
      <button type="button" onClick={() => location.reload()}>Reload page</button>
    </section>;
    return <Suspense fallback={<p role="status">Loading {this.props.name}…</p>}>
      {this.props.children}
    </Suspense>;
  }
}

