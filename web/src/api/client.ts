/** Typed API client. All types come from the generated OpenAPI schema (`npm run types`). */
import type { components } from "./schema";

type S = components["schemas"];
export type Settings = S["SettingsOut"];
export type SettingsIn = S["SettingsIn"];
export type Demo = S["DemoOut"];
export type Roster = S["RosterOut"];
export type Team = S["TeamOut"];
export type Player = S["PlayerOut"];
export type Highlight = S["Highlight"];
export type Job = S["Job"];
export type Clip = S["ClipOut"];
export type Recording = S["Recording"];
export type PathCheck = S["PathCheck"];
export type CutIn = S["CutIn"];
export type RenderIn = S["RenderIn"];
export type RenderStatus = S["RenderStatus"];

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    public detail: unknown,
  ) {
    super(message);
  }
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (res.status === 204) return undefined as T;
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = data?.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail.map((d: { msg?: string }) => d.msg).join("; ")
          : detail?.path_errors
            ? Object.entries(detail.path_errors as Record<string, string>)
                .map(([k, v]) => `${k}: ${v}`)
                .join("; ")
            : `Request failed (${res.status})`;
    throw new ApiError(message, res.status, detail);
  }
  return data as T;
}

const q = (params: Record<string, string | boolean | undefined>) => {
  const s = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") s.set(k, String(v));
  const str = s.toString();
  return str ? `?${str}` : "";
};

export const api = {
  settings: () => request<Settings>("GET", "/api/settings"),
  saveSettings: (body: SettingsIn) => request<Settings>("PUT", "/api/settings", body),
  checkPath: (path: string, write: boolean) => request<PathCheck>("GET", `/api/paths/check${q({ path, write })}`),

  demos: () => request<Demo[]>("GET", "/api/demos"),
  scan: () => request<Demo[]>("POST", "/api/demos/scan"),
  demo: (id: number) => request<Demo>("GET", `/api/demos/${id}`),
  players: (id: number) => request<Roster>("GET", `/api/demos/${id}/players`),
  analyze: (demo_ids: number[], force = false) => request<Job[]>("POST", "/api/demos/analyze", { demo_ids, force }),
  placeholder: (id: number) => request<Job>("POST", `/api/demos/${id}/placeholder`),
  highlights: (id: number, steamids: string[]) =>
    request<Highlight[]>("GET", `/api/matches/${id}/highlights${q({ players: steamids.join(",") })}`),

  recordings: () => request<Recording[]>("GET", "/api/recordings"),
  cut: (body: CutIn) => request<Job>("POST", "/api/clips/cut", body),
  renderStatus: () => request<RenderStatus>("GET", "/api/render/status"),
  render: (body: RenderIn) => request<Job>("POST", "/api/clips/render", body),
  clips: () => request<Clip[]>("GET", "/api/clips"),
  deleteClip: (id: number) => request<void>("DELETE", `/api/clips/${id}`),

  job: (id: string) => request<Job>("GET", `/api/jobs/${id}`),
};

export type FaceitMatch = S["FaceitMatchOut"];
export type DemoUpload = S["DemoUploadOut"];

/** Upload a demo file for a FACEIT match (XHR so we get upload progress for big files). */
function uploadDemo(
  file: File,
  opts: { match?: string; replace?: boolean; onProgress?: (fraction: number) => void },
): Promise<DemoUpload> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/faceit/demos/upload${q({ match: opts.match, filename: file.name, replace: opts.replace || undefined })}`);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = (e) => e.lengthComputable && opts.onProgress?.(e.loaded / e.total);
    xhr.onerror = () => reject(new ApiError("Upload failed (network error)", 0, null));
    xhr.onload = () => {
      let data: { detail?: unknown } | null = null;
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* not JSON */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data as DemoUpload);
      else {
        const detail = data?.detail;
        reject(new ApiError(typeof detail === "string" ? detail : `Upload failed (${xhr.status})`, xhr.status, detail));
      }
    };
    xhr.send(file);
  });
}

export const faceit = {
  matches: () => request<FaceitMatch[]>("GET", "/api/faceit/matches"),
  sync: (body: S["SyncIn"]) => request<Job>("POST", "/api/faceit/sync", body),
  uploadDemo,
};
