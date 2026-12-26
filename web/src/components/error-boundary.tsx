import { RefreshCw } from "lucide-react";
import { Component, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { PageLoadError } from "@/lib/page-load-error";

/**
 * What would otherwise be a blank screen: React unmounts the whole app when a render throws and nothing
 * catches it. The only way on is to reload the document, because `React.lazy` keeps a rejected import.
 *
 * `resetKey` is the address: a different one gives the children another try. `fallback` replaces the message,
 * for a part of the page that can go missing without one.
 */
export class ErrorBoundary extends Component<
  { children: ReactNode; resetKey?: string; fallback?: ReactNode },
  { failure: { error: unknown } | null }
> {
  state = { failure: null as { error: unknown } | null };

  static getDerivedStateFromError(error: unknown) {
    return { failure: { error } };
  }

  componentDidUpdate(previous: { resetKey?: string }) {
    if (previous.resetKey !== this.props.resetKey && this.state.failure) this.setState({ failure: null });
  }

  render() {
    const { failure } = this.state;
    if (!failure) return this.props.children;
    if (this.props.fallback !== undefined) return this.props.fallback;
    return (
      <div
        role="alert"
        className="m-4 flex flex-col items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4"
      >
        <p className="text-sm text-foreground">
          {failure.error instanceof PageLoadError
            ? "Couldn’t load this page. Shortlist may have been updated. Reload the page."
            : "This page hit an error. Reload the page to carry on."}
        </p>
        <Button variant="outline" size="sm" onClick={() => window.location.reload()}>
          <RefreshCw aria-hidden="true" />
          Reload
        </Button>
      </div>
    );
  }
}
