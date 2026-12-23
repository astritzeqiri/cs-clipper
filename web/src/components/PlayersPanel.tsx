import type { Roster, Team } from "../api/client";
import { cx, teamLabel } from "../lib/format";

type Props = {
  roster: Roster;
  selected: Set<string>;
  onChange: (next: Set<string>) => void;
};

/** Two team columns of selectable player cards, plus bulk selection buttons. */
export default function PlayersPanel({ roster, selected, onChange }: Props) {
  const all = roster.teams.flatMap((t) => t.players);
  const me = all.find((p) => p.is_me);
  const myTeam = me ? roster.teams.find((t) => t.players.some((p) => p.is_me)) : undefined;

  const toggle = (sid: string) => {
    const next = new Set(selected);
    if (next.has(sid)) next.delete(sid);
    else next.add(sid);
    onChange(next);
  };

  return (
    <section className="card p-4 sm:p-5" aria-label="Players">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">
          Players <span className="text-sm font-normal text-muted">· {selected.size} selected</span>
        </h2>
        <div className="flex flex-wrap gap-2">
          <button className="btn-ghost py-1.5 text-xs" onClick={() => onChange(new Set(all.map((p) => p.steamid)))}>
            Select all
          </button>
          <button className="btn-ghost py-1.5 text-xs" onClick={() => onChange(new Set())}>
            Clear
          </button>
          <button
            className="btn-ghost py-1.5 text-xs"
            disabled={!myTeam}
            title={myTeam ? undefined : "Set your Steam ID in Settings"}
            onClick={() => myTeam && onChange(new Set(myTeam.players.map((p) => p.steamid)))}
          >
            Select my team
          </button>
        </div>
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        {roster.teams.map((t) => (
          <TeamColumn key={t.team} team={t} selected={selected} onToggle={toggle} />
        ))}
      </div>
    </section>
  );
}

function TeamColumn({ team, selected, onToggle }: { team: Team; selected: Set<string>; onToggle: (s: string) => void }) {
  const color = team.team === "A" ? "text-team-a" : "text-team-b";
  const ring = team.team === "A" ? "border-team-a/70 bg-team-a/8" : "border-team-b/70 bg-team-b/8";
  return (
    <div>
      <div className="mb-2 flex items-baseline justify-between">
        <h3 className={cx("text-sm font-semibold", color)}>
          {teamLabel(team.name, `Team ${team.team}`)}
          <span className="ml-2 text-xs font-normal text-muted">{team.team === "A" ? "started CT" : "started T"}</span>
        </h3>
        <span className={cx("font-mono text-lg font-semibold", color)}>{team.score}</span>
      </div>
      <ul className="flex flex-col gap-2">
        {team.players.map((p) => {
          const on = selected.has(p.steamid);
          return (
            <li key={p.steamid}>
              <button
                type="button"
                aria-pressed={on}
                onClick={() => onToggle(p.steamid)}
                className={cx(
                  "flex w-full items-center gap-3 rounded-lg border px-3 py-2.5 text-left transition-colors",
                  on ? ring : "border-line bg-panel-2/60 hover:border-muted/40",
                )}
              >
                <span
                  aria-hidden
                  className={cx(
                    "grid size-4 shrink-0 place-items-center rounded border text-[10px]",
                    on ? "border-transparent bg-accent text-accent-ink" : "border-muted/50",
                  )}
                >
                  {on ? "✓" : ""}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-2">
                    <span className="truncate font-medium">{p.name}</span>
                    {p.is_me && (
                      <span className="rounded bg-accent/15 px-1.5 text-[10px] font-semibold uppercase text-accent">
                        you
                      </span>
                    )}
                    {p.is_bot && <span className="text-[10px] uppercase text-muted">bot</span>}
                  </span>
                  <span className="mt-0.5 block font-mono text-xs text-muted">
                    {p.kills}/{p.deaths}/{p.assists} · ADR {p.adr.toFixed(0)} · HS {p.hs_pct.toFixed(0)}%
                  </span>
                </span>
                <span
                  className={cx(
                    "shrink-0 rounded-full px-2 py-0.5 text-xs font-semibold",
                    p.highlight_count ? "bg-accent/15 text-accent" : "bg-line text-muted",
                  )}
                  title="Highlights"
                >
                  {p.highlight_count}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
