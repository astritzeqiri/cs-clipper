import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type Demo } from "../api/client";
import { Checkbox, Empty, PageHeader, Spinner } from "../components/ui";
import { useFeedback } from "../lib/feedback";
import { cx, fmtDate, fmtSize, mapLabel, teamLabel } from "../lib/format";

export default function DemosPage() {
  const { error, track, toast } = useFeedback();
  const [demos, setDemos] = useState<Demo[] | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [scanning, setScanning] = useState(false);

  const load = useCallback(() => api.demos().then(setDemos).catch(error), [error]);
  useEffect(() => {
    load();
  }, [load]);

  const rescan = async () => {
    setScanning(true);
    try {
      const found = await api.scan();
      toast(`Found ${found.length} demo${found.length === 1 ? "" : "s"}`, "success");
      await load();
    } catch (e) {
      error(e);
    } finally {
      setScanning(false);
    }
  };

  const analyzeSelected = async () => {
    try {
      const jobs = await api.analyze([...selected]);
      jobs.forEach((j) => track(j, () => load()));
      setSelected(new Set());
    } catch (e) {
      error(e);
    }
  };

  const valid = (demos ?? []).filter((d) => d.id > 0);
  const allChecked = valid.length > 0 && valid.every((d) => selected.has(d.id));

  return (
    <>
      <PageHeader
        title="Demos"
        subtitle="Demos found in your demos folder. Analyze a demo once; everything after that comes from the cache."
        actions={
          <>
            <button className="btn-ghost" onClick={rescan} disabled={scanning}>
              {scanning && <Spinner />} Rescan folder
            </button>
            <button className="btn-primary" onClick={analyzeSelected} disabled={selected.size === 0}>
              Analyze selected{selected.size ? ` (${selected.size})` : ""}
            </button>
          </>
        }
      />

      {demos === null ? (
        <div className="flex justify-center py-20">
          <Spinner />
        </div>
      ) : demos.length === 0 ? (
        <Empty title="No demos yet">
          Set your demos folder in <Link className="text-accent underline" to="/settings">Settings</Link>, drop
          FACEIT <code>.dem</code> or <code>.dem.zst</code> files in it, then press Rescan.
        </Empty>
      ) : (
        <div className="card overflow-x-auto">
          <table className="w-full min-w-[760px] text-sm">
            <thead>
              <tr className="border-b border-line text-left text-xs uppercase tracking-wide text-muted">
                <th className="w-10 px-4 py-3">
                  <Checkbox
                    label="Select all demos"
                    checked={allChecked}
                    indeterminate={!allChecked && selected.size > 0}
                    onChange={(v) => setSelected(v ? new Set(valid.map((d) => d.id)) : new Set())}
                  />
                </th>
                <th className="px-2 py-3 font-medium">Match</th>
                <th className="px-2 py-3 font-medium">Score</th>
                <th className="px-2 py-3 font-medium">Top fraggers</th>
                <th className="px-2 py-3 font-medium">Size</th>
                <th className="px-4 py-3 font-medium">Status</th>
              </tr>
            </thead>
            <tbody>
              {demos.map((d) => (
                <tr key={d.id || d.path} className="border-b border-line/60 last:border-0 hover:bg-panel-2/50">
                  <td className="px-4 py-3">
                    {d.id > 0 && (
                      <Checkbox
                        label={`Select ${d.filename}`}
                        checked={selected.has(d.id)}
                        onChange={(v) => {
                          const next = new Set(selected);
                          if (v) next.add(d.id);
                          else next.delete(d.id);
                          setSelected(next);
                        }}
                      />
                    )}
                  </td>
                  <td className="px-2 py-3">
                    <div className="font-medium">
                      {d.analyzed ? (
                        <Link to={`/demos/${d.id}`} className="hover:text-accent">
                          {mapLabel(d.map)}
                        </Link>
                      ) : (
                        mapLabel(d.map)
                      )}
                    </div>
                    <div className="max-w-72 truncate text-xs text-muted" title={d.filename}>
                      {fmtDate(d.date)} · {d.filename}
                    </div>
                  </td>
                  <td className="px-2 py-3 whitespace-nowrap">
                    {d.score ? (
                      <span className="font-mono">
                        <span className="text-team-a">{d.score.A}</span>
                        <span className="text-muted"> : </span>
                        <span className="text-team-b">{d.score.B}</span>
                      </span>
                    ) : (
                      <span className="text-muted">—</span>
                    )}
                    {d.team_names && (
                      <div className="text-xs text-muted">
                        {teamLabel(d.team_names.A)} vs {teamLabel(d.team_names.B)}
                      </div>
                    )}
                  </td>
                  <td className="px-2 py-3">
                    {d.top_fraggers?.length ? (
                      <ol className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
                        {d.top_fraggers.map((f) => (
                          <li key={f.name}>
                            <span className="text-ink">{f.name}</span> <span className="text-muted">{f.kills}</span>
                          </li>
                        ))}
                      </ol>
                    ) : (
                      <span className="text-muted">—</span>
                    )}
                  </td>
                  <td className="px-2 py-3 whitespace-nowrap text-muted">{fmtSize(d.size)}</td>
                  <td className="px-4 py-3">
                    {d.error ? (
                      <span className="text-xs text-bad" title={d.error}>
                        Error
                      </span>
                    ) : d.analyzed ? (
                      <Link
                        to={`/demos/${d.id}`}
                        className={cx("inline-flex items-center gap-1.5 text-xs text-ok hover:underline")}
                      >
                        ● Analyzed · {d.highlight_count} highlights →
                      </Link>
                    ) : (
                      <span className="text-xs text-muted">New</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
