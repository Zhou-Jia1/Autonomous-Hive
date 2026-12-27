import { Component, Suspense } from "react";
import type { ReactNode } from "react";

type Props = { name: string; children: ReactNode };

/** Keep the rest of the page usable if a release changes during a session. */
export class DeferredSection extends Component<Props, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }

  render() {
    if (this.state.failed) return <section role="alert">
      <p>{this.props.name}未能打开。请先保存当前页面的其他输入，再重新加载。</p>
      <button type="button" onClick={() => location.reload()}>重新加载页面</button>
    </section>;
    return <Suspense fallback={<p role="status">正在加载{this.props.name}…</p>}>
      {this.props.children}
    </Suspense>;
  }
}

