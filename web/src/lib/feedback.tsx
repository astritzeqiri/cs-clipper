/**
 * Toasts and background-job tracking.
 *
 * `track(job, onDone)` polls GET /api/jobs/{id} until it finishes, shows a progress bar
 * in the dock, and raises a toast on error.
 */
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { api, type Job } from "../api/client";
import { cx } from "./format";

type Toast = { id: number; kind: "error" | "success" | "info"; text: string };
type Tracked = { job: Job; onDone?: (job: Job) => void };

type Ctx = {
  toast: (text: string, kind?: Toast["kind"]) => void;
  error: (e: unknown) => void;
  track: (job: Job, onDone?: (job: Job) => void) => void;
  jobs: Job[];
};

const FeedbackContext = createContext<Ctx | null>(null);

export function useFeedback() {
  const ctx = useContext(FeedbackContext);
  if (!ctx) throw new Error("useFeedback outside FeedbackProvider");
  return ctx;
}

export function FeedbackProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [tracked, setTracked] = useState<Record<string, Tracked>>({});
  const nextId = useRef(1);
  const trackedRef = useRef(tracked);
  trackedRef.current = tracked;

  const toast = useCallback((text: string, kind: Toast["kind"] = "info") => {
    const id = nextId.current++;
    setToasts((t) => [...t, { id, kind, text }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), kind === "error" ? 8000 : 4000);
  }, []);

  const error = useCallback((e: unknown) => toast(e instanceof Error ? e.message : String(e), "error"), [toast]);

  const track = useCallback((job: Job, onDone?: (job: Job) => void) => {
    setTracked((t) => ({ ...t, [job.id]: { job, onDone } }));
  }, []);

  const active = Object.values(tracked).some((t) => t.job.status === "queued" || t.job.status === "running");
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(async () => {
      for (const { job, onDone } of Object.values(trackedRef.current)) {
        if (job.status === "done" || job.status === "error") continue;
        try {
          const fresh = await api.job(job.id);
          setTracked((t) => ({ ...t, [job.id]: { job: fresh, onDone } }));
          if (fresh.status === "error") toast(`${fresh.title}: ${fresh.error}`, "error");
          if (fresh.status === "done") onDone?.(fresh);
          if (fresh.status === "done" || fresh.status === "error") {
            setTimeout(() => setTracked(({ [job.id]: _gone, ...rest }) => rest), 2500);
          }
        } catch (e) {
          setTracked(({ [job.id]: _gone, ...rest }) => rest);
          error(e);
        }
      }
    }, 600);
    return () => clearInterval(timer);
  }, [active, toast, error]);

  const jobs = Object.values(tracked).map((t) => t.job);

  return (
    <FeedbackContext.Provider value={{ toast, error, track, jobs }}>
      {children}
      <div className="pointer-events-none fixed right-4 bottom-4 z-50 flex w-[min(380px,calc(100vw-2rem))] flex-col gap-2">
        {jobs.map((j) => (
          <div key={j.id} className="card pointer-events-auto p-3 shadow-xl shadow-black/40">
            <div className="flex items-center justify-between gap-3 text-sm">
              <span className="truncate font-medium">{j.title}</span>
              <span className={cx("text-xs", j.status === "error" ? "text-bad" : "text-muted")}>
                {j.status === "done" ? "Done" : j.status === "error" ? "Failed" : `${Math.round(j.progress * 100)}%`}
              </span>
            </div>
            <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-line">
              <div
                className={cx(
                  "h-full rounded-full transition-[width] duration-500",
                  j.status === "error" ? "bg-bad" : j.status === "done" ? "bg-ok" : "bg-accent",
                )}
                style={{ width: `${Math.max(4, j.progress * 100)}%` }}
              />
            </div>
            {j.message && j.status === "running" && <p className="mt-1.5 truncate text-xs text-muted">{j.message}</p>}
          </div>
        ))}
        {toasts.map((t) => (
          <div
            key={t.id}
            role={t.kind === "error" ? "alert" : "status"}
            className={cx(
              "pointer-events-auto rounded-lg border px-4 py-3 text-sm shadow-xl shadow-black/40",
              t.kind === "error" && "border-bad/50 bg-[#2a1416] text-[#ffd6d6]",
              t.kind === "success" && "border-ok/40 bg-[#10241a] text-[#c9f5dc]",
              t.kind === "info" && "border-line bg-panel-2",
            )}
          >
            {t.text}
          </div>
        ))}
      </div>
    </FeedbackContext.Provider>
  );
}
