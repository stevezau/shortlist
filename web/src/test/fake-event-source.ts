type Listener = (event: MessageEvent<string>) => void;

/** jsdom has no EventSource. Stub this one with `vi.stubGlobal` to fire server events at `useSSE`. */
export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  closed = false;
  listeners: Record<string, Listener[]> = {};
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(readonly url: string) {
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: Listener) {
    (this.listeners[type] ??= []).push(listener);
  }

  removeEventListener(type: string, listener: Listener) {
    this.listeners[type] = (this.listeners[type] ?? []).filter((known) => known !== listener);
  }

  close() {
    this.closed = true;
  }

  emit(type: string, data: unknown) {
    this.emitRaw(type, JSON.stringify(data));
  }

  /** The payload exactly as written, for what a server should never send. */
  emitRaw(type: string, data: string) {
    for (const listener of this.listeners[type] ?? []) listener({ data } as MessageEvent<string>);
  }
}
