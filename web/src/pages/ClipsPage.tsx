import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, type Clip, type Demo } from "../api/client";
import { Empty, PageHeader, Spinner, TypeBadge } from "../components/ui";
import { useFeedback } from "../lib/feedback";
import { cx, fmtDate, fmtSize, mapLabel } from "../lib/format";

export default function ClipsPage() {
  const { error, toast } = useFeedback();
  const [clips, setClips] = useState<Clip[] | null>(null);
  const [player, setPlayer] = useState<string>("");
  const [confirming, setConfirming] = useState<number | null>(null);

  const [demos, setDemos] = useState<Demo[]>([]);
  const load = useCallback(
    () =>
      Promise.all([api.clips(), api.demos()])
        .then(([c, d]) => {
          setClips(c);
          setDemos(d);
        })
        .catch(error),
    [error],
  );
  useEffect(() => {
    load();
  }, [load]);

  const [params, setParams] = useSearchParams();
  const demoId = params.get("demo") ? Number(params.get("demo")) : null;
  const inMatch = useMemo(
    () => (clips ?? []).filter((c) => demoId == null || c.demo_id === demoId),
    [clips, demoId],
  );
  const shown = inMatch.filter((c) => !player || c.player === player);

  const players = useMemo(() => {
    const c: Record<string, number> = {};
    for (const x of inMatch) c[x.player] = (c[x.player] ?? 0) + 1;
    return Object.entries(c).sort((a, b) => b[1] - a[1]);
  }, [inMatch]);

  /** Matches that have clips, newest first, labelled "Mirage · Nov 27, 2026 …". */
  const matches = useMemo(() => {
    const counts: Record<number, number> = {};
    for (const c of clips ?? []) if (c.demo_id != null) counts[c.demo_id] = (counts[c.demo_id] ?? 0) + 1;
    return demos
      .filter((d) => counts[d.id])
      .map((d) => ({ demo: d, n: counts[d.id] }))
      .sort((a, b) => (b.demo.match_date ?? b.demo.date).localeCompare(a.demo.match_date ?? a.demo.date));
  }, [clips, demos]);
  const matchLabel = (d: Demo) => `${mapLabel(d.map)} · ${fmtDate(d.match_date ?? d.date)}`;
  const current = demos.find((d) => d.id === demoId);

  const remove = async (c: Clip) => {
    try {
      await api.deleteClip(c.id);
      toast(`Deleted ${c.filename}`, "success");
      setConfirming(null);
      load();
    } catch (e) {
      error(e);
    }
  };

  return (
    <>
      <PageHeader
        title="Clips"
        subtitle={
          clips
            ? current
              ? `${inMatch.length} clips from ${matchLabel(current)}`
              : `${clips.length} clips from ${matches.length} match${matches.length === 1 ? "" : "es"}`
            : undefined
        }
      />
      {clips === null ? (
        <div className="flex justify-center py-20">
          <Spinner />
        </div>
      ) : clips.length === 0 ? (
        <Empty title="No clips yet">
          Open an analyzed demo from <Link className="text-accent underline" to="/demos">Demos</Link>, check some
          highlights and press “Cut selected clips”.
        </Empty>
      ) : (
        <>
          <div className="mb-3 flex flex-wrap gap-1.5" role="group" aria-label="Filter by match">
            {[{ demo: null as Demo | null, n: clips.length }, ...matches].map(({ demo, n }) => {
              const active = (demo?.id ?? null) === demoId;
              return (
                <button
                  key={demo?.id ?? "all"}
                  aria-pressed={active}
                  onClick={() => {
                    setPlayer("");
                    setParams(demo ? { demo: String(demo.id) } : {});
                  }}
                  className={cx(
                    "rounded-md border px-3 py-1 text-xs",
                    active ? "border-accent bg-accent/15 text-accent" : "border-line text-muted hover:text-ink",
                  )}
                >
                  {demo ? matchLabel(demo) : "All matches"} <span className="opacity-70">{n}</span>
                </button>
              );
            })}
            {current && (
              <Link to={`/demos/${current.id}`} className="ml-auto self-center text-xs text-muted hover:text-ink">
                Open match →
              </Link>
            )}
          </div>
          <div className="mb-5 flex flex-wrap gap-1.5" role="group" aria-label="Filter by player">
            {[["", inMatch.length] as [string, number], ...players].map(([name, n]) => (
              <button
                key={name || "all"}
                aria-pressed={player === name}
                onClick={() => setPlayer(name)}
                className={cx(
                  "rounded-full border px-3 py-1 text-xs",
                  player === name ? "border-accent bg-accent/15 text-accent" : "border-line text-muted hover:text-ink",
                )}
              >
                {name || "All players"} <span className="opacity-70">{n}</span>
              </button>
            ))}
          </div>
          <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {shown.map((c) => (
              <li key={c.id} className="card overflow-hidden">
                <video
                  className="aspect-video w-full bg-black"
                  src={c.url}
                  controls
                  preload="metadata"
                  playsInline
                />
                <div className="p-3">
                  <div className="flex items-center gap-2">
                    <TypeBadge type={c.type} />
                    <span className="truncate font-medium">{c.player}</span>
                    <span className="ml-auto shrink-0 font-mono text-xs text-muted">
                      R{c.round} · {c.duration_s.toFixed(0)}s
                    </span>
                  </div>
                  <p className="mt-1.5 truncate font-mono text-xs text-muted" title={c.filename}>
                    {c.filename} · {fmtSize(c.size)}
                  </p>
                  <div className="mt-3 flex gap-2">
                    <a className="btn-ghost flex-1 py-1.5 text-xs" href={`${c.url}?download=true`} download={c.filename}>
                      Download
                    </a>
                    {confirming === c.id ? (
                      <>
                        <button className="btn-danger py-1.5 text-xs" onClick={() => remove(c)}>
                          Delete file
                        </button>
                        <button className="btn-ghost py-1.5 text-xs" onClick={() => setConfirming(null)}>
                          Keep
                        </button>
                      </>
                    ) : (
                      <button className="btn-ghost py-1.5 text-xs" onClick={() => setConfirming(c.id)}>
                        Delete
                      </button>
                    )}
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}
