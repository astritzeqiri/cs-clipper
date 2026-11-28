import { useEffect, useRef, useState } from "react";
import { api, type Settings } from "../api/client";
import { PageHeader, Spinner } from "../components/ui";
import { useFeedback } from "../lib/feedback";

const PATHS = [
  { key: "demos_dir", label: "Demos folder", write: true, hint: "Where FACEIT .dem / .dem.zst files live (searched recursively)." },
  { key: "recordings_dir", label: "Recordings folder", write: false, hint: "Your OBS recordings (and generated placeholders)." },
  { key: "output_dir", label: "Output folder", write: true, hint: "Where cut clips are saved." },
] as const;

const WEIGHT_LABELS: Record<string, string> = {
  kill: "Single kill",
  "2k": "2k",
  "3k": "3k",
  "4k": "4k",
  ace: "Ace",
  clutch_per_enemy: "Clutch, per enemy",
  opening_kill: "Opening kill",
  awp_kill: "AWP kill",
  headshot_streak: "Headshot streak",
  noscope: "No-scope",
  wallbang: "Wallbang",
  through_smoke: "Through smoke",
};

type PathState = { value: string; status: "idle" | "checking" | "ok" | "error"; error?: string | null };

function PathField({
  label,
  hint,
  write,
  state,
  onChange,
}: {
  label: string;
  hint: string;
  write: boolean;
  state: PathState;
  onChange: (s: PathState) => void;
}) {
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const id = label.toLowerCase().replace(/\s/g, "-");

  const update = (value: string) => {
    onChange({ value, status: value ? "checking" : "idle" });
    clearTimeout(timer.current);
    if (!value) return;
    timer.current = setTimeout(async () => {
      try {
        const r = await api.checkPath(value, write);
        onChange({ value, status: r.ok ? "ok" : "error", error: r.error });
      } catch {
        onChange({ value, status: "error", error: "Could not check this path." });
      }
    }, 350);
  };

  return (
    <div>
      <label className="label" htmlFor={id}>
        {label}
      </label>
      <div className="relative">
        <input
          id={id}
          className="input pr-9 font-mono text-xs"
          placeholder="/Users/you/…"
          value={state.value}
          onChange={(e) => update(e.target.value)}
          aria-invalid={state.status === "error"}
          aria-describedby={`${id}-msg`}
        />
        <span className="absolute top-1/2 right-3 -translate-y-1/2 text-sm" aria-hidden>
          {state.status === "checking" ? <Spinner /> : state.status === "ok" ? <span className="text-ok">✓</span> : state.status === "error" ? <span className="text-bad">✕</span> : null}
        </span>
      </div>
      <p id={`${id}-msg`} className={`mt-1.5 text-xs ${state.status === "error" ? "text-bad" : "text-muted"}`}>
        {state.status === "error" ? state.error : hint}
      </p>
    </div>
  );
}

export default function SettingsPage() {
  const { error, toast } = useFeedback();
  const [s, setS] = useState<Settings | null>(null);
  const [paths, setPaths] = useState<Record<string, PathState>>({});
  const [form, setForm] = useState({ faceit_username: "", my_steam_id: "", pad_before: "", pad_after: "", merge_gap: "" });
  const [weights, setWeights] = useState<Record<string, string>>({});
  const [apiKey, setApiKey] = useState("");
  const [dlToken, setDlToken] = useState("");
  const [saving, setSaving] = useState(false);

  const fill = (x: Settings) => {
    setS(x);
    setPaths(
      Object.fromEntries(
        PATHS.map((p) => {
          const value = x[p.key];
          const err = x.path_errors[p.key];
          return [p.key, { value, status: !value ? "idle" : err ? "error" : "ok", error: err }];
        }),
      ),
    );
    setForm({
      faceit_username: x.faceit_username,
      my_steam_id: x.my_steam_id,
      pad_before: String(x.pad_before),
      pad_after: String(x.pad_after),
      merge_gap: String(x.merge_gap),
    });
    setWeights(Object.fromEntries(Object.entries(x.weights).map(([k, v]) => [k, String(v)])));
    setApiKey("");
    setDlToken("");
  };

  useEffect(() => {
    api.settings().then(fill).catch(error);
  }, [error]);

  const save = async () => {
    setSaving(true);
    try {
      const next = await api.saveSettings({
        ...Object.fromEntries(PATHS.map((p) => [p.key, paths[p.key]?.value ?? ""])),
        faceit_username: form.faceit_username,
        my_steam_id: form.my_steam_id,
        pad_before: Number(form.pad_before),
        pad_after: Number(form.pad_after),
        merge_gap: Number(form.merge_gap),
        weights: Object.fromEntries(Object.entries(weights).map(([k, v]) => [k, Number(v)])),
        ...(apiKey ? { faceit_api_key: apiKey } : {}),
        ...(dlToken ? { faceit_download_token: dlToken } : {}),
      });
      fill(next);
      toast("Settings saved. Re-analyze demos to apply new weights or padding.", "success");
    } catch (e) {
      error(e);
    } finally {
      setSaving(false);
    }
  };

  if (!s) {
    return (
      <div className="flex justify-center py-20">
        <Spinner />
      </div>
    );
  }

  const blocked = Object.values(paths).some((p) => p.status === "error" || p.status === "checking");
  const field = (key: keyof typeof form, label: string, props: React.InputHTMLAttributes<HTMLInputElement> = {}) => (
    <div>
      <label className="label" htmlFor={key}>
        {label}
      </label>
      <input
        id={key}
        className="input"
        value={form[key]}
        onChange={(e) => setForm({ ...form, [key]: e.target.value })}
        {...props}
      />
    </div>
  );

  return (
    <>
      <PageHeader
        title="Settings"
        subtitle="Absolute paths only: the browser can't read your disk, so the local server reads these folders for you."
        actions={
          <button className="btn-primary" onClick={save} disabled={saving || blocked}>
            {saving && <Spinner />} Save settings
          </button>
        }
      />
      <div className="grid gap-6 lg:grid-cols-2">
        <section className="card flex flex-col gap-5 p-5">
          <h2 className="font-semibold">Folders</h2>
          {PATHS.map((p) => (
            <PathField
              key={p.key}
              label={p.label}
              hint={p.hint}
              write={p.write}
              state={paths[p.key] ?? { value: "", status: "idle" }}
              onChange={(st) => setPaths((cur) => ({ ...cur, [p.key]: st }))}
            />
          ))}
        </section>

        <section className="card flex flex-col gap-5 p-5">
          <h2 className="font-semibold">You & FACEIT</h2>
          {field("my_steam_id", "My SteamID64", { inputMode: "numeric", placeholder: "7656119…", className: "input font-mono" })}
          {field("faceit_username", "FACEIT nickname")}
          <div>
            <label className="label" htmlFor="api-key">
              FACEIT API key
            </label>
            <input
              id="api-key"
              type="password"
              className="input font-mono"
              autoComplete="off"
              placeholder={s.has_api_key ? "Saved. Type to replace" : "Server-side key from developers.faceit.com"}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
            />
            <p className="mt-1.5 text-xs text-muted">Stored in .env on this machine, never sent back to the browser.</p>
          </div>
          <div>
            <label className="label" htmlFor="dl-token">
              Downloads API token <span className="normal-case tracking-normal">(optional)</span>
            </label>
            <input
              id="dl-token"
              type="password"
              className="input font-mono"
              autoComplete="off"
              placeholder={s.has_download_token ? "Saved. Type to replace" : "Only needed to download demos automatically"}
              value={dlToken}
              onChange={(e) => setDlToken(e.target.value)}
            />
            <p className="mt-1.5 text-xs text-muted">
              Separate FACEIT approval (fce.gg/downloads-api-application). Without it, save demos by hand.
            </p>
          </div>
        </section>

        <section className="card p-5">
          <h2 className="mb-4 font-semibold">Clip timing</h2>
          <div className="grid grid-cols-3 gap-4">
            {field("pad_before", "Before kill (s)", { inputMode: "decimal" })}
            {field("pad_after", "After kill (s)", { inputMode: "decimal" })}
            {field("merge_gap", "Merge gap (s)", { inputMode: "decimal" })}
          </div>
          <p className="mt-3 text-xs text-muted">
            Each kill gets a window; windows closer than the merge gap are joined into one segment.
          </p>
        </section>

        <section className="card p-5">
          <h2 className="mb-4 font-semibold">Highlight scoring</h2>
          <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3">
            {Object.keys(weights).map((k) => (
              <div key={k}>
                <label className="label normal-case tracking-normal" htmlFor={`w-${k}`}>
                  {WEIGHT_LABELS[k] ?? k}
                </label>
                <input
                  id={`w-${k}`}
                  className="input font-mono"
                  inputMode="decimal"
                  value={weights[k]}
                  onChange={(e) => setWeights({ ...weights, [k]: e.target.value })}
                />
              </div>
            ))}
          </div>
          <p className="mt-3 text-xs text-muted">The same weights apply to every player.</p>
        </section>
      </div>
    </>
  );
}
