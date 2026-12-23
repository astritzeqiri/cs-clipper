export const fmtSize = (bytes: number) => {
  const units = ["B", "KB", "MB", "GB"];
  let n = bytes;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i++;
  }
  return `${n.toFixed(n < 10 && i > 0 ? 1 : 0)} ${units[i]}`;
};

export const fmtDate = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

/** seconds -> m:ss */
export const fmtClock = (s: number) => {
  const m = Math.floor(s / 60);
  return `${m}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
};

export const mapLabel = (map?: string | null) =>
  map ? map.replace(/^de_/, "").replace(/^\w/, (c) => c.toUpperCase()) : "Unknown map";

export const teamLabel = (name?: string | null, fallback = "Team") => (name ?? fallback).replace(/^team_/, "");

export const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(" ");
