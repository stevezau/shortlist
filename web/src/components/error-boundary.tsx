import { Component, type ReactNode } from "react";

interface Props {
  /** Shown in place of the children once one of them throws while rendering. */
  fallback: ReactNode;
  children: ReactNode;
}

/**
 * Keeps a render error from unmounting the whole app, which is what React does when nothing catches it. A
 * lazy chunk that fails to load throws this way, for instance when the server was upgraded under an open tab.
 *
 * A class because React has no hook for this. It never recovers by itself: `React.lazy` remembers a failed
 * load, so only a page reload can try again.
 */
export class ErrorBoundary extends Component<Props, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}
