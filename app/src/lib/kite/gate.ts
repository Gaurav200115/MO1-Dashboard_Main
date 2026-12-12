/**
 * Rate-limit gates for the Kite REST endpoints. Kite publishes a separate limit
 * per family — quote is 1 req/sec, historical candles 3 req/sec — so each gets
 * its own gate rather than one shared budget that would throttle the faster one
 * down to the slower.
 *
 * Two priority tiers, because the nightly EOD scan queues 184 historical calls
 * back to back. On a single FIFO queue an interactive chart request arriving
 * mid-scan would sit behind all of them for a minute. Foreground drains first;
 * background only moves when nothing interactive is waiting.
 *
 * A third tier above both, `urgent` (2026-12-12): the quote an entry is priced from. Open
 * positions are re-quoted every 2 s per engine, so an entry quote used to queue behind those
 * and could wait a second or two; now it takes the next slot. It still waits for that slot -
 * the 1 req/sec limit is Kite's, not ours.
 *
 * Only the *starts* are spaced — the limit is on request rate, not concurrency,
 * so a slow response never delays the next slot.
 */

type Task = () => void;

export class Gate {
  private urgent: Task[] = [];
  private foreground: Task[] = [];
  private background: Task[] = [];
  private last = 0;
  private timer: NodeJS.Timeout | null = null;

  constructor(private readonly minGapMs: number) {}

  run<T>(work: () => Promise<T>, opts?: { background?: boolean; urgent?: boolean }): Promise<T> {
    return new Promise<T>((resolve, reject) => {
      const task = () => {
        try {
          work().then(resolve, reject);
        } catch (err) {
          reject(err);
        }
      };
      if (opts?.urgent) this.urgent.push(task);
      else if (opts?.background) this.background.push(task);
      else this.foreground.push(task);
      this.pump();
    });
  }

  /** Queue depth, so a caller can report progress without reaching inside. */
  pending(): number {
    return this.urgent.length + this.foreground.length + this.background.length;
  }

  private pump(): void {
    if (this.timer) return;
    if (this.pending() === 0) return;

    // A free slot is taken now, not on the next timer turn (2026-12-12) - an order sent with
    // the gate idle leaves at once.
    const wait = Math.max(0, this.last + this.minGapMs - Date.now());
    if (wait === 0) {
      this.next();
      this.pump();
      return;
    }
    this.timer = setTimeout(() => {
      this.timer = null;
      this.next();
      this.pump();
    }, wait);
  }

  private next(): void {
    const task = this.urgent.shift() ?? this.foreground.shift() ?? this.background.shift();
    if (task) {
      this.last = Date.now();
      task();
    }
  }
}

/**
 * Pinned to globalThis so Next's dev hot reload keeps one gate per limit. Two
 * module instances would each think they owned the whole budget and together
 * double the request rate.
 */
const globalRef = globalThis as typeof globalThis & {
  __kiteGates?: { history: Gate; quote: Gate };
};

globalRef.__kiteGates ??= {
  // 350ms and 1100ms rather than 333/1000 — a little headroom absorbs clock
  // jitter, and tripping the limit costs far more than the milliseconds do.
  history: new Gate(350),
  quote: new Gate(1100),
};

export const historyGate = globalRef.__kiteGates.history;
export const quoteGate = globalRef.__kiteGates.quote;

/**
 * Real orders and the order book. Kite allows 10 orders a second; 120ms leaves
 * room under that. Kept on a global of its own rather than added to the object
 * above, so a process that hot-reloads into this code still gets one.
 */
const orderRef = globalThis as typeof globalThis & { __kiteOrderGate?: Gate };
orderRef.__kiteOrderGate ??= new Gate(120);
export const orderGate = orderRef.__kiteOrderGate;
