import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type Demo, type Recording, type RenderStatus } from "../api/client";
import { useFeedback } from "../lib/feedback";
import { fmtSize } from "../lib/format";

type Props = {
  demo: Demo;
  highlightIds: number[];
  onCut: () => void;
};

/** Clip source: render in CS2 with HLAE, or cut from a recording (picker + sync offset). */
export default function CutPanel({ demo, highlightIds, onCut }: Props) {
  const [source, setSource] = useState<"render" | "recording">("render");
  return (
    <section className="card p-4 sm:p-5" aria-label="Make clips">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">Make clips</h2>
        <div className="inline-flex rounded-md border border-line p-0.5 text-xs" role="tablist" aria-label="Clip source">
          {(["render", "recording"] as const).map((m) => (
            <button
              key={m}
              role="tab"
              aria-selected={source === m}
              onClick={() => setSource(m)}
              className={`rounded px-2.5 py-1 ${source === m ? "bg-panel-2 text-ink" : "text-muted"}`}
            >
              {m === "render" ? "Render in CS2" : "Cut from recording"}
            </button>
          ))}
        </div>
      </div>
      {source === "render" ? (
        <RenderPanel demo={demo} highlightIds={highlightIds} onCut={onCut} />
      ) : (
        <RecordingCut demo={demo} highlightIds={highlightIds} onCut={onCut} />
      )}
    </section>
  );
}

/** Render the selected highlights in CS2 (HLAE recorder on the server PC). */
function RenderPanel({ highlightIds, demo, onCut }: Props) {
  const { error, track, toast } = useFeedback();
  const [status, setStatus] = useState<RenderStatus | null>(null);
  const [checking, setChecking] = useState(false);

  const check = () => {
    setChecking(true);
    api
      .renderStatus()
      .then(setStatus)
      .catch(error)
      .finally(() => setChecking(false));
  };

  useEffect(() => {
    check();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const render = async () => {
    try {
      const job = await api.render({ demo_id: demo.id, highlight_ids: highlightIds });
      track(job, (done) => {
        const r = done.result as { clip_ids?: number[]; errors?: string[] } | null;
        const n = r?.clip_ids?.length ?? 0;
        const failed = r?.errors?.length ?? 0;
        toast(
          `Rendered ${n} clip${n === 1 ? "" : "s"}${failed ? `, ${failed} failed` : ""}. Open the Clips page to watch them.`,
          failed ? "error" : "success",
        );
        onCut();
        check();
      });
    } catch (e) {
      error(e);
    }
  };

  const failed = status?.checks.filter((c) => !c.ok && c.fatal) ?? [];
  const ready = highlightIds.length > 0 && status?.available && status.ok && status.allowed_here;

  return (
    <div>
      <p className="text-sm text-muted">
        Records the selected highlights from the demo in first person: CS2 is started once through HLAE (insecure,
        LAN-only, local demo playback), jumps from highlight to highlight recording each one, then closes. About 30 s
        to start plus ~15–25 s per highlight. One render at a time.
      </p>
      <div className="mt-3 rounded-md border border-line px-3 py-2 text-xs">
        {!status ? (
          <span className="text-muted">Checking the recorder…</span>
        ) : !status.available ? (
          <span className="text-bad">Recorder not available: {status.error}</span>
        ) : status.busy ? (
          <span className="text-[#ffc89e]">A render is running right now; new renders wait for it.</span>
        ) : status.ok ? (
          <span className="text-ok">Recorder ready (CS2 and FACEIT are closed).</span>
        ) : (
          <div className="text-bad">
            Can't render right now:
            <ul className="mt-1 list-disc pl-5">
              {failed.map((c) => (
                <li key={c.name}>
                  {c.name}: {c.detail}
                </li>
              ))}
            </ul>
          </div>
        )}
        {status && !status.allowed_here && (
          <p className="mt-1 text-[#ffc89e]">
            Rendering starts CS2 on the server PC, so it can only be started from that PC. You can still browse and
            watch clips from here.
          </p>
        )}
      </div>
      <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
        <button className="text-sm text-muted hover:text-ink" onClick={check} disabled={checking}>
          {checking ? "Checking…" : "Re-check"}
        </button>
        <div className="flex items-center gap-3">
          <Link to={`/clips?demo=${demo.id}`} className="text-sm text-muted hover:text-ink">
            View clips
          </Link>
          <button className="btn-primary" disabled={!ready} onClick={render}>
            Render {highlightIds.length} selected clip{highlightIds.length === 1 ? "" : "s"}
          </button>
        </div>
      </div>
    </div>
  );
}

/** Recording picker, sync offset (or round-1 calibration) and the cut button. */
function RecordingCut({ demo, highlightIds, onCut }: Props) {
  const { error, track, toast } = useFeedback();
  const [recordings, setRecordings] = useState<Recording[]>([]);
  const [recording, setRecording] = useState(demo.recording_path ?? "");
  const [mode, setMode] = useState<"offset" | "round1">("offset");
  const [offset, setOffset] = useState(demo.sync_offset != null ? String(demo.sync_offset) : "");
  const [round1, setRound1] = useState("");
  const [fast, setFast] = useState(false);

  const loadRecordings = () =>
    api
      .recordings()
      .then((r) => {
        setRecordings(r);
        setRecording((cur) => {
          if (cur) return cur;
          const ph = r.find((x) => x.filename.startsWith("placeholder_") && x.filename.includes(demo.filename.replace(/\.dem$/, "")));
          if (ph && demo.sync_offset == null) setOffset("0");
          return (ph ?? r[0])?.path ?? "";
        });
      })
      .catch(error);

  useEffect(() => {
    loadRecordings();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [demo.id]);

  const makePlaceholder = async () => {
    try {
      track(await api.placeholder(demo.id), (job) => {
        const path = (job.result as { path?: string } | null)?.path;
        toast("Placeholder recording ready", "success");
        loadRecordings().then(() => {
          if (path) {
            setRecording(path);
            setMode("offset");
            setOffset("0");
          }
        });
      });
    } catch (e) {
      error(e);
    }
  };

  const cut = async () => {
    try {
      const job = await api.cut({
        demo_id: demo.id,
        highlight_ids: highlightIds,
        recording,
        offset: mode === "offset" && offset !== "" ? Number(offset) : null,
        round1_at: mode === "round1" ? round1 : null,
        fast,
      });
      track(job, (done) => {
        const n = (done.result as { clip_ids?: number[] } | null)?.clip_ids?.length ?? 0;
        toast(`Cut ${n} clip${n === 1 ? "" : "s"}. Open the Clips page to watch them.`, "success");
        onCut();
      });
    } catch (e) {
      error(e);
    }
  };

  const isPlaceholder = recording.includes("/placeholder_");
  const ready = highlightIds.length > 0 && recording && (mode === "offset" ? offset !== "" : round1 !== "");

  return (
    <div>
      <div className="grid gap-4 lg:grid-cols-[2fr_1fr]">
        <div>
          <label className="label" htmlFor="recording">
            Recording
          </label>
          <input
            id="recording"
            className="input font-mono text-xs"
            list="recordings"
            placeholder="/absolute/path/to/obs-recording.mp4"
            value={recording}
            onChange={(e) => setRecording(e.target.value)}
          />
          <datalist id="recordings">
            {recordings.map((r) => (
              <option key={r.path} value={r.path}>
                {r.filename} · {fmtSize(r.size)}
              </option>
            ))}
          </datalist>
          <p className="mt-1.5 text-xs text-muted">
            {recordings.length} file{recordings.length === 1 ? "" : "s"} in your recordings folder.{" "}
            <button className="text-accent hover:underline" onClick={makePlaceholder}>
              Generate a placeholder recording
            </button>{" "}
            from this demo if you have no footage yet.
          </p>
          {isPlaceholder && (
            <p className="mt-2 rounded-md border border-accent/30 bg-accent/8 px-3 py-2 text-xs text-[#ffc89e]">
              Placeholder video: match clock and kill feed rendered from the demo, not gameplay. Use offset 0.
            </p>
          )}
        </div>
        <div>
          <span className="label">Sync</span>
          <div className="mb-2 inline-flex rounded-md border border-line p-0.5 text-xs" role="tablist">
            {(["offset", "round1"] as const).map((m) => (
              <button
                key={m}
                role="tab"
                aria-selected={mode === m}
                onClick={() => setMode(m)}
                className={`rounded px-2.5 py-1 ${mode === m ? "bg-panel-2 text-ink" : "text-muted"}`}
              >
                {m === "offset" ? "Offset" : "Round 1 time"}
              </button>
            ))}
          </div>
          {mode === "offset" ? (
            <input
              className="input font-mono"
              inputMode="decimal"
              aria-label="Sync offset in seconds"
              placeholder="seconds, e.g. 29.5"
              value={offset}
              onChange={(e) => setOffset(e.target.value)}
            />
          ) : (
            <input
              className="input font-mono"
              aria-label="Recording time when round 1 goes live"
              placeholder="m:ss when round 1 goes live"
              value={round1}
              onChange={(e) => setRound1(e.target.value)}
            />
          )}
          <p className="mt-1.5 text-xs text-muted">
            {mode === "offset"
              ? "Recording time = demo time + offset."
              : "Pause your recording when round 1's freeze time ends and type that time."}
          </p>
        </div>
      </div>
      <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
        <label className="flex items-center gap-2 text-sm text-muted">
          <input type="checkbox" className="accent-[var(--color-accent)]" checked={fast} onChange={(e) => setFast(e.target.checked)} />
          Fast cut (no re-encode, snaps to keyframes)
        </label>
        <div className="flex items-center gap-3">
          <Link to={`/clips?demo=${demo.id}`} className="text-sm text-muted hover:text-ink">
            View clips
          </Link>
          <button className="btn-primary" disabled={!ready} onClick={cut}>
            Cut {highlightIds.length} selected clip{highlightIds.length === 1 ? "" : "s"}
          </button>
        </div>
      </div>
    </div>
  );
}
