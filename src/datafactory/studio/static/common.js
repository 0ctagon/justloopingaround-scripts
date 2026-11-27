// Small helpers shared by the studio pages.

/** Create an element: h("input", {value: "x", oninput: f}, ...children). */
export function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "value") el.value = v;
    else if (k === "checked") el.checked = true;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}

/** Replace an element's children; like h(), skips null and false (replaceChildren would show "null"). */
export function fill(el, ...kids) {
  el.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));
}

export const $ = (sel) => document.querySelector(sel);

export async function getJSON(url) {
  const r = await fetch(url);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `${url}: HTTP ${r.status}`);
  return data;
}

export const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);

/** The text without stray spaces (like model.tidy). */
export const tidy = (s) => s.trim().replace(/\s+/g, " ");

/** "1h02m10s", "5m03s", "45s", "45", "1:02:10", "5:03" -> seconds, or null. */
export function parseTime(v) {
  v = String(v).trim();
  if (/^\d+$/.test(v)) return +v;
  let m = v.match(/^(?:(\d+):)?(\d{1,2}):(\d{2})$/);
  if (m) return (+m[1] || 0) * 3600 + +m[2] * 60 + +m[3];
  m = v.match(/^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$/);
  if (m && (m[1] || m[2] || m[3])) return (+m[1] || 0) * 3600 + (+m[2] || 0) * 60 + (+m[3] || 0);
  return null;
}

/** Seconds -> "1h02m10s" / "5m03s" (model.format_time). */
export function formatTime(s) {
  const pad = (n) => String(n).padStart(2, "0");
  const hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
  return hh ? `${hh}h${pad(mm)}m${pad(ss)}s` : `${mm}m${pad(ss)}s`;
}

/** A typed start in the canonical form; text that isn't a time is left for validation to report. */
export function normalizeStart(v) {
  const s = parseTime(v);
  return s == null ? tidy(v) : formatTime(s);
}

/** A typed length as MM'SS ("9'40", "9:40" -> "09'40"); anything else is left as typed. */
export function normalizeLength(v) {
  const m = tidy(v).match(/^(\d{1,3})['’:](\d{2})$/);
  return m && +m[2] < 60 ? `${m[1].padStart(2, "0")}'${m[2]}` : tidy(v);
}

const NAMES = {
  rank_true: "rank button", length_true: "real length", tempo_true: "tempo button", urls: "URLs", "file name": "file name",
};

/** A field path from validation ("comment.en", "links.0.url") as words ("EN comment", "link 1 URL"). */
export function fieldLabel(f) {
  const p = f.split(".");
  let base = NAMES[p[0]] || p[0] || "song";
  if (p[0] === "links" && p.length > 1) base = `link ${+p[1] + 1}${p[2] === "url" ? " URL" : p[2] === "text" ? " text" : ""}`;
  if (p[0] === "urls" && p.length > 1) base = `part ${+p[1] + 1} URL`;
  const last = p[p.length - 1];
  return last === "fr" || last === "en" ? `${last.toUpperCase()} ${base}` : base;
}

/** Seconds -> "1:02:10" (the player clock). */
export function clock(s) {
  s = Math.max(0, Math.floor(s));
  const pad = (n) => String(n).padStart(2, "0");
  return `${Math.floor(s / 3600)}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
}

/** A standard length "09'40" (or "9'40") -> seconds, or null (model.parse_length). */
export function parseLength(v) {
  const m = typeof v === "string" ? v.match(/^(\d{1,3})'([0-5]\d)$/) : null;
  return m ? +m[1] * 60 + +m[2] : null;
}

/** A song length from its start and end, rounded to 10 s like timer.py: a last digit of
 * 0–5 rounds down, 6–9 up. Seconds -> "09'40". */
export function roundedLength(seconds) {
  const r = seconds % 10;
  const s = seconds - r + (r > 5 ? 10 : 0);
  return `${String(Math.floor(s / 60)).padStart(2, "0")}'${String(s % 60).padStart(2, "0")}`;
}

const YT_HOSTS = new Set(["youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"]);
const TW_HOSTS = new Set(["twitch.tv", "www.twitch.tv", "m.twitch.tv"]);

/** A YouTube or Twitch video URL -> {platform, id}, or null (model.parse_video_url). */
export function parseVideo(url) {
  let u;
  try {
    u = new URL(String(url).trim());
  } catch {
    return null;
  }
  if (u.protocol !== "http:" && u.protocol !== "https:") return null;
  const host = u.host.toLowerCase();
  const path = u.pathname.split("/").filter(Boolean);
  const v = u.searchParams.get("v");
  let video = null;
  if (host === "youtu.be" && path.length === 1) video = { platform: "youtube", id: path[0] };
  else if (YT_HOSTS.has(host) && path.length === 1 && path[0] === "watch" && v) video = { platform: "youtube", id: v };
  else if (YT_HOSTS.has(host) && path.length === 2 && ["live", "shorts", "embed"].includes(path[0])) video = { platform: "youtube", id: path[1] };
  else if (TW_HOSTS.has(host) && path.length === 2 && path[0] === "videos" && /^\d+$/.test(path[1])) video = { platform: "twitch", id: path[1] };
  if (video?.platform === "youtube" && !/^[A-Za-z0-9_-]{11}$/.test(video.id)) return null;
  return video;
}

/** The URL of a moment in a video, as links have it (model.timed_url). */
export function timedUrl(platform, id, seconds) {
  if (platform === "youtube") return `https://youtu.be/${id}?t=${seconds}`;
  const hh = Math.floor(seconds / 3600), mm = Math.floor((seconds % 3600) / 60), ss = seconds % 60;
  return `https://www.twitch.tv/videos/${id}?t=${hh}h${mm}m${ss}s`;
}
