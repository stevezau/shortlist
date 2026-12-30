/** Colouring for the email template editor: HTML tags, `{{ }}` values, `{% %}` blocks and `{# #}` comments. */

export type TokenKind = "tag" | "value" | "block" | "comment" | null;

export interface Token {
  text: string;
  kind: TokenKind;
}

/** Above this the editor shows plain text, so typing stays quick. */
export const HIGHLIGHT_LIMIT = 40_000;

// Each of the braced forms stops at the next opening of its own kind, so unclosed ones are read once, not once each.
const PARTS = /(\{\{(?:(?!\{\{)[\s\S])*?\}\})|(\{%(?:(?!\{%)[\s\S])*?%\})|(\{#(?:(?!\{#)[\s\S])*?#\})|(<\/?[a-z!][a-z0-9-]*|\/?>)/gi;

/** The source cut into pieces that join back to exactly what it was. */
export function highlight(source: string): Token[] {
  const tokens: Token[] = [];
  let done = 0;
  for (const match of source.matchAll(PARTS)) {
    const [text, value, block, comment] = match;
    if (match.index > done) tokens.push({ text: source.slice(done, match.index), kind: null });
    tokens.push({ text, kind: value ? "value" : block ? "block" : comment ? "comment" : "tag" });
    done = match.index + text.length;
  }
  if (done < source.length) tokens.push({ text: source.slice(done), kind: null });
  return tokens;
}
