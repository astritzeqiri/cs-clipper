import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, faceit, type Demo, type FaceitMatch, type Settings } from "../api/client";
import { Empty, PageHeader, Spinner } from "../components/ui";
import { useFeedback } from "../lib/feedback";
import { cx, fmtDate, mapLabel } from "../lib/format";

export default function FaceitPage() {
  const { error, track, toast } = useFeedback();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [matches, setMatches] = useState<FaceitMatch[] | null>(null);
  const [demos, setDemos] = useState<Demo[]>([]);
  const [limit, setLimit] = useState(20);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [s, m, d] = await Promise.all([api.settings(), faceit.matches(), api.demos()]);
      setSettings(s);
      setMatches(m);
      setDemos(d);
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

  const demoFor = (m: FaceitMatch) =>
    m.local_demo ? demos.find((d) => d.filename.startsWith(m.match_id)) : undefined;

  const configured = settings?.faceit_username && settings.has_api_key;

  return (
    <>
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
          </Link>
          . Create a key at developers.faceit.com → App Studio → your app → API Keys → Server side.
        </div>
      )}
      {settings && configured && !settings.has_download_token && (
        <div className="mb-6 rounded-xl border border-accent/30 bg-accent/8 p-4 text-sm text-[#ffd2b0]">
          Listing matches works with your API key. <strong>Downloading demos</strong> needs a separate FACEIT
          Downloads API token (apply at fce.gg/downloads-api-application, approval can take weeks). Meanwhile open a
          match room, click “Watch demo”, and save the file into your demos folder; it shows up here as “on disk”.
        </div>
      )}

      {matches === null ? (
        <div className="flex justify-center py-20">
          <Spinner />
        </div>
      ) : matches.length === 0 ? (
        <Empty title="No matches fetched yet">
          {configured ? "Press “Refresh from FACEIT” to load your recent matches." : "Configure FACEIT first."}
        </Empty>
      ) : (
        <div className="card overflow-x-auto">
          <table className="w-full min-w-[680px] text-sm">
            <thead>
              <tr className="border-b border-line text-left text-xs uppercase tracking-wide text-muted">
                <th className="px-4 py-3 font-medium">Date</th>
                <th className="px-2 py-3 font-medium">Map</th>
                <th className="px-2 py-3 font-medium">Score</th>
                <th className="px-2 py-3 font-medium">Demo</th>
                <th className="px-4 py-3 text-right font-medium">Links</th>
              </tr>
            </thead>
            <tbody>
              {matches.map((m) => {
                const demo = demoFor(m);
                return (
                  <tr key={m.match_id} className="border-b border-line/60 last:border-0">
                    <td className="px-4 py-3 whitespace-nowrap text-muted">{m.date ? fmtDate(m.date) : "—"}</td>
                    <td className="px-2 py-3 font-medium">{mapLabel(m.map)}</td>
                    <td className="px-2 py-3 whitespace-nowrap">
                      <span
                        className={cx(
                          "mr-2 inline-grid size-6 place-items-center rounded text-xs font-bold",
                          m.result === "win" ? "bg-ok/15 text-ok" : m.result === "loss" ? "bg-bad/15 text-bad" : "bg-line text-muted",
                        )}
                      >
                        {m.result === "win" ? "W" : m.result === "loss" ? "L" : "?"}
                      </span>
                      <span className="font-mono">{m.score ?? "—"}</span>
                    </td>
                    <td className="px-2 py-3 text-xs">
                      {m.status === "downloaded" ? (
                        <span className="text-ok">● On disk</span>
                      ) : m.status === "expired" ? (
                        <span className="text-[#ffd166]">Expired</span>
                      ) : m.status === "error" ? (
                        <span className="text-bad" title={m.error ?? ""}>
                          Failed
                        </span>
                      ) : m.demo_url ? (
                        <span className="text-muted">Available</span>
                      ) : (
                        <span className="text-muted">No demo</span>
                      )}
                    </td>
                    <td className="px-4 py-3 text-right text-xs whitespace-nowrap">
                      {demo?.analyzed && (
                        <Link to={`/demos/${demo.id}`} className="mr-3 text-accent hover:underline">
                          Highlights →
                        </Link>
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
