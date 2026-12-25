/**
 * A stand-in for the browser's EventSource that a test can push events through. jsdom ships none, and
 * the stub in setup.ts only keeps pages that never expect an event from crashing.
 *
 * Install it with `vi.stubGlobal("EventSource", FakeEventSource)`.
 */
export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  private listeners: Record<string, ((event: MessageEvent<string>) => void)[]> = {};
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;

  constructor(readonly url: string = "") {
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, handler: (event: MessageEvent<string>) => void) {
    (this.listeners[type] ??= []).push(handler);
  }

  close() {
    this.closed = true;
  }

  /** Deliver `data` as the server sends it: one JSON document. */
  emit(type: string, data: unknown) {
    this.emitRaw(type, JSON.stringify(data));
  }

  /** Deliver a body as it stands, for the cases where it is not valid JSON. */
  emitRaw(type: string, data: string) {
    for (const handler of this.listeners[type] ?? []) {
      handler({ data } as MessageEvent<string>);
    }
  }
}
