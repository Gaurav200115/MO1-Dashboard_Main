"use client";

import { useEffect, useState } from "react";
import type { SwingReply } from "./swing/types";

/** The list moves every 15 minutes; a minute's wait after that is nothing. */
const POLL_MS = 60_000;

export interface SwingResult {
  reply: SwingReply | null;
  error: string | null;
}

export function useSwing(): SwingResult {
  const [result, setResult] = useState<SwingResult>({ reply: null, error: null });

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const response = await fetch("/api/swing");
        if (!response.ok) throw new Error(`Swing list unavailable (${response.status})`);
        const reply = (await response.json()) as SwingReply;
        if (alive) setResult({ reply, error: null });
      } catch (err) {
        // The last list stays on screen; it carries its own time.
        if (alive) setResult((was) => ({ ...was, error: err instanceof Error ? err.message : "Swing list unavailable" }));
      }
    };
    void load();
    const timer = setInterval(load, POLL_MS);
    window.addEventListener("focus", load);
    return () => {
      alive = false;
      clearInterval(timer);
      window.removeEventListener("focus", load);
    };
  }, []);

  return result;
}
