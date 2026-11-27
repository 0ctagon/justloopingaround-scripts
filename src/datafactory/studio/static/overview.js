// The overview: the action buttons (the datafactory commands, with their output in
// a log panel), counts and estimates, then three tabs: the backlog (add a stream, skip, Start),
// the drafts in progress, and the ranked streams (search, sort).

import { $, h, fill, getJSON, clock, parseVideo } from "/common.js";

const TABS = ["backlog", "drafts", "ranked"];
const TAB_KEY = "studio.tab"; // the last tab, kept in this browser
const CHECK_DELAY = 500; // ms after the last key before a URL is checked with yt-dlp

let o; // /api/overview
let tab = TABS.includes(location.hash.slice(1)) ? location.hash.slice(1) : localStorage.getItem(TAB_KEY) || "backlog";
let query = "";
let sortBy = "date";

const link = (s) => h("a", { href: `/stream/${encodeURIComponent(s.id)}` }, s.title || s.id);
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** Seconds -> "1h23m", under an hour "23m45s" (build.hours, as datafactory build prints it). */
function hours(seconds) {
  const s = Math.round(seconds), m = Math.floor((s % 3600) / 60), pad = (n) => String(n).padStart(2, "0");
  return s >= 3600 ? `${Math.floor(s / 3600)}h${pad(m)}m` : `${m}m${pad(s % 60)}s`;
}

/** "2026-11-27T10:00:00" -> "3 h ago". */
function ago(iso) {
  const min = Math.round((Date.now() - new Date(iso)) / 60000);
  if (min < 1) return "just now";
  if (min < 60) return `${min} min ago`;
  if (min < 48 * 60) return `${Math.round(min / 60)} h ago`;
  return `${Math.round(min / 1440)} days ago`;
}

function daysAgo(day) {
  const d = Math.round((new Date(new Date().toDateString()) - new Date(`${day}T00:00`)) / 86400000);
  return d === 0 ? "today" : d === 1 ? "yesterday" : `${d} days ago`;
}

let toastTimer = 0;
function toast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 6000);
}

/** POST JSON; resolves to the answer, throws with the server's message. */
async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${r.status}`);
  return data;
}

async function load() {
  try {
    o = await getJSON("/api/overview");
  } catch (e) {
    fill($("#tab"), h("p", { class: "todo e" }, e.message));
    return;
  }
  draw();
}

// ---- header ----------------------------------------------------------------------------------

function drawSummary() {
  const c = o.counts, e = o.estimate, b = o.backup;
  fill($("#summary"),
    h("div", {}, `${c.streams} streams · ${c.songs} songs · ${hours(c.music)} of music`,
      h("span", { class: b.warning ? "warn-text" : "muted", title: b.warning || "" },
        `   last backup: ${b.last ? `${daysAgo(b.last)} (${b.last})` : "none"}${b.warning ? ` ⚠ ${b.warning}` : ""}`)),
    h("div", {}, `Backlog: ${e.streams} to rank`,
      e.streams ? h("span", { class: "muted" }, ` (≈ ${Math.round(e.songs)} songs, ≈ ${hours(e.seconds)}, from the averages)`) : null),
    c.errors ? h("div", { class: "err-text" }, `${plural(c.errors, "stream")} with errors (in red below): datafactory build refuses to run until they are fixed.`) : null);
  fill($("#alerts"),
    o.backlog_error ? h("p", { class: "todo e" }, `${o.backlog_error}: fix it in VS Code, then reload this page.`) : null,
    o.broken.map((x) => h("p", { class: "todo e" }, `db/${x.id}.yaml is not valid YAML (${x.error}): fix it in VS Code.`)));
}

// ---- actions: the datafactory commands, run by the server, output in the log panel -----------

const ACTIONS = [
  ["check", "check", "validate db/, as datafactory check (changes nothing)"],
  ["build", "build", "check, then write out/db.json and print the stats and the changes since the last build"],
  ["deploy", "deploy", "fill dist/ for the upload and list the files to upload (needs an up-to-date build)"],
  ["uploaded", "I uploaded it", "after the FTP upload: record dist/ as what the server has (datafactory deploy --uploaded)"],
  ["backup", "backup", "copy db/, data/ and backlog.yaml into the backup folder"],
  ["plots", "plots", "draw the statistics plots into plots/"],
];
const LOG_CLOSED = "studio.logClosed"; // the job whose log panel was closed, kept in this browser
const POLL = 300; // ms between two looks at a running action's output

let job = null; // the running or last action, as /api/actions gives it (lines: all so far)
let place = { dist: null, uploaded: null }; // when dist/ was prepared, when the last upload was recorded
let pollTimer = 0;

const COLORS = { 31: "var(--invalid)", 32: "var(--ok)", 33: "var(--missing)", 34: "#7aa2ff", 35: "#d98cff", 36: "var(--accent)", 37: "var(--text)", 90: "var(--muted)" };

/** A line of terminal output (ANSI colors) as text and colored spans. */
function ansi(line) {
  const out = [];
  let st = {};
  let last = 0, m;
  const re = /\x1b\[([0-9;]*)([A-Za-z])/g;
  const push = (text) => {
    if (!text) return;
    const css = [st.color && `color:${st.color}`, st.bold && "font-weight:700", st.dim && "opacity:.7",
      st.italic && "font-style:italic", st.under && "text-decoration:underline"].filter(Boolean).join(";");
    out.push(css ? h("span", { style: css }, text) : text);
  };
  line = line.replace(/\r/g, "");
  while ((m = re.exec(line))) {
    push(line.slice(last, m.index));
    last = re.lastIndex;
    if (m[2] !== "m") continue; // cursor moves: nothing to show
    const codes = m[1] ? m[1].split(";").map(Number) : [0];
    for (let i = 0; i < codes.length; i++) {
      const c = codes[i];
      if (c === 0) st = {};
      else if (c === 1) st.bold = true;
      else if (c === 2) st.dim = true;
      else if (c === 3) st.italic = true;
      else if (c === 4) st.under = true;
      else if (c === 22) st.bold = st.dim = false;
      else if (c === 39) st.color = null;
      else if (c === 38 && codes[i + 1] === 2) {
        st.color = `rgb(${codes[i + 2]},${codes[i + 3]},${codes[i + 4]})`;
        i += 4;
      } else if (COLORS[c]) st.color = COLORS[c];
    }
  }
  push(line.slice(last));
  return out;
}

const running = () => job && job.exit == null;
const stamp = (iso) => (iso ? iso.replace("T", " ").slice(0, 16) : "");

function drawActions() {
  fill($("#actions"), ACTIONS.map(([name, label, help]) => {
    const on = running() && job.name === name;
    return h("button", {
      class: on ? "running" : null, disabled: running(), title: help,
      onclick: () => (name === "uploaded" ? uploadedDialog() : runAction(name)),
    }, on ? `${label}…` : label);
  }));
}

/** The log panel of the last action, until its × is clicked. New lines are appended (the
 * scroll position stays, unless it was at the bottom: then it follows). */
function drawLog(fresh) {
  const el = $("#log");
  if (!job || localStorage.getItem(LOG_CLOSED) === job.id) {
    el.hidden = true;
    return;
  }
  el.hidden = false;
  let pre = el.querySelector("pre");
  if (fresh || !pre || el.dataset.job !== job.id) {
    el.dataset.job = job.id;
    el.dataset.shown = "0";
    pre = h("pre");
    fill(el, h("div", { class: "log-head" }), pre);
  }
  const status = running() ? h("span", { class: "muted" }, `running since ${job.started.slice(11)}…`)
    : job.exit === 0 ? h("span", { class: "ok-text" }, `✓ done in ${job.seconds} s`)
    : h("span", { class: "err-text" }, `✗ stopped (exit ${job.exit}) after ${job.seconds} s`);
  const close = h("button", { class: "small", title: "close this output (or Esc twice)", onclick: closeLog }, h("kbd", {}, "Esc Esc"), "×");
  fill(el.querySelector(".log-head"),
    h("code", {}, `$ ${job.command}`), status,
    job.name === "deploy" && job.exit === 0 ? h("span", { class: "muted" }, "After the upload, click I uploaded it (it runs deploy --uploaded).") : null,
    h("span", { class: "grow" }), close);
  const atEnd = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 24;
  const shown = +el.dataset.shown;
  for (const line of job.lines.slice(shown)) pre.append(...ansi(line), "\n");
  el.dataset.shown = String(job.lines.length);
  if (atEnd || fresh) pre.scrollTop = pre.scrollHeight;
}

/** Close the log panel of the job shown; it stays closed after a reload. */
function closeLog() {
  if (!job || $("#log").hidden) return;
  localStorage.setItem(LOG_CLOSED, job.id);
  $("#log").hidden = true;
}

// Esc twice (within ESC_TWICE ms) closes the log panel. An Esc that closes a dialog doesn't count.
const ESC_TWICE = 500;
let lastEsc = 0;
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Escape" || ev.repeat) return;
  if ($("#dialog").open) {
    lastEsc = 0;
    return;
  }
  if (ev.timeStamp - lastEsc < ESC_TWICE) {
    lastEsc = 0;
    closeLog();
  } else lastEsc = ev.timeStamp;
});

/** Fetch the action state (and the new output lines of the job shown). */
async function syncActions() {
  const since = job ? job.lines.length : 0;
  let data;
  try {
    data = await getJSON(`/api/actions?since=${since}`);
  } catch (e) {
    toast(e.message);
    return;
  }
  place = { dist: data.dist, uploaded: data.uploaded };
  const was = job;
  if (!data.job) job = null;
  else if (was && data.job.id === was.id) job = { ...data.job, lines: was.lines.concat(data.job.lines) };
  else if (since) return syncActionsFrom0(); // another job (started in another tab): its whole output
  else job = data.job;
  const ended = was && was.exit == null && job && job.id === was.id && job.exit != null;
  drawActions();
  drawLog(false);
  clearTimeout(pollTimer);
  if (running()) pollTimer = setTimeout(syncActions, POLL);
  if (ended) load(); // a backup changes the backup line, a build or Done the numbers
}

function syncActionsFrom0() {
  job = null;
  return syncActions();
}

async function runAction(name) {
  try {
    job = await post(`/api/actions/${name}`, {});
  } catch (e) {
    toast(e.message);
    return syncActions();
  }
  drawActions();
  drawLog(true);
  clearTimeout(pollTimer);
  pollTimer = setTimeout(syncActions, POLL);
}

/** "I uploaded it": datafactory deploy --uploaded, after a confirmation that says when to click. */
async function uploadedDialog() {
  await syncActions();
  const d = $("#dialog");
  const record = h("button", { class: "primary", onclick: () => {
    d.close();
    runAction("uploaded");
  } }, "Record the upload");
  fill(d,
    h("h2", {}, "Record the upload?"),
    place.dist
      ? [h("p", {}, "Click Record the upload only when all of this is done:"),
        h("ol", { class: "steps" },
          h("li", {}, "In the FTP client, every file of deploy's ", h("b", {}, "to upload"), " list was copied from dist/ to the same path on the server, replacing the old one."),
          h("li", {}, "The live site works (checked in a private window)."),
          h("li", {}, "If deploy printed an ", h("b", {}, "on the server, not in dist/"), " section, those files were deleted on the server.")),
        h("p", {}, `This runs datafactory deploy --uploaded: it records dist/ (prepared by deploy on ${stamp(place.dist)}) as what the server has, so the next deploy lists only what changes after this.`),
        h("p", { class: "muted" }, place.uploaded ? `Last upload recorded: ${stamp(place.uploaded)}.` : "No upload recorded yet.")]
      : h("p", {}, "There is no dist/ yet: click deploy, upload the files it lists, then come back here."),
    h("div", { class: "actions" }, h("button", { onclick: () => d.close() }, "Cancel"), place.dist ? record : null));
  d.showModal();
}

// ---- tabs ------------------------------------------------------------------------------------

function drawTabs() {
  const n = { backlog: o.backlog.length, drafts: o.drafts.length, ranked: o.ranked.length };
  fill($("#tabs"), TABS.map((t) => h("button", {
    class: t === tab ? "on" : null,
    onclick: () => {
      tab = t;
      localStorage.setItem(TAB_KEY, t);
      history.replaceState(null, "", `#${t}`);
      draw();
    },
  }, `${t[0].toUpperCase()}${t.slice(1)} (${n[t]})`)));
}

function draw() {
  drawSummary();
  drawTabs();
  ({ backlog: drawBacklog, drafts: drawDrafts, ranked: drawRanked })[tab]();
}

function drawBacklog() {
  const videos = (e) => (e.urls || []).map(parseVideo).filter(Boolean);
  const where = (e) => {
    const v = videos(e);
    return [v[0]?.platform, v.length > 1 ? `${v.length} parts` : null, e.public ? "public" : null].filter(Boolean).join(" · ");
  };
  const watch = (e) => (e.urls?.[0] ? h("a", { href: e.urls[0], target: "_blank", title: "watch it (new tab)" }, "▶") : null);
  fill($("#tab"),
    o.backlog.length
      ? h("table", {}, o.backlog.map((e) => h("tr", {},
        h("td", {}, e.title || "(no title)"),
        h("td", { class: "num" }, where(e)),
        h("td", { class: "num" }, watch(e)),
        h("td", { class: "num" },
          h("button", { class: "primary small", title: "create its draft and open it", onclick: () => startDialog(e) }, "start"), " ",
          h("button", { class: "small", title: "it will never be ranked: take it out of what is left", onclick: () => skipDialog(e) }, "skip")))))
      : h("p", { class: "muted" }, "Nothing left to rank."),
    h("button", { onclick: addDialog }, "+ add a stream to the backlog"),
    o.skipped.length ? h("h2", { class: "gap" }, `Skipped (${o.skipped.length})`) : null,
    o.skipped.length ? h("table", {}, o.skipped.map((e) => h("tr", { class: "dim" },
      h("td", {}, e.title || "(no title)"),
      h("td", { class: "num" }, e.skip === true ? "skipped" : `skip: ${e.skip}`),
      h("td", { class: "num" }, watch(e)),
      h("td", { class: "num" }, h("button", { class: "small", onclick: () => unskip(e) }, "un-skip"))))) : null,
    o.drafts.length ? h("p", { class: "muted gap" }, `Started streams are under Drafts (${o.drafts.length}).`) : null);
}

function drawDrafts() {
  const rows = o.drafts.slice().sort((a, b) => b.edited.localeCompare(a.edited));
  fill($("#tab"), rows.length
    ? h("table", {}, rows.map((s) => h("tr", {
      class: s.errors ? "bad" : null,
      title: s.errors ? `${plural(s.errors, "value")} in the wrong format: Done refuses them` : null,
    },
      h("td", { class: "num" }, s.date ?? ""),
      h("td", {}, link(s)),
      h("td", { class: "num" }, `${plural(s.songs, "song")} · ${s.complete} complete · ${s.percent}%${s.errors ? ` · ${s.errors} invalid` : ""}`),
      h("td", { class: "num", title: s.edited.replace("T", " ") }, `edited ${ago(s.edited)}`),
      h("td", { class: "num" }, h("button", { class: "small danger", onclick: () => deleteDialog(s) }, "delete")))))
    : h("p", { class: "muted" }, "No draft in progress: start one from the backlog."));
}

function drawRanked() {
  const search = h("input", { type: "search", value: query, placeholder: "search a stream or a song", autofocus: true });
  search.addEventListener("input", () => {
    query = search.value;
    drawRankedRows();
  });
  const sort = h("select", { title: "sort, newest first" },
    h("option", { value: "date", selected: sortBy === "date" }, "by stream date"),
    h("option", { value: "ranked", selected: sortBy === "ranked" }, "by ranked date"));
  sort.addEventListener("change", () => {
    sortBy = sort.value;
    drawRankedRows();
  });
  const box = h("div");
  function drawRankedRows() {
    const q = query.trim().toLowerCase();
    const found = (s) => (q ? s.names.filter((n) => n.toLowerCase().includes(q)) : []);
    const list = o.ranked
      .filter((s) => !q || (s.title || s.id).toLowerCase().includes(q) || found(s).length)
      .sort((a, b) => String(b[sortBy] ?? "").localeCompare(String(a[sortBy] ?? "")) || b.id.localeCompare(a.id));
    fill(box,
      h("p", { class: "muted" }, q ? `${list.length} of ${o.ranked.length}` : ""),
      h("table", {}, list.map((s) => h("tr", {
        class: s.errors ? "bad" : null,
        title: s.errors ? "datafactory build refuses to run until this stream is fixed" : null,
      },
        h("td", { class: "num" }, s.date ?? ""),
        h("td", {}, link(s), found(s).length ? h("div", { class: "hits" }, found(s).join(" · ")) : null),
        h("td", { class: "num" }, `${plural(s.songs, "song")}${s.errors ? ` · ${s.errors} errors` : ""}`),
        h("td", { class: "num", title: "ranked on" }, s.ranked ? `ranked ${s.ranked}` : "")))));
  }
  fill($("#tab"), h("div", { class: "row" }, search, sort), box);
  drawRankedRows();
  search.focus();
}

// ---- backlog actions -------------------------------------------------------------------------

/** A URL field checked with yt-dlp as you type (as "+ part" on the stream page). */
function urlField(onChecked) {
  const input = h("input", { class: "url", spellcheck: "false", placeholder: "https://www.youtube.com/watch?v=…  or  https://www.twitch.tv/videos/…" });
  const status = h("div", { class: "part-check" });
  const say = (cls, msg) => {
    status.className = `part-check ${cls}`;
    status.textContent = msg;
  };
  let timer = 0;
  const field = { input, status, checked: null, say };
  const check = async () => {
    const raw = input.value.trim();
    field.checked = null;
    onChecked();
    if (!raw) return say("", "");
    if (!parseVideo(raw)) return say("e", "Not a YouTube or Twitch video URL.");
    say("", "checking with yt-dlp…");
    let data;
    try {
      data = await getJSON(`/api/meta?url=${encodeURIComponent(raw)}`);
    } catch (e) {
      return say("e", e.message);
    }
    if (input.value.trim() !== raw) return; // changed meanwhile: that check is on its way
    field.checked = data;
    const i = data.info;
    if (i) say("ok", `✓ ${[i.title, i.date, i.duration ? clock(i.duration) : null].filter(Boolean).join(" · ")}`);
    else say("w", `⚠ yt-dlp couldn't read it: ${data.error}. It can be added anyway.`);
    onChecked();
  };
  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(check, CHECK_DELAY);
  });
  return field;
}

/** "+ add a stream to the backlog": its URL(s), checked with yt-dlp, a title (yt-dlp's by default), public. */
function addDialog() {
  const d = $("#dialog");
  const title = h("input", { class: "url", placeholder: "the stream's title" });
  let typed = false; // a title typed by hand is never replaced by yt-dlp's
  title.addEventListener("input", () => (typed = title.value.trim() !== ""));
  const pub = h("input", { type: "checkbox" });
  const add = h("button", { class: "primary", disabled: true }, "Add");
  const error = h("div", { class: "part-check e" });
  const fields = [];
  const box = h("div");
  const update = () => {
    const urls = fields.filter((f) => f.input.value.trim());
    const ids = urls.map((f) => f.checked?.id);
    const platforms = new Set(urls.map((f) => f.checked?.platform));
    let problem = "";
    if (platforms.size > 1) problem = "Every part must be on the same platform.";
    else if (new Set(ids).size < ids.length) problem = "The same video twice.";
    error.textContent = problem;
    const first = fields[0].checked?.info?.title;
    if (!typed && first) title.value = first;
    add.disabled = !urls.length || urls.some((f) => !f.checked) || !!problem || !title.value.trim();
  };
  title.addEventListener("input", update);
  const more = () => {
    const f = urlField(update);
    fields.push(f);
    box.append(h("div", {}, h("small", { class: "muted" }, `part ${fields.length}`), f.input, f.status));
    f.input.focus();
  };
  add.onclick = async () => {
    add.disabled = true;
    try {
      const entry = await post("/api/backlog", {
        urls: fields.filter((f) => f.checked).map((f) => f.checked.url), title: title.value, public: pub.checked,
      });
      d.close();
      toast(`Added to the backlog: ${entry.title}`);
      await load();
    } catch (e) {
      error.textContent = e.message;
    }
  };
  fill(d,
    h("h2", {}, "Add a stream to the backlog"),
    h("p", {}, "Paste its video URL. A stream in several videos gets one URL per part, in order."),
    box,
    h("button", { class: "small", onclick: more }, "+ part"),
    h("div", { class: "form" },
      h("label", {}, "title"), title,
      h("label", {}, "public"), h("label", { class: "row" }, pub)),
    error,
    h("div", { class: "actions" }, h("button", { onclick: () => d.close() }, "Cancel"), add));
  more();
  d.showModal();
  fields[0].input.focus();
}

function skipDialog(e) {
  const d = $("#dialog");
  const reason = h("input", { class: "url", placeholder: "why, e.g. short stream, 3 songs (optional)" });
  const error = h("div", { class: "part-check e" });
  const go = async () => {
    try {
      await post("/api/backlog/skip", { url: e.urls[0], skip: true, reason: reason.value });
      d.close();
      toast(`Skipped: ${e.title}. Un-skip brings it back.`);
      await load();
    } catch (err) {
      error.textContent = err.message;
    }
  };
  reason.addEventListener("keydown", (ev) => ev.key === "Enter" && go());
  fill(d,
    h("h2", {}, `Skip ${e.title}`),
    h("p", {}, "It stays in backlog.yaml, but no longer counts as left to rank."),
    reason, error,
    h("div", { class: "actions" }, h("button", { onclick: () => d.close() }, "Cancel"), h("button", { class: "primary", onclick: go }, "Skip")));
  d.showModal();
  reason.focus();
}

async function unskip(e) {
  try {
    await post("/api/backlog/skip", { url: e.urls[0], skip: false });
    toast(`Back in the backlog: ${e.title}`);
    await load();
  } catch (err) {
    toast(err.message);
  }
}

/** Delete a draft, after a confirmation. Its last version stays in the studio history. */
function deleteDialog(s) {
  const d = $("#dialog");
  const error = h("div", { class: "part-check e" });
  const go = async () => {
    try {
      const r = await fetch(`/api/streams/${encodeURIComponent(s.id)}`, { method: "DELETE" });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${r.status}`);
      d.close();
      toast(`Deleted: ${s.title || s.id}. Its last version is in ${data.kept}.`);
      await load();
    } catch (err) {
      error.textContent = err.message;
    }
  };
  fill(d,
    h("h2", {}, `Delete the draft ${s.title || s.id}?`),
    h("p", {}, `db/${s.id}.yaml is removed, with its ${plural(s.songs, "song")}. Its last version is kept in data/studio-history/${s.id}/. If it came from the backlog, it counts as left to rank again.`),
    error,
    h("div", { class: "actions" }, h("button", { onclick: () => d.close() }, "Cancel"), h("button", { class: "primary", onclick: go }, "Delete")));
  d.showModal();
}

/** Start: the draft's title (the backlog's) and date (yt-dlp's upload date), checked before the
 * file is made, since its name comes from them. */
function startDialog(e) {
  const d = $("#dialog");
  const title = h("input", { class: "url", value: e.title || "" });
  const date = h("input", { type: "date" });
  const pub = h("input", { type: "checkbox", checked: !!e.public });
  const status = h("div", { class: "part-check" }, "asking yt-dlp when it started…");
  const create = h("button", { class: "primary", disabled: true }, "Create the draft");
  const ready = () => (create.disabled = !title.value.trim() || !date.value);
  title.addEventListener("input", ready);
  date.addEventListener("input", ready);
  const say = (cls, msg) => {
    status.className = `part-check ${cls}`;
    status.textContent = msg;
  };
  getJSON(`/api/meta?url=${encodeURIComponent(e.urls[0])}`).then((data) => {
    const i = data.info;
    if (!i) return say("w", `⚠ yt-dlp couldn't read it (${data.error}): type the date.`);
    if (i.date && !date.value) date.value = i.date;
    const other = i.title && i.title !== title.value.trim() ? ` · yt-dlp's title: ${i.title}` : "";
    const when = i.timezone ? `started ${i.date} in ${i.timezone}` : `uploaded ${i.date ?? "(no date)"} (no stream_timezone in config.local.yaml: the day it started can differ)`;
    say("ok", `✓ yt-dlp: ${when}${i.duration ? ` · ${clock(i.duration)}` : ""}${other}`);
    ready();
  }).catch((err) => say("w", `⚠ ${err.message}: type the date.`));
  create.onclick = async () => {
    create.disabled = true;
    say("", "creating…");
    try {
      const { id } = await post("/api/streams", { urls: e.urls, title: title.value, date: date.value, public: pub.checked });
      location.href = `/stream/${encodeURIComponent(id)}`;
    } catch (err) {
      say("e", err.message);
      ready();
    }
  };
  fill(d,
    h("h2", {}, "Start a stream"),
    h("p", {}, "Creates its draft in db/ and opens it. The file is named from the date and title, so check them."),
    h("div", { class: "form" },
      h("label", {}, "title"), title,
      h("label", {}, "date"), h("div", { class: "row" }, date, h("span", { class: "muted" }, "the day the stream started")),
      h("label", {}, "public"), h("label", { class: "row" }, pub),
      h("label", { class: "top" }, e.urls.length > 1 ? "parts" : "video"), h("ol", { class: "urls" }, e.urls.map((u) => h("li", {}, u)))),
    status,
    h("div", { class: "actions" }, h("button", { onclick: () => d.close() }, "Cancel"), create));
  d.showModal();
  title.focus();
}

addEventListener("hashchange", () => {
  const t = location.hash.slice(1);
  if (TABS.includes(t) && t !== tab) {
    tab = t;
    draw();
  }
});
// back on this tab (after editing a stream elsewhere): fresh numbers, and an action started meanwhile
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  if (!$("#dialog").open) load();
  if (!running()) syncActions();
});

load();
syncActions();
