import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, type Clip, type Demo, type Highlight, type Roster } from "../api/client";
import CutPanel from "../components/CutPanel";
import PlayersPanel from "../components/PlayersPanel";
import { Checkbox, Empty, PageHeader, Spinner, Tag, TypeBadge } from "../components/ui";
import { useFeedback } from "../lib/feedback";
import { cx, fmtClock, mapLabel, teamLabel } from "../lib/format";

const TYPES = ["ace", "clutch", "4k", "3k", "2k", "kill"] as const;

export default function MatchPage() {
  const id = Number(useParams().id);
  const { error, track } = useFeedback();
  const [demo, setDemo] = useState<Demo | null>(null);
  const [roster, setRoster] = useState<Roster | null>(null);
  const [notAnalyzed, setNotAnalyzed] = useState(false);
  const [players, setPlayers] = useState<Set<string>>(new Set());
  const [highlights, setHighlights] = useState<Highlight[]>([]);
  const [loadingHl, setLoadingHl] = useState(false);
  const [checked, setChecked] = useState<Set<number>>(new Set());
  const [types, setTypes] = useState<Set<string>>(new Set());
  const [groupByPlayer, setGroupByPlayer] = useState(false);
  const [clipsVersion, setClipsVersion] = useState(0);

  const load = useCallback(async () => {
    try {
      const d = await api.demo(id);
      setDemo(d);
      if (!d.analyzed) {
        setNotAnalyzed(true);
        return;
      }
      const r = await api.players(id);
      setRoster(r);
      setNotAnalyzed(false);
      const me = r.teams.flatMap((t) => t.players).find((p) => p.is_me);
      setPlayers((cur) => (cur.size ? cur : new Set(me ? [me.steamid] : [])));
    } catch (e) {
      error(e);
    }
  }, [id, error]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (!roster) return;
    if (players.size === 0) {
      setHighlights([]);
      return;
    }
    setLoadingHl(true);
    api
      .highlights(id, [...players])
      .then((h) => {
        setHighlights(h);
        // keep only checks that are still visible
        setChecked((cur) => new Set([...cur].filter((x) => h.some((y) => y.id === x))));
      })
      .catch(error)
      .finally(() => setLoadingHl(false));
  }, [id, roster, players, error]);

  const visible = useMemo(
    () => highlights.filter((h) => types.size === 0 || types.has(h.type)),
    [highlights, types],
  );
  const groups = useMemo(() => {
    if (!groupByPlayer) return [{ key: "all", title: null as string | null, items: visible }];
    const by = new Map<string, Highlight[]>();
    for (const h of visible) by.set(h.name, [...(by.get(h.name) ?? []), h]);
    return [...by.entries()].map(([name, items]) => ({ key: name, title: name, items }));
  }, [visible, groupByPlayer]);

  const typeCounts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const h of highlights) c[h.type] = (c[h.type] ?? 0) + 1;
    return c;
  }, [highlights]);

  const visibleIds = visible.map((h) => h.id!).filter(Boolean);
  const allVisibleChecked = visibleIds.length > 0 && visibleIds.every((i) => checked.has(i));
  const teamOf = useMemo(() => {
    const m: Record<string, "A" | "B"> = {};
    roster?.teams.forEach((t) => t.players.forEach((p) => (m[p.steamid] = t.team)));
    return m;
  }, [roster]);

  if (!demo) {
    return (
      <div className="flex justify-center py-20">
        <Spinner />
      </div>
    );
  }

  const analyze = async () => {
    try {
      const [job] = await api.analyze([id]);
      track(job, () => load());
    } catch (e) {
      error(e);
    }
  };

  return (
    <>
      <Link to="/demos" className="mb-3 inline-block text-sm text-muted hover:text-ink">
        ← Demos
      </Link>
      <PageHeader
        title={
          <span className="flex flex-wrap items-baseline gap-x-4">
            {mapLabel(demo.map)}
            {demo.score && (
              <span className="font-mono text-xl">
                <span className="text-team-a">{demo.score.A}</span>
                <span className="text-muted"> : </span>
                <span className="text-team-b">{demo.score.B}</span>
              </span>
            )}
          </span>
        }
        subtitle={
          demo.team_names
            ? `${teamLabel(demo.team_names.A)} vs ${teamLabel(demo.team_names.B)} · ${demo.rounds} rounds · ${demo.highlight_count} highlights`
            : demo.filename
        }
      />

      {notAnalyzed ? (
        <Empty title="This demo hasn't been analyzed yet">
          <button className="btn-primary mt-3" onClick={analyze}>
            Analyze now
          </button>
        </Empty>
      ) : !roster ? (
        <div className="flex justify-center py-20">
          <Spinner />
        </div>
      ) : (
        <div className="flex flex-col gap-6">
          <PlayersPanel roster={roster} selected={players} onChange={setPlayers} />

          <section className="card" aria-label="Highlights">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line p-4 sm:px-5">
              <h2 className="font-semibold">
                Highlights{" "}
                <span className="text-sm font-normal text-muted">
                  · {visible.length} shown{checked.size ? ` · ${checked.size} checked` : ""}
                </span>
              </h2>
              <div className="flex flex-wrap items-center gap-1.5">
                {TYPES.filter((t) => typeCounts[t]).map((t) => {
                  const on = types.has(t);
                  return (
                    <button
                      key={t}
                      aria-pressed={on}
                      onClick={() => {
                        const next = new Set(types);
                        if (on) next.delete(t);
                        else next.add(t);
                        setTypes(next);
                      }}
                      className={cx(
                        "rounded-full border px-2.5 py-1 text-xs",
                        on ? "border-accent bg-accent/15 text-accent" : "border-line text-muted hover:text-ink",
                      )}
                    >
                      {t} <span className="opacity-70">{typeCounts[t]}</span>
                    </button>
                  );
                })}
                <label className="ml-2 flex items-center gap-1.5 text-xs text-muted">
                  <input
                    type="checkbox"
                    className="accent-[var(--color-accent)]"
                    checked={groupByPlayer}
                    onChange={(e) => setGroupByPlayer(e.target.checked)}
                  />
                  Group by player
                </label>
              </div>
            </div>

            {players.size === 0 ? (
              <p className="p-8 text-center text-sm text-muted">Select one or more players above to see their highlights.</p>
            ) : loadingHl && highlights.length === 0 ? (
              <div className="flex justify-center p-10">
                <Spinner />
              </div>
            ) : visible.length === 0 ? (
              <p className="p-8 text-center text-sm text-muted">No highlights for this selection.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[720px] text-sm">
                  <thead>
                    <tr className="text-left text-xs uppercase tracking-wide text-muted">
                      <th className="w-10 px-4 py-2.5 sm:px-5">
                        <Checkbox
                          label="Check all shown highlights"
                          checked={allVisibleChecked}
                          indeterminate={!allVisibleChecked && visibleIds.some((i) => checked.has(i))}
                          onChange={(v) => {
                            const next = new Set(checked);
                            visibleIds.forEach((i) => (v ? next.add(i) : next.delete(i)));
                            setChecked(next);
                          }}
                        />
                      </th>
                      <th className="px-2 py-2.5 font-medium">Player</th>
                      <th className="px-2 py-2.5 font-medium">Type</th>
                      <th className="px-2 py-2.5 font-medium">What happened</th>
                      <th className="px-2 py-2.5 text-right font-medium">Round</th>
                      <th className="px-2 py-2.5 text-right font-medium">At</th>
                      <th className="px-2 py-2.5 text-right font-medium">Length</th>
                      <th className="px-4 py-2.5 text-right font-medium sm:px-5">Score</th>
                    </tr>
                  </thead>
                  {groups.map((g) => (
                    <tbody key={g.key}>
                      {g.title && (
                        <tr>
                          <td colSpan={8} className="bg-panel-2/60 px-5 py-2 text-xs font-semibold text-muted">
                            {g.title} · {g.items.length}
                          </td>
                        </tr>
                      )}
                      {g.items.map((h) => {
                        const on = checked.has(h.id!);
                        return (
                          <tr
                            key={h.id}
                            onClick={() => {
                              const next = new Set(checked);
                              if (on) next.delete(h.id!);
                              else next.add(h.id!);
                              setChecked(next);
                            }}
                            className={cx(
                              "cursor-pointer border-t border-line/60",
                              on ? "bg-accent/6" : "hover:bg-panel-2/50",
                            )}
                          >
                            <td className="px-4 py-2.5 sm:px-5" onClick={(e) => e.stopPropagation()}>
                              <Checkbox
                                label={`Check ${h.name} round ${h.round} ${h.type}`}
                                checked={on}
                                onChange={(v) => {
                                  const next = new Set(checked);
                                  if (v) next.add(h.id!);
                                  else next.delete(h.id!);
                                  setChecked(next);
                                }}
                              />
                            </td>
                            <td
                              className={cx(
                                "px-2 py-2.5 font-medium whitespace-nowrap",
                                teamOf[h.steamid] === "A" ? "text-team-a" : "text-team-b",
                              )}
                            >
                              {h.name}
                            </td>
                            <td className="px-2 py-2.5">
                              <TypeBadge type={h.type} label={h.type === "clutch" ? h.tags?.[0] : undefined} />
                            </td>
                            <td className="px-2 py-2.5">
                              <div>{h.description}</div>
                              <div className="mt-1 flex flex-wrap gap-1">
                                {h.tags?.map((t) => <Tag key={t} tag={t} />)}
                              </div>
                            </td>
                            <td className="px-2 py-2.5 text-right font-mono">{h.round}</td>
                            <td className="px-2 py-2.5 text-right font-mono text-muted">{fmtClock(h.start_s)}</td>
                            <td className="px-2 py-2.5 text-right font-mono text-muted">{h.duration_s.toFixed(0)}s</td>
                            <td className="px-4 py-2.5 text-right font-mono sm:px-5">{h.score.toFixed(1)}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  ))}
                </table>
              </div>
            )}
          </section>

          <CutPanel
            demo={demo}
            highlightIds={[...checked]}
            onCut={() => {
              api.demo(id).then(setDemo).catch(error);
              setClipsVersion((v) => v + 1);
            }}
          />

          <MatchClips demoId={id} version={clipsVersion} />
        </div>
      )}
    </>
  );
}

/** The clips made from this demo (only this match's, not the whole gallery). */
function MatchClips({ demoId, version }: { demoId: number; version: number }) {
  const { error } = useFeedback();
  const [clips, setClips] = useState<Clip[] | null>(null);

  useEffect(() => {
    api
      .clips()
      .then((all) => setClips(all.filter((c) => c.demo_id === demoId)))
      .catch(error);
  }, [demoId, version, error]);

  return (
    <section className="card p-4 sm:p-5" aria-label="Clips from this match">
      <div className="mb-4 flex items-center justify-between gap-3">
        <h2 className="font-semibold">
          Clips from this match <span className="font-normal text-muted">· {clips?.length ?? "…"}</span>
        </h2>
        {!!clips?.length && (
          <Link to={`/clips?demo=${demoId}`} className="text-sm text-muted hover:text-ink">
            Open in Clips →
          </Link>
        )}
      </div>
      {clips === null ? (
        <Spinner />
      ) : clips.length === 0 ? (
        <p className="text-sm text-muted">No clips yet. Select highlights above and render them.</p>
      ) : (
        <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {clips.map((c) => (
            <li key={c.id} className="overflow-hidden rounded-lg border border-line">
              <video className="aspect-video w-full bg-black" src={c.url} controls preload="metadata" playsInline />
              <div className="flex items-center gap-2 p-2.5 text-sm">
                <TypeBadge type={c.type} />
                <span className="truncate font-medium">{c.player}</span>
                <span className="ml-auto shrink-0 font-mono text-xs text-muted">
                  R{c.round} · {c.duration_s.toFixed(0)}s
                </span>
                <a className="text-xs text-muted hover:text-ink" href={`${c.url}?download=true`} download={c.filename}>
                  ↓
                </a>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}