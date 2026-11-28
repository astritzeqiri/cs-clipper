import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api, type Clip } from "../api/client";
import { Empty, PageHeader, Spinner, TypeBadge } from "../components/ui";
import { useFeedback } from "../lib/feedback";
import { cx, fmtSize } from "../lib/format";

export default function ClipsPage() {
  const { error, toast } = useFeedback();
  const [clips, setClips] = useState<Clip[] | null>(null);
  const [player, setPlayer] = useState<string>("");
  const [confirming, setConfirming] = useState<number | null>(null);

  const load = useCallback(() => api.clips().then(setClips).catch(error), [error]);
  useEffect(() => {
    load();
  }, [load]);

  const players = useMemo(() => {
    const c: Record<string, number> = {};
    for (const x of clips ?? []) c[x.player] = (c[x.player] ?? 0) + 1;
    return Object.entries(c).sort((a, b) => b[1] - a[1]);
  }, [clips]);

  const shown = (clips ?? []).filter((c) => !player || c.player === player);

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
      <PageHeader title="Clips" subtitle={clips ? `${clips.length} clips in your output folder` : undefined} />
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
          <div className="mb-5 flex flex-wrap gap-1.5" role="group" aria-label="Filter by player">
            {[["", clips.length] as [string, number], ...players].map(([name, n]) => (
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
