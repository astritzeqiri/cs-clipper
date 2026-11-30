import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, faceit, type Clip, type Demo, type FaceitMatch, type Settings } from "../api/client";
import { Empty, PageHeader, Spinner } from "../components/ui";
import { useFeedback } from "../lib/feedback";
import { cx, fmtDate, mapLabel } from "../lib/format";

const MATCH_ID = /1-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;
const NEW = "__new__"; // upload slot for the header button (match not known yet)

type UploadState = { phase: "uploading" | "processing" | "analyzing"; pct: number };

export default function FaceitPage() {
  const { error, track, toast } = useFeedback();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [matches, setMatches] = useState<FaceitMatch[] | null>(null);
  const [demos, setDemos] = useState<Demo[]>([]);
  const [clips, setClips] = useState<Clip[]>([]);
  const [limit, setLimit] = useState(20);
  const [busy, setBusy] = useState(false);
  const [uploads, setUploads] = useState<Record<string, UploadState>>({});
  const fileInput = useRef<HTMLInputElement>(null);
  const target = useRef<{ match?: string; replace?: boolean }>({});

  const load = useCallback(async () => {
    try {
      const [s, m, d, c] = await Promise.all([api.settings(), faceit.matches(), api.demos(), api.clips()]);
      setSettings(s);
      setMatches(m);
      setDemos(d);
      setClips(c);
    } catch (e) {
      error(e);
    }
  }, [error]);

  useEffect(() => {
    load();
  }, [load]);

  const run = async (download: boolean) => {
    setBusy(true);
    try {
      track(await faceit.sync({ limit, download }), (job) => {
        const r = job.result as { matches?: number; downloaded?: number } | null;
        toast(download ? `${r?.downloaded ?? 0} demos on disk` : `Fetched ${r?.matches ?? 0} matches`, "success");
        load();
        setBusy(false);
      });
    } catch (e) {
      error(e);
      setBusy(false);
    }
  };

  const setUpload = (key: string, state: UploadState | null) =>
    setUploads((u) => {
      const next = { ...u };
      if (state) next[key] = state;
      else delete next[key];
      return next;
    });

  /** Open the file picker for a match row (or the header button, match = undefined). */
  const pick = (match?: string, replace = false) => {
    target.current = { match, replace };
    if (fileInput.current) {
      fileInput.current.value = "";
      fileInput.current.click();
    }
  };

  const upload = async (file: File) => {
    let { match } = target.current;
    const { replace } = target.current;
    if (!match && !MATCH_ID.test(file.name)) {
      const answer = window.prompt(
        `Which FACEIT match is “${file.name}” from?\nPaste the match room link or the match id (1-xxxxxxxx-…).`,
      );
      if (!answer) return;
      if (!MATCH_ID.test(answer)) {
        toast("That doesn't contain a FACEIT match id (it looks like 1-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx).", "error");
        return;
      }
      match = answer;
    }
    const key = match?.match(MATCH_ID)?.[0].toLowerCase() ?? file.name.match(MATCH_ID)?.[0].toLowerCase() ?? NEW;
    setUpload(key, { phase: "uploading", pct: 0 });
    try {
      const res = await faceit.uploadDemo(file, {
        match,
        replace,
        onProgress: (f) => setUpload(key, { phase: f >= 1 ? "processing" : "uploading", pct: Math.round(f * 100) }),
      });
      setUpload(key, { phase: "analyzing", pct: 100 });
      toast(`Demo saved for match ${res.match_id.slice(0, 10)}…; analyzing`, "info");
      load();
      track(res.job, () => {
        setUpload(key, null);
        toast("Demo analyzed. Open the match to pick highlights and render clips.", "success");
        load();
      });
    } catch (e) {
      setUpload(key, null);
      error(e);
    }
  };

  const demoFor = (m: FaceitMatch) => demos.find((d) => d.faceit_match_id === m.match_id);
  const clipCount = (demoId?: number) => (demoId ? clips.filter((c) => c.demo_id === demoId).length : 0);

  const configured = settings?.faceit_username && settings.has_api_key;
  const pending = uploads[NEW];

  return (
    <>
      <input
        ref={fileInput}
        type="file"
        accept=".dem,.zst,.gz"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) upload(f);
        }}
      />
      <PageHeader
        title="FACEIT"
        subtitle={settings?.faceit_username ? `Recent CS2 matches for ${settings.faceit_username}` : "Your recent CS2 matches"}
        actions={
          <>
            <label className="flex items-center gap-2 text-sm text-muted">
              Last
              <select className="input w-20 py-1.5" value={limit} onChange={(e) => setLimit(Number(e.target.value))}>
                {[10, 20, 50, 100].map((n) => (
                  <option key={n}>{n}</option>
                ))}
              </select>
            </label>
            <button className="btn-ghost" disabled={!configured || busy} onClick={() => run(false)}>
              {busy && <Spinner />} Refresh from FACEIT
            </button>
            <button className="btn-ghost" disabled={!!pending} onClick={() => pick()} title="Upload a .dem / .dem.zst for any FACEIT match">
              {pending ? <UploadLabel state={pending} /> : "Upload demo"}
            </button>
            <button
              className="btn-primary"
              disabled={!configured || !settings?.has_download_token || busy}
              title={settings?.has_download_token ? undefined : "Needs a Downloads API token (see below)"}
              onClick={() => run(true)}
            >
              Download new demos
            </button>
          </>
        }
      />

      {settings && !configured && (
        <div className="card mb-6 p-4 text-sm">
          Add your FACEIT nickname and a server-side API key in{" "}
          <Link to="/settings" className="text-accent underline">
            Settings
          </Link>{" "}
          to list your matches here. Create a key at developers.faceit.com → App Studio → your app → API Keys → Server
          side. Without a key you can still <strong>Upload demo</strong>: the match is added from the file.
        </div>
      )}
      {settings && configured && !settings.has_download_token && (
        <div className="mb-6 rounded-xl border border-accent/30 bg-accent/8 p-4 text-sm text-[#ffd2b0]">
          Downloading demos automatically needs a separate FACEIT Downloads API token. Meanwhile, open a match room,
          click “Watch demo”, then use <strong>Upload demo</strong> on that match below.
        </div>
      )}

      {matches === null ? (
        <div className="flex justify-center py-20">
          <Spinner />
        </div>
      ) : matches.length === 0 ? (
        <Empty title="No matches yet">
          {configured
            ? "Press “Refresh from FACEIT” to load your recent matches, or upload a demo."
            : "Upload a demo (keep FACEIT's filename, or paste the match room link when asked) to add its match."}
        </Empty>
      ) : (
        <div className="card overflow-x-auto">
          <table className="w-full min-w-[760px] text-sm">
            <thead>
              <tr className="border-b border-line text-left text-xs uppercase tracking-wide text-muted">
                <th className="px-4 py-3 font-medium">Date</th>
                <th className="px-2 py-3 font-medium">Map</th>
                <th className="px-2 py-3 font-medium">Score</th>
                <th className="px-2 py-3 font-medium">Demo</th>
                <th className="px-4 py-3 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody>
              {matches.map((m) => {
                const demo = demoFor(m);
                const up = uploads[m.match_id];
                const nClips = clipCount(demo?.id);
                const date = m.date ?? demo?.date;
                return (
                  <tr key={m.match_id} className="border-b border-line/60 last:border-0">
                    <td className="px-4 py-3 whitespace-nowrap text-muted">
                      {date ? fmtDate(date) : "—"}
                      <div className="font-mono text-[10px] opacity-60" title={m.match_id}>
                        {m.match_id.slice(0, 15)}…
                      </div>
                    </td>
                    <td className="px-2 py-3 font-medium">{mapLabel(m.map ?? demo?.map)}</td>
                    <td className="px-2 py-3 whitespace-nowrap">
                      {m.result !== "unknown" || m.score ? (
                        <>
                          <span
                            className={cx(
                              "mr-2 inline-grid size-6 place-items-center rounded text-xs font-bold",
                              m.result === "win" ? "bg-ok/15 text-ok" : m.result === "loss" ? "bg-bad/15 text-bad" : "bg-line text-muted",
                            )}
                          >
                            {m.result === "win" ? "W" : m.result === "loss" ? "L" : "?"}
                          </span>
                          <span className="font-mono">{m.score ?? "—"}</span>
                        </>
                      ) : demo?.score ? (
                        <span className="font-mono">
                          {demo.score.A} - {demo.score.B}
                        </span>
                      ) : (
                        <span className="text-muted">—</span>
                      )}
                    </td>
                    <td className="px-2 py-3 text-xs">
                      {up ? (
                        <span className="text-accent">
                          <UploadLabel state={up} />
                        </span>
                      ) : demo ? (
                        demo.analyzed ? (
                          <span className="text-ok">● Analyzed · {demo.highlight_count} highlights</span>
                        ) : demo.error ? (
                          <span className="text-bad" title={demo.error}>
                            Unreadable demo
                          </span>
                        ) : (
                          <span className="text-ok">● On disk</span>
                        )
                      ) : m.status === "expired" ? (
                        <span className="text-[#ffd166]">Expired</span>
                      ) : m.status === "error" ? (
                        <span className="text-bad" title={m.error ?? ""}>
                          Failed
                        </span>
                      ) : (
                        <span className="text-muted">Not on this PC</span>
                      )}
                    </td>
                    <td className="px-4 py-3 text-right text-xs whitespace-nowrap">
                      {demo?.analyzed && (
                        <Link to={`/demos/${demo.id}`} className="mr-3 text-accent hover:underline">
                          Highlights & render →
                        </Link>
                      )}
                      {nClips > 0 && demo && (
                        <Link to={`/clips?demo=${demo.id}`} className="mr-3 text-ink hover:underline">
                          {nClips} clip{nClips === 1 ? "" : "s"}
                        </Link>
                      )}
                      {!demo && !up && (
                        <button className="btn-primary mr-3 px-2.5 py-1 text-xs" onClick={() => pick(m.match_id)}>
                          Upload demo
                        </button>
                      )}
                      {demo && !up && (
                        <button className="mr-3 text-muted hover:text-ink" onClick={() => pick(m.match_id, true)}>
                          Replace demo
                        </button>
                      )}
                      {m.faceit_url && (
                        <a href={m.faceit_url} target="_blank" rel="noreferrer" className="text-muted hover:text-ink">
                          Match room ↗
                        </a>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function UploadLabel({ state }: { state: UploadState }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <Spinner />
      {state.phase === "uploading" ? `Uploading ${state.pct}%` : state.phase === "processing" ? "Saving…" : "Analyzing…"}
    </span>
  );
}
