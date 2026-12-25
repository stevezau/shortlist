/** A page's code could not be fetched: after an upgrade the old files are gone from the server. */
export class PageLoadError extends Error {
  constructor(cause: unknown) {
    super("Couldn't load this page's code.", { cause });
    this.name = "PageLoadError";
  }
}
