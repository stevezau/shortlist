import Markdown, { type Components } from "react-markdown";
import { Link } from "react-router";

const APP_PAGES = new Set([
  "", // the dashboard
  "rows",
  "users",
  "runs",
  "privacy",
  "library",
  "requests",
  "activity",
  "settings",
  "issue",
]);

/** Whether a link in an answer stays inside this app. `//host` would leave it, so it does not. */
function isAppPath(href: string): boolean {
  if (!href.startsWith("/") || href.startsWith("//")) return false;
  return APP_PAGES.has(href.slice(1).split(/[/?#]/)[0] ?? "");
}

/**
 * An answer's markdown. The model reads titles, plots and web text, so what it writes is not trusted: no raw
 * HTML, no images (they would call out to another server), and only links to pages of this app.
 */
export function AskAnswer({ markdown, onNavigate }: { markdown: string; onNavigate: () => void }) {
  const components: Components = {
    a: ({ href, children }) =>
      href && isAppPath(href) ? (
        <Link to={href} onClick={onNavigate} className="text-primary underline underline-offset-4">
          {children}
        </Link>
      ) : (
        <>{children}</>
      ),
    p: ({ node: _node, ...props }) => <p {...props} />,
    ul: ({ node: _node, ...props }) => <ul className="list-disc space-y-1 pl-5" {...props} />,
    ol: ({ node: _node, ...props }) => <ol className="list-decimal space-y-1 pl-5" {...props} />,
    strong: ({ node: _node, ...props }) => <strong className="font-semibold" {...props} />,
  };
  return (
    <div className="space-y-2 text-sm [overflow-wrap:anywhere]">
      <Markdown skipHtml disallowedElements={["img"]} components={components}>
        {markdown}
      </Markdown>
    </div>
  );
}
