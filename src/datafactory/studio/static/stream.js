// The stream page: player and parts, hotkeys, stream info, song list, song form,
// autosave, undo/redo, Done. The page keeps the stream as a plain object, as in its YAML file,
// and sends it whole on each save. The server drops empty fields, writes the file, and answers
// with what is still missing.

import {
  $, h, fill, getJSON, isObj, tidy, normalizeStart, normalizeLength, fieldLabel,
  parseTime, formatTime, parseLength, clock, roundedLength, parseVideo, timedUrl,
} from "/common.js";
import { Player } from "/player.js";

const sid = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop());
const API = `/api/streams/${encodeURIComponent(sid)}`;
const SAVE_DELAY = 1000; // ms after the last change
const RETRY_DELAY = 5000; // ms after a failed save
const COALESCE = 2000; // ms: typing in one field without a longer pause is one undo step
const UNDO_KEEP = 300;
const STD_LENGTH = /^\d{1,3}'[0-5]\d$/;
const TRANSLATE_DELAY = 300; // ms after the last key before the EN translations of a FR text are asked

let C; // {ranks, tempos, colors}
let S; // the stream
let hash; // the version of the file this page is based on
let sel = 0; // index of the selected song
const marks = new WeakMap(); // song -> {todo, issues} from the last save
let streamMarks = { todo: [], issues: [] };
let player; // the embedded video (player.js)
let cur = 0; // index of the part (video) in the player

const songsOf = () => (Array.isArray(S.songs) ? S.songs : []);
const videos = () => (Array.isArray(S.urls) ? S.urls : []).map(parseVideo); // null for a bad URL
/** [part, start in seconds] of a song, or null without a valid start. */
const posOf = (s) => (isObj(s) && s.start != null && parseTime(s.start) != null ? [s.part ?? 1, parseTime(s.start)] : null);
/** [part, end in seconds] of a song (start + length; the real length when set), or null. */
function endOf(s) {
  const p = posOf(s);
  const len = isObj(s) ? parseLength(s.length_true ?? s.length) : null;
  return p && len != null ? [p[0], p[1] + len] : null;
}
const rankStyle = (r) => (C.colors[r] ? `--c:${C.colors[r]}` : null);

// ---- saving --------------------------------------------------------------------------------

const save = { dirty: false, inflight: null, timer: 0, conflict: null, error: null };

function changed() {
  save.dirty = true;
  clearTimeout(save.timer);
  save.timer = setTimeout(flush, SAVE_DELAY);
  showSaved();
}

async function flush() {
  clearTimeout(save.timer);
  while (save.inflight) await save.inflight;
  if (!save.dirty || save.conflict) return;
  save.dirty = false;
  const songs = songsOf().slice(); // the songs as sent: the answer's todo goes to these objects
  const body = JSON.stringify({ base: hash, stream: S });
  save.inflight = (async () => {
    try {
      const r = await fetch(API, { method: "PUT", headers: { "content-type": "application/json" }, body });
      const data = await r.json().catch(() => ({}));
      if (r.status === 409) {
        save.dirty = true;
        save.conflict = data;
        conflictDialog();
        return;
      }
      if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${r.status}`);
      hash = data.hash;
      save.error = null;
      absorb(data, songs);
      if (data.filled_ranked) {
        S.ranked = data.stream.ranked;
        const el = $("#f-ranked");
        if (el) el.value = S.ranked;
        toast(`ranked set to ${S.ranked}: the first song is complete (it can be changed in Stream info)`);
      }
    } catch (e) {
      save.dirty = true;
      save.error = e.message || String(e);
      clearTimeout(save.timer);
      save.timer = setTimeout(flush, RETRY_DELAY);
    } finally {
      save.inflight = null;
      showSaved();
    }
  })();
  await save.inflight;
}

/** Wait until every change is saved. False if one can't be (conflict, error). */
async function settle() {
  await flush();
  while (save.inflight) await save.inflight;
  return !save.dirty && !save.conflict;
}

function showSaved() {
  const el = $("#saved");
  el.onclick = null;
  el.title = "";
  if (save.conflict) {
    el.className = "bad";
    el.textContent = "⚠ changed on disk";
    el.title = "click to choose which version to keep";
    el.onclick = conflictDialog;
  } else if (save.error) {
    el.className = "bad";
    el.textContent = "✗ not saved (retrying)";
    el.title = `${save.error}\nclick to retry now`;
    el.onclick = flush;
  } else if (save.dirty || save.inflight) {
    el.className = "";
    el.textContent = "saving…";
  } else {
    el.className = "ok";
    el.textContent = "saved ✓";
    el.title = `db/${sid}.yaml`;
  }
}

/** Take in what the server says is missing or wrong, for the stream and for each song sent. */
function absorb(data, songs) {
  streamMarks = { todo: data.todo.stream, issues: data.issues.filter((p) => p.song == null) };
  songs.forEach((s, i) => {
    if (isObj(s)) marks.set(s, { todo: data.todo.songs[i] || [], issues: data.issues.filter((p) => p.song === i) });
  });
  renderList();
  renderHead();
  markInfo();
  markSong();
}

// ---- undo / redo ---------------------------------------------------------------------------

const undoStack = [];
const redoStack = [];
let lastKey = null;
let lastAt = 0;

/** Remember the state before a change. Changes with the same key in a row (typing) are one step. */
function record(key) {
  const now = Date.now();
  if (key && key === lastKey && now - lastAt < COALESCE) {
    lastAt = now;
    return;
  }
  undoStack.push(JSON.stringify({ s: S, sel }));
  if (undoStack.length > UNDO_KEEP) undoStack.shift();
  redoStack.length = 0;
  lastKey = key;
  lastAt = now;
  undoButtons();
}

function step(from, to) {
  if (!from.length) return;
  to.push(JSON.stringify({ s: S, sel }));
  ({ s: S, sel } = JSON.parse(from.pop()));
  lastKey = null;
  renderAll();
  undoButtons();
  changed();
  flush();
}
const undo = () => step(undoStack, redoStack);
const redo = () => step(redoStack, undoStack);

function undoButtons() {
  $("#undo").disabled = !undoStack.length;
  $("#redo").disabled = !redoStack.length;
}

/** Every change goes through here: undo step, autosave, list and header refresh. */
function edit(key, fn, { song = false } = {}) {
  record(key);
  fn();
  changed();
  renderList();
  renderHead();
  if (song) renderSong();
}

// ---- controls ------------------------------------------------------------------------------

/** A text field bound to get/set. ``f`` is the validation field it shows marks for. */
function text(get, set, f, { scope, area = false, norm = tidy, placeholder, cls } = {}) {
  const v = get();
  const el = h(area ? "textarea" : "input", { value: v == null ? "" : String(v), "data-f": f, placeholder, class: cls, spellcheck: "false" });
  const key = `${scope}.${f}`;
  el.addEventListener("input", () => {
    if (area && el.value.includes("\n")) el.value = el.value.replace(/\n+/g, " ");
    if (area) grow(el);
    edit(key, () => set(el.value));
  });
  el.addEventListener("change", () => {
    const value = norm(el.value);
    if (value !== el.value) {
      el.value = value;
      edit(key, () => set(value));
    }
  });
  if (area) el.addEventListener("keydown", (e) => e.key === "Enter" && e.preventDefault());
  return el;
}

/** A textarea as tall as its text. */
function grow(el) {
  el.style.height = "auto";
  el.style.height = `${el.scrollHeight + 2}px`;
}
const growAll = (box) => box.querySelectorAll("textarea").forEach(grow);

/** FR and EN fields side by side for a {fr, en} value at owner[key]. ``translate``: the field
 * whose past EN translations are offered next to an empty EN. */
function pair(owner, key, { translate, ...opts } = {}) {
  const set = (lang) => (v) => {
    if (!isObj(owner[key])) owner[key] = {};
    owner[key][lang] = v;
  };
  const el = Object.fromEntries(["fr", "en"].map((lang) => [lang,
    text(() => (isObj(owner[key]) ? owner[key][lang] : ""), set(lang), `${key}.${lang}`, opts)]));
  const tips = translate ? translations(translate, el.fr, el.en, (t) => edit(null, () => set("en")(t), { song: true })) : null;
  return h("div", { class: "pair" }, ["fr", "en"].map((lang) => h("div", {},
    h("small", { "data-lf": `${key}.${lang}` }, lang.toUpperCase()), el[lang], lang === "en" ? tips : null)));
}

/** The EN texts used before with the FR text (same text: a partial one gets nothing), one button
 * each while the EN field is empty; a click fills it in, nothing is filled by itself. */
function translations(field, fr, en, use) {
  const box = h("div", { class: "tr" });
  let timer = 0;
  const refresh = () => {
    clearTimeout(timer);
    const q = fr.value.trim();
    if (!q || en.value.trim()) return box.replaceChildren();
    timer = setTimeout(async () => {
      const data = await getJSON(`/api/translate?field=${field}&fr=${encodeURIComponent(q)}`).catch(() => ({ en: [] }));
      if (fr.value.trim() !== q || en.value.trim()) return; // typed meanwhile: its own refresh is on its way
      fill(box, data.en.length ? h("small", {}, "used before:") : null,
        data.en.map((t) => h("button", { class: "small", title: `EN: ${t}`, onclick: () => use(t) }, t)));
    }, TRANSLATE_DELAY);
  };
  fr.addEventListener("input", refresh);
  en.addEventListener("input", refresh);
  refresh();
  return box;
}

function checkbox(f, get, set, title) {
  const el = h("input", { type: "checkbox", checked: get(), "data-f": f });
  el.addEventListener("change", () => edit(null, () => set(el.checked)));
  return h("label", { class: "row", title, "data-lf": f }, el, f);
}

function dateInput(key) {
  const v = S[key];
  const el = h("input", { type: "date", id: `f-${key}`, value: typeof v === "string" ? v : "", "data-f": key });
  el.addEventListener("change", () => edit(null, () => (S[key] = el.value)));
  return el;
}

// ---- header and song list ------------------------------------------------------------------

function renderHead() {
  const songs = songsOf();
  const title = S.title || sid;
  $("#title").textContent = title;
  document.title = `${title} · studio`;
  const complete = songs.filter((s) => marks.get(s)?.todo.length === 0).length;
  const draft = S.draft === true;
  $("#state").textContent = draft || complete < songs.length
    ? `${draft ? "draft" : "ranked"} · ${songs.length} songs · ${complete} complete`
    : `ranked · ${songs.length} songs`;
  $("#done").hidden = !draft;
}

/** The errors of the last save (in a draft: invalid values only; missing fields are allowed).
 * Shown on the fields while editing, and listed only when leaving the page. */
function errorsNow() {
  const songs = songsOf();
  return [...streamMarks.issues, ...songs.flatMap((s) => (isObj(s) && marks.get(s)?.issues) || [])]
    .filter((p) => p.level === "error");
}

function badge(s) {
  const m = marks.get(s);
  if (!m) return [h("span", { class: "badge muted" }, "…"), ""];
  const bad = m.issues.filter((p) => p.level === "error" && !m.todo.includes(p.field));
  if (bad.length) {
    return [h("span", { class: "badge invalid" }, `✗ ${fieldLabel(bad[0].field)}`),
      bad.map((p) => `${fieldLabel(p.field)}: ${p.message}`).join("\n")];
  }
  if (!m.todo.length) return [h("span", { class: "badge ok" }, "✓"), "complete"];
  return [h("span", { class: "badge missing" }, m.todo.length === 1 ? `⚠ ${fieldLabel(m.todo[0])}` : `⚠ ${m.todo.length} missing`),
    `missing: ${m.todo.map(fieldLabel).join(", ")}`];
}

/** The row of song i in the list (after the header row). */
const songRow = (i) => $("#songs").children[i + 1];

/** The rows stay the same elements (only their content changes), so a click on a row still
 * lands when the field being left re-renders the list. */
function renderList() {
  const ol = $("#songs");
  const songs = songsOf();
  // the part column, only in a stream with several parts
  const multi = videos().length > 1 || songs.some((s) => isObj(s) && (s.part ?? 1) !== 1);
  ol.classList.toggle("parts", multi);
  while (ol.children.length - 1 > songs.length) ol.lastChild.remove(); // the first child is the header
  while (ol.children.length - 1 < songs.length) {
    const i = ol.children.length - 1;
    ol.append(h("li", { onclick: (e) => rowClick(e, i), ondblclick: (e) => rowDoubleClick(e, i), onmousemove: hover, onmouseleave: hover }));
  }
  songs.forEach((s, i) => {
    const li = songRow(i);
    li.className = i === sel ? "sel" : "";
    if (!isObj(s)) {
      li.title = "";
      li.replaceChildren(h("span", { class: "n" }, i + 1), h("span", { class: "name new" }, "(not a song: fix it in VS Code)"));
      return;
    }
    const part = s.part ?? 1;
    const [b, note] = badge(s);
    const end = endOf(s);
    li.title = [s.name, note, s.start != null ? "click the start or end time to play from there (Enter: from the start)" : ""].filter(Boolean).join("\n");
    li.replaceChildren(
      h("span", { class: "n" }, i + 1),
      s.name ? h("span", { class: "name" }, s.name) : h("span", { class: "name new" }, "(new)"),
      h("span", { class: "rank", style: rankStyle(s.rank_true ?? s.rank) }, s.rank ?? "–"),
      h("span", { class: "len" }, s.length ?? "–"),
      h("span", { class: "part" }, multi ? `p${part}` : ""),
      h("span", { class: "start" }, s.start ?? ""),
      h("span", { class: "end", title: "end" }, end ? `→ ${formatTime(end[1])}` : ""),
      b);
  });
}

function select(i) {
  const n = songsOf().length;
  if (!n) return;
  sel = Math.max(0, Math.min(i, n - 1));
  renderList();
  renderSong();
  songRow(sel)?.scrollIntoView({ block: "nearest" });
}

/** The start or end time cell of a row under the mouse, or null. (The row's cells let the mouse
 * through to the row, see renderList, so the cell is found by position.) */
function timeCell(e) {
  return [...e.currentTarget.querySelectorAll(".start, .end")].find((cell) => {
    const r = cell.getBoundingClientRect();
    return cell.textContent && e.clientX >= r.left && e.clientX <= r.right;
  }) || null;
}

/** Only the time under the mouse turns blue: each one plays from there when clicked. */
function hover(e) {
  const hot = e.type === "mousemove" ? timeCell(e) : null;
  for (const cell of e.currentTarget.querySelectorAll(".start, .end")) cell.classList.toggle("hot", cell === hot);
}

/** A double click on a row plays from the song's start (on a time, its clicks already went there). */
function rowDoubleClick(e, i) {
  if (timeCell(e)) return;
  const at = posOf(songsOf()[i]);
  if (at) goTo(at[0], at[1]);
  else toast(`Song ${i + 1} has no start yet.`);
}

/** A click on a row selects the song; on its start or end time, it also plays from there. */
function rowClick(e, i) {
  select(i);
  const cell = timeCell(e);
  const at = cell && (cell.classList.contains("start") ? posOf : endOf)(songsOf()[i]);
  if (at) goTo(at[0], at[1]);
}

// ---- stream info ---------------------------------------------------------------------------

function renderInfo() {
  const urls = Array.isArray(S.urls) ? S.urls : [];
  const scope = "stream";
  $("#info-form").replaceChildren(
    h("div", { class: "form" },
      h("label", { "data-lf": "title" }, "title"), text(() => S.title, (v) => (S.title = v), "title", { scope }),
      h("label", { "data-lf": "date" }, "date"), h("div", { class: "row" },
        dateInput("date"),
        h("span", { class: "muted", "data-lf": "ranked" }, "ranked"), dateInput("ranked"),
        checkbox("public", () => S.public === true, (v) => (S.public = v), "with an audience (the old Live category)"),
        checkbox("stats", () => S.stats !== false, (v) => (S.stats = v), "counted in the plots and the game")),
      h("label", { class: "top", "data-lf": "comment" }, "comment"), pair(S, "comment", { scope, area: true }),
      h("label", { class: "top", "data-lf": "urls" }, urls.length > 1 ? "parts" : "video"),
      h("ol", { class: "urls", "data-f": "urls" }, urls.map((u) => h("li", {}, h("a", { href: u, target: "_blank", rel: "noreferrer" }, u))))),
    h("div", { class: "todo", id: "info-todo" }));
  growAll($("#info-form"));
  markInfo();
}

// ---- song form -----------------------------------------------------------------------------

function renderSong() {
  const box = $("#song");
  const songs = songsOf();
  if (!songs.length) {
    box.replaceChildren(h("p", { class: "muted" }, "No songs yet: N adds one starting at the current time, “+ new song” an empty one."));
    return;
  }
  sel = Math.max(0, Math.min(sel, songs.length - 1));
  const song = songs[sel];
  const head = h("div", { class: "song-head" },
    h("h3", {}, `Song ${sel + 1} of ${songs.length}`),
    h("button", { class: "small", title: "move up", disabled: sel === 0, onclick: () => move(-1) }, "↑"),
    h("button", { class: "small", title: "move down", disabled: sel === songs.length - 1, onclick: () => move(1) }, "↓"),
    h("button", { class: "small", title: "insert a new song before this one", onclick: () => addSong(sel) }, "+ before"),
    h("button", { class: "small", title: "insert a new song after this one", onclick: () => addSong(sel + 1) }, "+ after"),
    h("button", { class: "small danger", title: "delete this song (undo brings it back)", onclick: removeSong }, "delete"));
  if (!isObj(song)) {
    box.replaceChildren(head, h("p", { class: "todo e" }, "This entry is not a song mapping: fix it in VS Code."));
    return;
  }
  const scope = `song${sel}`;
  const t = (f, get, set, o = {}) => text(get, set, f, { scope, ...o });
  const n = Array.isArray(S.urls) ? S.urls.length : 0;
  box.replaceChildren(head, h("div", { class: "todo", id: "song-todo" }), h("div", { class: "form" },
    h("label", { "data-lf": "name" }, "name"), t("name", () => song.name, (v) => (song.name = v)),
    h("label", { "data-lf": "start part" }, "start"), h("div", { class: "row" },
      t("start", () => song.start, (v) => (song.start = v), { norm: normalizeStart, cls: "w-time", placeholder: "1h02m10s" }),
      n > 1 || (song.part ?? 1) !== 1 ? partSelect(song, n) : null,
      h("span", { class: "muted", "data-lf": "length" }, "length"),
      lengthControl(song, scope)),
    h("div", { class: "rt" }, // rank and tempo: button rows of the same width, their text beside them
      h("label", { "data-lf": "rank rank_true rank_shown" }, "rank"), rankControl(song, scope),
      h("label", { "data-lf": "tempo tempo_true tempo_free" }, "tempo"), tempoControl(song, scope)),
    h("label", { class: "top", "data-lf": "genre" }, "genre"), pair(song, "genre", { scope, translate: "genre" }),
    h("label", { class: "top", "data-lf": "comment" }, "comment"), pair(song, "comment", { scope, area: true }),
    h("label", { "data-lf": "chorus" }, "chorus"), t("chorus", () => song.chorus, (v) => (song.chorus = v)),
    h("label", { class: "top", "data-lf": "links" }, "links"), linksControl(song, scope)));
  growAll(box);
  markSong();
}

function partSelect(song, n) {
  const cur = song.part ?? 1;
  const count = Math.max(n, Number.isInteger(cur) ? cur : 1);
  const el = h("select", { "data-f": "part", title: "the video (part) the start is in" },
    Array.from({ length: count }, (_, i) => h("option", { value: i + 1, selected: cur === i + 1 }, `part ${i + 1}`)));
  el.addEventListener("change", () => edit(null, () => (song.part = +el.value)));
  return el;
}

/** length, plus "real length" when the length isn't MM'SS (length_true). */
function lengthControl(song, scope) {
  const needed = () => (song.length_true != null && song.length_true !== "") || (!!song.length && !STD_LENGTH.test(String(song.length)));
  const extra = h("span", { class: "row", hidden: !needed() },
    h("span", { class: "muted", title: "the length used by the jukebox, the game and the stats", "data-lf": "length_true" }, "real length"),
    text(() => song.length_true, (v) => (song.length_true = v), "length_true", { scope, norm: normalizeLength, cls: "w-len", placeholder: "00'10" }));
  const main = text(() => song.length, (v) => {
    song.length = v;
    extra.hidden = !needed();
  }, "length", { scope, norm: normalizeLength, cls: "w-len", placeholder: "09'40" });
  return [main, extra];
}

/** Rank buttons, plus an optional text shown instead (the button is then rank_true). */
function rankControl(song, scope) {
  const button = () => song.rank_true ?? (C.ranks.includes(song.rank) ? song.rank : null);
  const shown = () => (song.rank_true != null || (song.rank != null && !C.ranks.includes(song.rank)) ? song.rank ?? "" : "");
  const apply = (b, t) => {
    if (!t || t === b) {
      if (b) song.rank = b;
      else delete song.rank;
      delete song.rank_true;
    } else {
      song.rank = t;
      if (b) song.rank_true = b;
      else delete song.rank_true;
    }
  };
  return [
    h("div", { class: "buttons", "data-f": "rank rank_true" }, C.ranks.map((r) =>
      h("button", {
        class: `rank-b${button() === r ? " on" : ""}`, style: rankStyle(r),
        onclick: () => {
          const t = shown();
          edit(null, () => apply(button() === r ? null : r, t), { song: true });
        },
      }, r))),
    text(shown, (v) => apply(button(), v), "rank_shown", { scope, placeholder: "shown as (e.g. S - D)", cls: "w-text" })];
}

/** Tempo buttons, plus an optional free text, one for both languages or FR + EN. */
function tempoControl(song, scope) {
  const button = () => song.tempo_true ?? (C.tempos.includes(song.tempo) ? song.tempo : null);
  const free = () => {
    if (isObj(song.tempo)) return song.tempo;
    return song.tempo_true != null || (song.tempo != null && !C.tempos.includes(song.tempo)) ? song.tempo ?? "" : "";
  };
  const apply = (b, t) => {
    const empty = isObj(t) ? !t.fr && !t.en : !t;
    if (empty || t === b) {
      if (b) song.tempo = b;
      else delete song.tempo;
      delete song.tempo_true;
    } else {
      song.tempo = t;
      if (b) song.tempo_true = b;
      else delete song.tempo_true;
    }
  };
  let both = isObj(song.tempo);
  const freeBox = h("div", { class: "row" }); // beside the buttons
  const wide = h("div", { class: "rt-wide" }); // under them: the FR and EN free texts
  const draw = () => {
    if (!both) {
      const cur = free();
      wide.replaceChildren();
      freeBox.replaceChildren(
        text(() => (typeof cur === "string" ? cur : ""), (v) => apply(button(), v), "tempo_free",
          { scope, placeholder: "free text (e.g. medium into fast)" }),
        h("button", {
          class: "small", title: "a different free text in FR and EN",
          onclick: () => {
            const v = free();
            const s = typeof v === "string" ? v : "";
            edit(null, () => apply(button(), { fr: s, en: s }));
            both = true;
            draw();
          },
        }, "FR ≠ EN"));
    } else {
      const set = (lang) => (v) => {
        const t = isObj(song.tempo) ? { ...song.tempo } : { fr: "", en: "" };
        t[lang] = v;
        apply(button(), t);
      };
      const get = (lang) => () => (isObj(song.tempo) ? song.tempo[lang] : "");
      const el = Object.fromEntries(["fr", "en"].map((lang) => [lang, text(get(lang), set(lang), `tempo.${lang}`, { scope })]));
      const tips = translations("tempo", el.fr, el.en, (t) => edit(null, () => set("en")(t), { song: true }));
      wide.replaceChildren(h("div", { class: "pair" }, ["fr", "en"].map((lang) => h("div", {},
        h("small", { "data-lf": `tempo.${lang}` }, `${lang.toUpperCase()} free text`), el[lang], lang === "en" ? tips : null))));
      freeBox.replaceChildren(
        h("button", {
          class: "small", title: "one free text for both languages",
          onclick: () => {
            const v = isObj(song.tempo) ? song.tempo.en || song.tempo.fr || "" : "";
            edit(null, () => apply(button(), v));
            both = false;
            draw();
          },
        }, "same in both"));
    }
    markSong();
  };
  const buttons = h("div", { class: "buttons", "data-f": "tempo tempo_true" }, C.tempos.map((tp) =>
    h("button", {
      class: `tempo-b${button() === tp ? " on" : ""}`,
      onclick: () => {
        const t = free();
        edit(null, () => apply(button() === tp ? null : tp, t), { song: true });
      },
    }, tp)));
  draw();
  return [buttons, freeBox, wide];
}

function linksControl(song, scope) {
  const links = Array.isArray(song.links) ? song.links : [];
  return h("div", { class: "links" },
    links.map((link, j) => (!isObj(link)
      ? h("div", { class: "todo e" }, "not a link mapping: fix it in VS Code")
      : h("div", { class: "link" },
        text(() => link.url, (v) => (link.url = v), `links.${j}.url`, { scope, placeholder: "https://…" }),
        ["fr", "en"].map((lang) => text(() => (isObj(link.text) ? link.text[lang] : ""), (v) => {
          if (!isObj(link.text)) link.text = {};
          link.text[lang] = v;
        }, `links.${j}.text.${lang}`, { scope, placeholder: `${lang.toUpperCase()} label` })),
        h("button", {
          class: "small danger", title: "remove this link",
          onclick: () => edit(null, () => {
            links.splice(j, 1);
            if (!links.length) delete song.links;
          }, { song: true }),
        }, "×")))),
    h("div", {}, h("button", {
      class: "small",
      onclick: () => edit(null, () => {
        if (!Array.isArray(song.links)) song.links = [];
        song.links.push({ url: "", text: { fr: "", en: "" } });
      }, { song: true }),
    }, "+ link")));
}

// ---- marks: what is missing or wrong -------------------------------------------------------

/** Marks what is missing (amber) or wrong (red) on the labels of a box's fields (a label names
 * its fields in data-lf); a field without a label of its own (a link's URL) is marked itself.
 * Hovering a mark says why. Returns the missing fields that got a mark. */
function mark(box, todo, issues) {
  const shown = new Set();
  if (!box) return shown;
  const tokens = (el, key) => el.dataset[key].split(" ");
  const under = (d, f) => d === f || d.startsWith(`${f}.`); // field d is part of f
  const own = new Set([...box.querySelectorAll("[data-lf]")].flatMap((el) => tokens(el, "lf")));
  const look = (el, key, near) => {
    const ds = tokens(el, key);
    const missing = todo.filter((f) => f && ds.some((d) => near(d, f)));
    const found = issues.filter((p) => p.field && !todo.includes(p.field) && ds.some((d) => near(d, p.field)));
    missing.forEach((f) => shown.add(f));
    const notes = [...missing.map((f) => `missing: ${fieldLabel(f)}`), ...found.map((p) => p.message)];
    const level = found.some((p) => p.level === "error") ? "invalid" : missing.length ? "missing" : found.length ? "warn" : null;
    el.dataset.tip ??= el.getAttribute("title") || ""; // its own hover text, kept under the marks
    const tip = [...notes, el.dataset.tip].filter(Boolean).join("\n");
    if (tip) el.title = tip;
    else el.removeAttribute("title");
    return level;
  };
  for (const el of box.querySelectorAll("[data-lf]")) {
    el.classList.remove("l-missing", "l-invalid", "l-warn");
    const level = look(el, "lf", (d, f) => under(d, f) || under(f, d)); // "genre" and "genre.en" both ways
    if (level) el.classList.add(`l-${level}`);
  }
  for (const el of box.querySelectorAll("[data-f]")) {
    el.classList.remove("missing", "invalid", "warn");
    const level = look(el, "f", under);
    if (level && !tokens(el, "f").some((d) => own.has(d))) el.classList.add(level);
  }
  return shown;
}

/** The line above a form: what is missing but has no mark to show it, and the messages of the
 * wrong values. */
function todoLines(el, todo, issues, shown) {
  if (!el) return;
  const unseen = todo.filter((f) => !shown.has(f));
  el.replaceChildren(
    ...(unseen.length ? [h("div", { class: "m" }, `missing: ${unseen.map(fieldLabel).join(", ")}`)] : []),
    ...issues.filter((p) => !todo.includes(p.field)).map((p) =>
      h("div", { class: p.level === "error" ? "e" : "w" }, `${fieldLabel(p.field)}: ${p.message}`)));
}

function markInfo() {
  const { todo, issues } = streamMarks;
  const shown = mark($("#info-form"), todo, issues);
  mark($("#song-list"), todo, issues).forEach((f) => shown.add(f)); // "Songs" when there are none
  todoLines($("#info-todo"), todo, issues, shown);
}

function markSong() {
  const song = songsOf()[sel];
  const m = (isObj(song) && marks.get(song)) || { todo: [], issues: [] };
  todoLines($("#song-todo"), m.todo, m.issues, mark($("#song"), m.todo, m.issues));
}

// ---- song actions --------------------------------------------------------------------------

function addSong(at) {
  edit(null, () => {
    if (!Array.isArray(S.songs)) S.songs = [];
    const near = S.songs[sel];
    const song = {};
    if (isObj(near) && Number.isInteger(near.part) && near.part > 1) song.part = near.part;
    S.songs.splice(at, 0, song);
    sel = at;
  }, { song: true });
  $("#song [data-f=name]")?.focus();
}

function move(d) {
  const songs = songsOf();
  const j = sel + d;
  if (j < 0 || j >= songs.length) return;
  edit(null, () => {
    [songs[sel], songs[j]] = [songs[j], songs[sel]];
    sel = j;
  }, { song: true });
}

function removeSong() {
  const s = songsOf()[sel];
  edit(null, () => {
    S.songs.splice(sel, 1);
    sel = Math.max(0, Math.min(sel, S.songs.length - 1));
  }, { song: true });
  toast(`Deleted ${isObj(s) && s.name ? `“${s.name}”` : "the song"}. ↶ undo (or Ctrl+Z outside a text field) brings it back.`);
}

// ---- player and parts ----------------------------------------------------------------------

/** The part tabs, and the player kept on a part that exists (after an undo or a reload). */
function renderParts() {
  const vs = videos();
  if (cur >= vs.length) cur = 0;
  const v = vs[cur];
  fill($("#parts"),
    vs.length > 1 ? vs.map((x, i) => h("button", {
      class: i === cur ? "on" : null, title: S.urls[i], disabled: !x, onclick: () => loadPart(i, 0),
    }, `part ${i + 1}`)) : null,
    h("button", { class: "small", title: "the stream continues in another video", onclick: addPartDialog }, "+ part"),
    !vs.length ? h("span", { class: "muted" }, "No video yet: “+ part” adds one.") : null,
    vs.length && !v ? h("span", { class: "todo e" }, `part ${cur + 1}: not a YouTube or Twitch video URL`) : null);
  $(".player").hidden = !v;
  if (v && player.want?.id !== v.id) loadPart(cur, 0);
}

function loadPart(i, t = 0) {
  const v = videos()[i];
  if (!v) return;
  cur = i;
  player.load(v.platform, v.id, t);
  renderParts();
}

/** Play from a moment of the stream: part (from 1) and seconds. */
function goTo(part, t) {
  if (!videos()[part - 1]) {
    toast(`There is no part ${part} to play.`);
    return;
  }
  if (part - 1 === cur) player.seek(t);
  else loadPart(part - 1, t);
}

function tick() {
  const el = $("#clock");
  if (!player.want) {
    el.textContent = "–";
    return;
  }
  const n = videos().length;
  el.replaceChildren(clock(player.time()), n > 1 ? h("small", {}, `part ${cur + 1} of ${n}`) : "");
}

/** Where the player is: {part, t} (whole seconds, as song starts are), or null if not ready. */
function here() {
  if (!videos()[cur]) {
    toast("No video: “+ part” adds one.");
    return null;
  }
  if (!player.ready) {
    toast("The player isn't ready yet.");
    return null;
  }
  return { part: cur + 1, t: Math.floor(player.time()) };
}

function selected() {
  const song = songsOf()[sel];
  if (isObj(song)) return song;
  toast(songsOf().length ? "This entry is not a song mapping: fix it in VS Code." : "No song yet: N adds one starting now.");
  return null;
}

/** N: a new song starting now, placed by time among the songs (at the end while ranking). */
function newSongNow() {
  const now = here();
  if (!now) return;
  const { part, t } = now;
  const songs = songsOf();
  let at = songs.findIndex((s) => {
    const p = posOf(s);
    return p && (p[0] > part || (p[0] === part && p[1] > t));
  });
  if (at < 0) at = songs.length;
  edit(null, () => {
    if (!Array.isArray(S.songs)) S.songs = [];
    S.songs.splice(at, 0, part === 1 ? { start: formatTime(t) } : { part, start: formatTime(t) });
    sel = at;
  }, { song: true });
  songRow(sel)?.scrollIntoView({ block: "nearest" });
  $("#song [data-f=name]")?.focus();
}

/** E: the selected song ends now. Its length, rounded to 10 s like timer.py, goes in length
 * (or in length_true, the real length, when length is a text such as "cut"). */
function endNow() {
  const song = selected();
  const now = song && here();
  if (!now) return;
  const p = posOf(song);
  if (!p) {
    toast(`Song ${sel + 1} has no start yet: S sets it to now.`);
    return;
  }
  if (p[0] !== now.part) {
    toast(`Song ${sel + 1} starts in part ${p[0]} and the player is on part ${now.part}: type its length by hand.`);
    return;
  }
  const d = now.t - p[1];
  if (d <= 0) {
    toast(`The player is ${d < 0 ? "before" : "at"} the start of song ${sel + 1}.`);
    return;
  }
  // under 10 s, rounding would make it 00'00 or 00'10: the exact seconds then
  const length = d < 10 ? `00'0${d}` : roundedLength(d);
  const real = song.length_true != null || (!!song.length && !STD_LENGTH.test(String(song.length)));
  edit(null, () => (song[real ? "length_true" : "length"] = length), { song: true });
  toast(`Song ${sel + 1}: ${real ? "real length" : "length"} ${length}${d < 10 ? "" : ` (${clock(d)} rounded to 10 s)`}.`);
}

/** S: the selected song starts now (a correction), in the player's part. */
function startNow() {
  const song = selected();
  const now = song && here();
  if (!now) return;
  edit(null, () => {
    song.start = formatTime(now.t);
    if (now.part === 1) delete song.part;
    else song.part = now.part;
  }, { song: true });
}

/** Shift+L: a link to the current moment for the selected song; the cursor goes to its FR label. */
function linkNow() {
  const song = selected();
  const now = song && here();
  if (!now) return;
  const v = videos()[cur];
  edit(null, () => {
    if (!Array.isArray(song.links)) song.links = [];
    song.links.push({ url: timedUrl(v.platform, v.id, now.t), text: { fr: "", en: "" } });
  }, { song: true });
  $(`#song [data-f="links.${song.links.length - 1}.text.fr"]`)?.focus();
}

/** Enter: play from the selected song's start. */
function seekSelected() {
  const p = posOf(songsOf()[sel]);
  if (p) goTo(p[0], p[1]);
  else toast(`Song ${sel + 1} has no start yet.`);
}

function addPart(url) {
  edit(null, () => {
    if (!Array.isArray(S.urls)) S.urls = [];
    S.urls.push(url);
  });
  renderInfo();
  loadPart(S.urls.length - 1, 0);
  toast(`Part ${S.urls.length} added: songs added while it plays (N) get part ${S.urls.length}.`);
}

/** "+ part": a URL, checked with yt-dlp (title, date, duration) before it is added. */
function addPartDialog() {
  const d = $("#dialog");
  const n = (Array.isArray(S.urls) ? S.urls.length : 0) + 1;
  const platform = videos().find(Boolean)?.platform;
  const input = h("input", { class: "url", spellcheck: "false", placeholder: "https://www.youtube.com/watch?v=…  or  https://www.twitch.tv/videos/…" });
  const status = h("div", { class: "part-check" });
  const add = h("button", { class: "primary", disabled: true }, `Add as part ${n}`);
  let checked = null;
  let timer = 0;
  const say = (cls, msg) => {
    status.className = `part-check ${cls}`;
    status.textContent = msg;
  };
  const check = async () => {
    clearTimeout(timer);
    checked = null;
    add.disabled = true;
    const raw = input.value.trim();
    const v = parseVideo(raw);
    if (!raw) return say("", "");
    if (!v) return say("e", "Not a YouTube or Twitch video URL.");
    if (platform && v.platform !== platform) return say("e", `This stream is on ${platform}: every part must be too.`);
    const same = videos().findIndex((x) => x?.id === v.id);
    if (same >= 0) return say("e", `This video is already part ${same + 1}.`);
    say("", "checking with yt-dlp…");
    let r, data;
    try {
      r = await fetch(`/api/meta?url=${encodeURIComponent(raw)}`);
      data = await r.json().catch(() => ({}));
    } catch (e) {
      return say("e", `studio didn't answer: ${e.message}`);
    }
    if (input.value.trim() !== raw) return; // changed meanwhile: that check is on its way
    if (!r.ok) return say("e", typeof data.detail === "string" ? data.detail : `HTTP ${r.status}`);
    checked = data;
    add.disabled = false;
    const i = data.info;
    if (i) say("ok", `✓ ${[i.title, i.date, i.duration ? clock(i.duration) : null].filter(Boolean).join(" · ")}`);
    else say("w", `⚠ yt-dlp couldn't read it: ${data.error}. It can be added anyway.`);
  };
  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(check, 500);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    if (checked) add.click();
    else check();
  });
  add.onclick = () => {
    d.close();
    addPart(checked.url);
  };
  fill(d,
    h("h2", {}, "Add a part"),
    h("p", {}, `The stream continues in another video: paste its URL. It becomes part ${n}, and the songs added while it plays get part ${n}.`),
    input, status,
    h("div", { class: "actions" }, h("button", { onclick: () => d.close() }, "Cancel"), add));
  d.showModal();
  input.focus();
}

// ---- hotkeys -------------------------------------------------------------------------------

/** Seek by d seconds from where the player is. */
function nudge(d) {
  if (here()) player.seek(player.time() + d);
}

const HOTKEYS = {
  " ": () => here() && player.toggle(),
  ArrowLeft: (e) => nudge(e.shiftKey ? -30 : -5),
  ArrowRight: (e) => nudge(e.shiftKey ? 30 : 5),
  ArrowUp: () => select(sel - 1),
  ArrowDown: () => select(sel + 1),
  Enter: seekSelected,
  n: newSongNow,
  e: endNow,
  s: startNow,
  l: (e) => (e.shiftKey ? linkNow() : nudge(10)),
  // the YouTube player's own keys (studio has the keyboard, so the player never gets them)
  k: () => here() && player.toggle(),
  j: () => nudge(-10),
  m: () => {
    if (!here()) return;
    const muted = player.toggleMute();
    if (muted != null) toast(muted ? "Muted (M again: sound back)." : "Sound back.");
  },
  f: () => (document.fullscreenElement ? document.exitFullscreen() : $(".player").requestFullscreen()),
  "?": helpDialog,
};

const HELP = [
  ["Space or K", "play / pause"],
  ["← / →", "−5 s / +5 s (with Shift: ±30 s)"],
  ["J / L", "−10 s / +10 s"],
  ["M", "mute / sound back"],
  ["F", "the video full screen (Esc or F: back)"],
  ["N", "new song starting now (current part and time); the cursor goes to its name"],
  ["E", "the selected song ends now: sets its length, rounded to 10 s"],
  ["S", "the selected song starts now (correction)"],
  ["↑ / ↓", "select the previous / next song"],
  ["Enter", "play from the selected song's start (or double-click its row, or click its start time)"],
  ["Shift+L", "add a link at the current time to the selected song"],
  ["Ctrl+Z / Ctrl+Shift+Z", "undo / redo"],
  ["?", "this help"],
  ["Esc or Enter", "leave a text field: the keys above only work outside text fields"],
];

function helpDialog() {
  const d = $("#dialog");
  fill(d,
    h("h2", {}, "Hotkeys"),
    h("table", { class: "keys" }, HELP.map(([k, what]) => h("tr", {}, h("td", {}, h("kbd", {}, k)), h("td", {}, what)))),
    h("div", { class: "actions" }, h("button", { class: "primary", onclick: () => d.close() }, "OK")));
  d.showModal();
}

// A click on the player gives the keyboard to its iframe (another site), and the page stops
// receiving keys: give it straight back. Firefox doesn't always fire "blur" then, so this also
// runs 4 times a second.
const keySink = h("div", { tabindex: "-1", class: "key-sink" });

function takeKeysBack() {
  if (document.activeElement?.tagName === "IFRAME" && !$("#dialog").open) keySink.focus({ preventScroll: true });
}

// ---- dialogs -------------------------------------------------------------------------------

let toastTimer = 0;
function toast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 6000);
}

function conflictDialog() {
  const c = save.conflict;
  if (!c) return;
  const d = $("#dialog");
  const gone = c.hash == null;
  fill(d,
    h("h2", {}, "The file changed on disk"),
    h("p", {}, `db/${sid}.yaml was changed outside studio (in VS Code?) after this page loaded it, so studio did not save over it. Your latest edits are not saved yet.`),
    gone ? h("p", { class: "todo e" }, "The file was deleted: studio can't save this stream any more.") : null,
    c.broken ? h("p", { class: "todo e" }, `It is not valid YAML now: ${c.broken}. Fix it in VS Code, then load it.`) : null,
    gone ? null : h("ul", {},
      h("li", {}, h("b", {}, "Load the disk version"), ": the page shows the file as it is now. Ctrl+Z (outside a text field) brings studio's version back."),
      h("li", {}, h("b", {}, "Keep studio's version"), ": it replaces the file. The disk version is kept in data/studio-history/.")),
    h("div", { class: "actions" },
      h("button", { onclick: () => d.close() }, "Decide later"),
      gone ? null : h("button", { onclick: () => { d.close(); reload(); } }, "Load the disk version"),
      gone ? null : h("button", {
        class: "primary",
        onclick: () => {
          d.close();
          hash = c.hash;
          save.conflict = null;
          save.dirty = true;
          flush();
        },
      }, "Keep studio's version")));
  if (!d.open) d.showModal();
}

async function reload() {
  const r = await fetch(API);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    toast(`Can't load it: ${data.detail || `HTTP ${r.status}`}`);
    return;
  }
  record(null);
  S = data.stream;
  hash = data.hash;
  clearTimeout(save.timer);
  Object.assign(save, { dirty: false, conflict: null, error: null });
  renderAll();
  absorb(data, songsOf().slice());
  showSaved();
  toast("Loaded the disk version. Ctrl+Z (outside a text field) brings studio's version back.");
}

async function done() {
  if (!(await settle())) return;
  const r = await fetch(`${API}/done`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ base: hash }) });
  const data = await r.json().catch(() => ({}));
  if (r.status === 409) {
    save.conflict = data;
    showSaved();
    conflictDialog();
    return;
  }
  if (r.status === 422) {
    doneDialog(data.issues);
    return;
  }
  if (!r.ok) {
    toast(`Done failed: ${data.detail || `HTTP ${r.status}`}`);
    return;
  }
  record(null);
  delete S.draft;
  hash = data.hash;
  absorb(data, songsOf().slice());
  toast("Done: no longer a draft. It reaches the site with the next build and deploy.");
}

/** The problems as a list; a click on a song line closes the dialog and selects the song. */
function issueList(d, issues) {
  const songs = songsOf();
  return h("ul", {}, issues.map((p) => (p.song == null
    ? h("li", {}, `${fieldLabel(p.field)}: ${p.message}`)
    : h("li", { class: "go", onclick: () => { d.close(); select(p.song); } },
      `song ${p.song + 1}${isObj(songs[p.song]) && songs[p.song].name ? ` (${songs[p.song].name})` : ""}: ${fieldLabel(p.field)} — ${p.message}`))));
}

function doneDialog(issues) {
  const d = $("#dialog");
  d.replaceChildren(
    h("h2", {}, "Not done yet"),
    h("p", {}, `It stays a draft: ${issues.length} things to fix first. Click a song line to go to it.`),
    issueList(d, issues),
    h("div", { class: "actions" }, h("button", { class: "primary", onclick: () => d.close() }, "OK")));
  d.showModal();
}

/** "◄ overview" with errors left: say so before leaving. */
function leave(e) {
  const issues = errorsNow();
  if (!issues.length) return;
  e.preventDefault();
  const d = $("#dialog");
  const draft = S.draft === true;
  fill(d,
    h("h2", {}, `${issues.length} ${draft ? "invalid value" : "thing"}${issues.length > 1 ? "s" : ""} to fix`),
    h("p", {}, draft
      ? "This draft has values in the wrong format: Done will refuse them. Click a song line to go to it."
      : "This ranked stream is incomplete or has wrong values: datafactory build refuses to run until they are fixed. The overview shows it in red. Click a song line to go to it."),
    issueList(d, issues),
    h("div", { class: "actions" },
      h("button", { onclick: () => { d.close(); location.href = "/"; } }, "Leave anyway"),
      h("button", { class: "primary", onclick: () => d.close() }, "Stay and fix")));
  d.showModal();
}

// ---- resizable sides -----------------------------------------------------------------------

const SPLIT_KEY = "studio.split"; // the video side's share of the width, kept in this browser
const SWAP_KEY = "studio.swap"; // "1": the video side on the right, kept in this browser
const MIN_PLAYER = 300; // px, the video side
const MIN_FORM = 380; // px, the stream info and song side

/** ⇄: the video side and the form side change places (the player keeps playing). */
function swapSides(on) {
  $("main.stream").classList.toggle("swapped", on);
  if (on) localStorage.setItem(SWAP_KEY, "1");
  else localStorage.removeItem(SWAP_KEY);
}

function splitter() {
  const main = $("main.stream");
  const bar = $("#split");
  const apply = (f) => main.style.setProperty("--left", `${(f * 100).toFixed(2)}%`);
  const saved = parseFloat(localStorage.getItem(SPLIT_KEY));
  if (saved > 0 && saved < 1) apply(saved);
  bar.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    bar.setPointerCapture(e.pointerId);
    document.body.classList.add("resizing"); // the player's iframe must not catch the pointer
    const r = main.getBoundingClientRect();
    let f = null;
    const move = (ev) => {
      const x = main.classList.contains("swapped") ? r.right - ev.clientX : ev.clientX - r.left;
      f = Math.min(Math.max(x, MIN_PLAYER), r.width - MIN_FORM) / r.width;
      apply(f);
    };
    const up = () => {
      for (const [type, fn] of [["pointermove", move], ["pointerup", up], ["pointercancel", up]]) bar.removeEventListener(type, fn);
      document.body.classList.remove("resizing");
      if (f != null) localStorage.setItem(SPLIT_KEY, String(f));
    };
    bar.addEventListener("pointermove", move);
    bar.addEventListener("pointerup", up);
    bar.addEventListener("pointercancel", up);
  });
  bar.addEventListener("dblclick", () => {
    main.style.removeProperty("--left");
    localStorage.removeItem(SPLIT_KEY);
  });
}

// ---- start ---------------------------------------------------------------------------------

function renderAll() {
  renderHead();
  renderInfo();
  renderParts();
  renderList();
  renderSong();
}

document.addEventListener("keydown", (e) => {
  if (!S) return;
  const typing = e.target.closest?.("input:not([type=checkbox]), textarea, select");
  const dialog = $("#dialog").open;
  // Esc, or Enter in a text field (values are one line), leaves the field: the hotkeys work again
  if (typing && (e.key === "Escape" || (e.key === "Enter" && !dialog && e.target.matches("input:not([type=date]), textarea")))) {
    if (e.key === "Enter") e.preventDefault();
    e.target.blur();
    return;
  }
  if (typing || dialog) return;
  const mod = e.ctrlKey || e.metaKey;
  const k = e.key.toLowerCase();
  if (mod && k === "z") {
    e.preventDefault();
    if (e.shiftKey) redo();
    else undo();
    return;
  }
  if (mod && k === "y") {
    e.preventDefault();
    redo();
    return;
  }
  const action = !mod && !e.altKey && HOTKEYS[e.key.length === 1 ? k : e.key];
  if (!action || (e.repeat && !e.key.startsWith("Arrow"))) return;
  // the key is ours: a focused button, checkbox or summary must not also act on it (Space, Enter)
  e.preventDefault();
  const el = document.activeElement;
  if (el && el !== document.body && el !== keySink) keySink.focus({ preventScroll: true });
  action(e);
});
addEventListener("beforeunload", (e) => {
  if (save.dirty || save.inflight) {
    flush();
    e.preventDefault();
  }
});
document.addEventListener("visibilitychange", () => document.hidden && flush());

async function main() {
  let data;
  try {
    [C, data] = await Promise.all([getJSON("/api/constants"), getJSON(API)]);
    if (!isObj(data.stream)) throw new Error(`db/${sid}.yaml doesn't hold a stream mapping: fix it in VS Code.`);
  } catch (e) {
    document.body.className = "";
    document.body.replaceChildren(h("div", { class: "message" },
      h("h1", {}, "studio"), h("p", {}, e.message), h("p", {}, h("a", { href: "/" }, "◄ overview"))));
    return;
  }
  S = data.stream;
  hash = data.hash;
  $("#undo").onclick = undo;
  $("#redo").onclick = redo;
  $("#done").onclick = done;
  $("#changes").href = `/changes?q=${encodeURIComponent(sid)}`;
  $("#add-song").onclick = () => addSong(songsOf().length);
  $("#info").addEventListener("toggle", () => growAll($("#info-form")));
  $("#back").addEventListener("click", leave);
  $("#swap").onclick = () => swapSides(!$("main.stream").classList.contains("swapped"));
  swapSides(localStorage.getItem(SWAP_KEY) === "1");
  splitter();
  for (const [id, fn] of [["k-new", newSongNow], ["k-end", endNow], ["k-start", startNow], ["k-link", linkNow], ["k-help", helpDialog]]) {
    $(`#${id}`).onclick = fn;
  }
  document.body.append(keySink);
  window.addEventListener("blur", () => setTimeout(takeKeysBack, 0));
  setInterval(() => {
    takeKeysBack();
    tick();
  }, 250);
  player = new Player($("#player"), (message) => toast(message));
  // a draft opens on its last song, with the player where that song ends (or starts, without
  // a length yet): where the ranking stopped
  if (S.draft === true && songsOf().length) {
    sel = songsOf().length - 1;
    const last = songsOf()[sel];
    const p = endOf(last) || posOf(last);
    if (p && videos()[p[0] - 1]) loadPart(p[0] - 1, p[1]);
  }
  renderAll();
  absorb(data, songsOf().slice());
  showSaved();
}

main();
