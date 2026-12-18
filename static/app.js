"use strict";

const $ = (id) => document.getElementById(id);
const POLL_MS = 5000;
let tvStatus = null;
let pollTimer = null;

async function api(path, body) {
  const opts = body === undefined
    ? {}
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function showError(el, message) {
  el.textContent = message || "";
  el.hidden = !message;
}

// --- テレビ -----------------------------------------------------------

function inputName(input) {
  return input.label || input.title || input.uri;
}

function renderTv(s) {
  tvStatus = s;
  const on = s.power === "active";
  const state = $("tv-state");
  // SwitchBot で電源を入れる設定なら、応答が無いのは待機中だからと見なす
  const asleep = s.power === null && !!s.switchbot;
  state.textContent = asleep ? "待機中（応答なし）" : s.power === null ? "接続できません" : on ? "オン" : "待機中";
  state.classList.toggle("on", on);

  if (on && s.volume !== null) {
    $("tv-volume").textContent = s.mute ? `${s.volume}（消音中）` : String(s.volume);
  } else {
    $("tv-volume").textContent = "–";
  }
  const mute = $("mute-btn");
  mute.textContent = s.mute ? "消音を解除" : "消音";
  mute.classList.toggle("pressed", !!s.mute);

  const current = s.current && s.current.uri;
  const match = (s.inputs || []).find((i) => i.uri === current);
  $("tv-input").textContent = !on ? "–" : match ? inputName(match) : (s.current && s.current.title) || "テレビ・アプリなど";

  renderProgram(on ? s.current : null);
  const screen = $("screen-btn");
  screen.textContent = s.screenOff ? "画面をつける" : "画面を消す";
  screen.classList.toggle("pressed", !!s.screenOff);
  markCurrentChannel(current);

  const box = $("tv-inputs");
  if ((s.inputs || []).length) {
    box.replaceChildren(...s.inputs.map((i) => {
      const b = document.createElement("button");
      b.textContent = inputName(i);
      b.dataset.tv = "input";
      b.dataset.uri = i.uri;
      if (i.uri === current) b.classList.add("current");
      return b;
    }));
  }

  for (const b of document.querySelectorAll("#tv button, #tv select, #tv input")) {
    const isPowerOn = b.dataset.tv === "power" && b.dataset.on === "true";
    b.disabled = isPowerOn ? s.power === null && !asleep : !on;
  }
  showError($("tv-error"), (s.errors || []).join(" / "));
  if (on && remoteState === null) loadRemote();

  // 折りたたみの欄はテレビに問い合わせるので、電源が入っているときだけ開ける
  for (const d of document.querySelectorAll("#tv details[data-load]")) {
    d.classList.toggle("off", !on);
    if (!on) d.open = false;
  }
}

async function refreshTv() {
  try {
    renderTv(await api("/api/tv/status"));
  } catch (e) {
    showError($("tv-error"), e.message);
  }
}

async function tvAction(button) {
  const kind = button.dataset.tv;
  let body;
  if (kind === "power") body = { on: button.dataset.on === "true" };
  else if (kind === "volume") body = { step: Number(button.dataset.step) };
  else if (kind === "mute") body = { mute: !(tvStatus && tvStatus.mute) };
  else if (kind === "input") body = { uri: button.dataset.uri };
  else if (kind === "channel") body = { uri: button.dataset.uri };
  else if (kind === "app") body = { uri: button.dataset.uri };
  else if (kind === "remote") body = { button: button.dataset.button };
  else if (kind === "screen") body = { off: !(tvStatus && tvStatus.screenOff) };
  else if (kind === "tab") return showChannelTab(button.dataset.source);
  else return;

  button.disabled = true;
  try {
    await api(`/api/tv/${kind}`, body);
    showError($("tv-error"), "");
  } catch (e) {
    showError($("tv-error"), e.message);
  } finally {
    button.disabled = false;
  }
  // 電源はテレビが切り替わるまで少しかかるので、少し待ってから聞き直す
  setTimeout(refreshTv, kind === "power" ? 1500 : 200);
}

$("tv").addEventListener("click", (ev) => {
  const b = ev.target.closest("button[data-tv]");
  // ホイールの矢印は指やマウスでは pointerdown から扱う。キーボード（detail 0）だけここで
  if (b && "wheel" in b.dataset && ev.detail !== 0) return;
  if (b && !b.disabled) tvAction(b);
});

// --- ホイール（十字キー）: iPod のように輪をなぞると上下を送る ------------------
// 時計回りで ▼、反時計回りで ▲。矢印を押してすぐ離すと 1 回、押し続けるとくり返す。

const TURN_START_DEG = 15;    // これだけ回したら「なぞっている」と見なす（それまではタップか長押し）
const TURN_STEP_DEG = 30;     // 1 回押すごとの角度（1 周で 12 回）
const TURN_MAX_PENDING = 3;   // 速く回しても送り待ちはここまで（指を止めたら動きも止まるように）
const REPEAT_DELAY_MS = 400;  // 矢印を押してからくり返し始めるまで
const REPEAT_GAP_MS = 100;    // くり返しの間（前の送信が終わってから数える）
const REPEAT_MAX_MS = 30000;  // 離したのを取りこぼしても、ここで止める
const wheel = $("wheel");
let touch = null;    // 触っている間の状態
let pending = [];    // 送り待ちのボタン
let sending = false;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const wheelButton = (name) => wheel.querySelector(`button[data-button="${name}"]`);

async function sendRemote(button) {
  try {
    await api("/api/tv/remote", { button: button.dataset.button });
    return true;
  } catch (e) {
    showError($("tv-error"), e.message);
    return false;
  }
}

// 1 つ送り終えてから次を送る（テレビが遅いときにたまらないように）
async function drain() {
  if (sending) return;
  sending = true;
  while (pending.length) {
    if (!(await sendRemote(pending.shift()))) pending = [];
  }
  sending = false;
}

function queue(button) {
  if (!button || button.classList.contains("missing") || pending.length >= TURN_MAX_PENDING) return;
  pending.push(button);
  drain();
}

async function repeatWhileHeld(t) {
  while (touch === t && Date.now() - t.start < REPEAT_MAX_MS) {
    if (!(await sendRemote(t.button))) break;
    await sleep(REPEAT_GAP_MS);
  }
}

// ホイールの中心から見た指の角度と、半径に対する距離
function polar(ev) {
  const r = wheel.getBoundingClientRect();
  const x = ev.clientX - (r.left + r.width / 2), y = ev.clientY - (r.top + r.height / 2);
  return { deg: Math.atan2(y, x) * 180 / Math.PI, dist: Math.hypot(x, y) / (r.width / 2) };
}

wheel.addEventListener("pointerdown", (ev) => {
  if (touch || ev.button !== 0 || wheelButton("Up").disabled) return;
  if (ev.target.closest(".center")) return;  // 決定はふつうのボタン
  ev.preventDefault();  // 文字が選ばれたりメニューが出たりしないように
  wheel.setPointerCapture(ev.pointerId);
  const button = ev.target.closest("button[data-wheel]");
  const t = { id: ev.pointerId, button, deg: polar(ev).deg, acc: 0, mode: "wait", start: Date.now() };
  touch = t;
  showError($("tv-error"), "");
  if (button) {
    button.classList.add("held");
    t.timer = setTimeout(() => {
      if (touch === t && t.mode === "wait") {
        t.mode = "repeat";
        repeatWhileHeld(t);
      }
    }, REPEAT_DELAY_MS);
  }
});

wheel.addEventListener("pointermove", (ev) => {
  const t = touch;
  if (!t || ev.pointerId !== t.id || t.mode === "repeat") return;
  const p = polar(ev);
  let d = p.deg - t.deg;
  if (d > 180) d -= 360;
  if (d < -180) d += 360;
  t.deg = p.deg;
  if (p.dist < 0.2) return;  // 中心のそばでは角度が飛ぶので数えない
  t.acc += d;
  if (t.mode === "wait" && Math.abs(t.acc) >= TURN_START_DEG) {
    t.mode = "turn";
    clearTimeout(t.timer);
    if (t.button) t.button.classList.remove("held");
    wheel.classList.add("turning");
  }
  if (t.mode !== "turn") return;
  while (Math.abs(t.acc) >= TURN_STEP_DEG) {
    const clockwise = t.acc > 0;  // 画面は y が下向きなので、角度が増えると時計回り
    t.acc -= Math.sign(t.acc) * TURN_STEP_DEG;
    queue(wheelButton(clockwise ? "Down" : "Up"));
    if (navigator.vibrate) navigator.vibrate(5);  // 対応している端末だけ、カチッと震える
  }
});

function endTouch(ev) {
  const t = touch;
  if (!t || (ev && ev.pointerId !== undefined && ev.pointerId !== t.id)) return;
  touch = null;
  clearTimeout(t.timer);
  if (t.button) t.button.classList.remove("held");
  wheel.classList.remove("turning");
  // 回さず、長押しにもならずに離したら、押した矢印を 1 回
  if (t.mode === "wait" && t.button && ev && ev.type === "pointerup") queue(t.button);
  setTimeout(refreshTv, 300);
}
for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
  wheel.addEventListener(type, endTouch);
}
window.addEventListener("blur", () => endTouch(null));
document.addEventListener("visibilitychange", () => endTouch(null));
wheel.addEventListener("contextmenu", (ev) => ev.preventDefault());

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("data-")) e.dataset[k.slice(5)] = v;
    else e.setAttribute(k, v);
  }
  e.append(...children);
  return e;
}

function hhmm(date) {
  return `${date.getHours()}:${String(date.getMinutes()).padStart(2, "0")}`;
}

function timeRange(start, sec) {
  const d = new Date(start || "");
  if (Number.isNaN(d.getTime())) return "";
  const end = new Date(d.getTime() + (sec || 0) * 1000);
  const day = `${d.getMonth() + 1}/${d.getDate()}（${"日月火水木金土"[d.getDay()]}）`;
  return { day, range: `${hhmm(d)}〜${sec ? hhmm(end) : ""}` };
}

// 今映っているもの（放送中なら局と番組）
function renderProgram(cur) {
  const p = $("tv-program");
  if (!cur || !cur.programTitle) {
    p.hidden = true;
    return;
  }
  const t = timeRange(cur.startDateTime, cur.durationSec);
  p.replaceChildren(
    `${cur.dispNum ? cur.dispNum + " " : ""}${cur.title || ""} `,
    el("strong", {}, cur.programTitle),
    t ? ` ${t.range}` : "",
  );
  p.hidden = false;
}

// --- 折りたたみの欄（開いたときに読む） --------------------------------

const loaded = {};
const LOADERS = {
  channels: loadChannels, apps: loadApps,
  settings: loadSettings, recordings: loadRecordings,
};
// 一覧はめったに変わらないので一度だけ。設定と録画は開くたびに読み直す
const LOAD_ONCE = new Set(["channels", "apps"]);

for (const d of document.querySelectorAll("#tv details[data-load]")) {
  d.querySelector("summary").addEventListener("click", (ev) => {
    if (d.classList.contains("off")) ev.preventDefault();
  });
  d.addEventListener("toggle", async () => {
    const what = d.dataset.load;
    if (!d.open || (LOAD_ONCE.has(what) && loaded[what])) return;
    try {
      await LOADERS[what](await api(`/api/tv/${what}`));
      loaded[what] = true;
      if (tvStatus) renderTv(tvStatus);  // 新しいボタンの有効・無効をそろえる
    } catch (e) {
      showError($("tv-error"), e.message);
    }
  });
}

// リモコンのボタンは index.html に並べてある。テレビが持っていないボタンは隠す
// （場所は残して、ほかのボタンの並びを崩さない）
let remoteState = null;  // null: まだ / "loading" / "done"

async function loadRemote() {
  remoteState = "loading";
  try {
    const { buttons } = await api("/api/tv/remote");
    const names = new Set(buttons.map((b) => b.name));
    for (const b of document.querySelectorAll('#tv button[data-tv="remote"]')) {
      b.classList.toggle("missing", !names.has(b.dataset.button));
    }
    remoteState = "done";
  } catch (e) {
    remoteState = null;  // 次の状態確認でもう一度
    showError($("tv-error"), e.message);
  }
}

let channelSources = [];
let channelTab = null;

function loadChannels({ sources }) {
  channelSources = sources;
  const box = $("tv-channels");
  if (!sources.length) {
    box.replaceChildren(el("p", { class: "muted" }, "放送局が見つかりません"));
    return;
  }
  const cur = tvStatus && tvStatus.current && tvStatus.current.source;
  showChannelTab(sources.some((g) => g.source === cur) ? cur : sources[0].source);
}

function showChannelTab(source) {
  channelTab = source;
  const group = channelSources.find((g) => g.source === source);
  const tabs = el("div", { class: "tabs" }, ...channelSources.map((g) => {
    const b = el("button", { "data-tv": "tab", "data-source": g.source }, g.label);
    if (g.source === source) b.classList.add("current");
    return b;
  }));
  const list = el("div", { class: "row wrap channels" }, ...group.channels.map((c) =>
    el("button", { "data-tv": "channel", "data-uri": c.uri },
       el("span", { class: "num" }, c.dispNum || ""), c.title)));
  $("tv-channels").replaceChildren(tabs, list);
  markCurrentChannel(tvStatus && tvStatus.current && tvStatus.current.uri);
  if (tvStatus) renderTv(tvStatus);
}

function markCurrentChannel(uri) {
  for (const b of document.querySelectorAll('#tv-channels button[data-tv="channel"]')) {
    b.classList.toggle("current", b.dataset.uri === uri);
  }
}

function loadApps({ apps }) {
  const box = $("tv-apps");
  box.replaceChildren(...apps.map((a) =>
    el("button", { "data-tv": "app", "data-uri": a.uri }, a.title)));
  if (!apps.length) box.append(el("p", { class: "muted" }, "アプリが見つかりません"));
}

const SETTING_LABELS = {
  pictureMode: "画質モード", brightness: "明るさ", contrast: "コントラスト",
  color: "色の濃さ", hue: "色あい", sharpness: "シャープネス",
  colorTemperature: "色温度", autoLocalDimming: "ローカルディミング",
  lightSensor: "明るさセンサー", hdrMode: "HDR モード", colorSpace: "色空間",
  outputTerminal: "音の出力先",
};
const VALUE_LABELS = {
  on: "入", off: "切", auto: "自動", low: "弱", medium: "中", high: "強",
  standard: "スタンダード", vivid: "ダイナミック", cinema: "シネマ",
  speaker: "テレビのスピーカー", speaker_hdmi: "スピーカーと HDMI",
  hdmi: "HDMI（eARC/ARC）", audioSystem: "オーディオ機器",
};

function settingRow(kind, item) {
  const id = `set-${kind}-${item.target}`;
  const label = el("label", { for: id }, SETTING_LABELS[item.target] || item.target);
  const cands = item.candidate || [];
  const range = cands.find((c) => "min" in c && "max" in c);
  let control;
  if (range) {
    const out = el("output", {}, item.currentValue);
    const input = el("input", {
      type: "range", id, min: range.min, max: range.max, step: range.step || 1,
      value: item.currentValue, "data-setting": kind, "data-target": item.target,
    });
    input.addEventListener("input", () => { out.textContent = input.value; });
    control = el("div", { class: "range" }, input, out);
  } else {
    control = el("select", { id, "data-setting": kind, "data-target": item.target },
      ...cands.filter((c) => "value" in c).map((c) => {
        const o = el("option", { value: c.value }, VALUE_LABELS[c.value] || c.value);
        if (c.value === item.currentValue) o.selected = true;
        return o;
      }));
  }
  return el("div", { class: "setting" }, label, control);
}

function loadSettings({ picture, sound, errors }) {
  const box = $("tv-settings");
  box.replaceChildren();
  for (const [title, kind, items] of [["画質", "picture", picture], ["音質", "sound", sound]]) {
    const usable = items.filter((i) => i.isAvailable !== false && (i.candidate || []).length);
    if (!usable.length) continue;
    box.append(el("h3", {}, title), ...usable.map((i) => settingRow(kind, i)));
  }
  if (!box.children.length) box.append(el("p", { class: "muted" }, "変えられる設定がありません"));
  if (errors.length) box.append(el("p", { class: "error" }, errors.join(" / ")));
}

$("tv-settings").addEventListener("change", async (ev) => {
  const c = ev.target.closest("[data-setting]");
  if (!c) return;
  c.disabled = true;
  try {
    await api(`/api/tv/${c.dataset.setting}`, { target: c.dataset.target, value: c.value });
    showError($("tv-error"), "");
  } catch (e) {
    showError($("tv-error"), e.message);
  }
  // テレビ側の今の値で描き直す（画質モードを変えると他の値も変わる）
  try { loadSettings(await api("/api/tv/settings")); } catch (e) { showError($("tv-error"), e.message); }
  if (tvStatus) renderTv(tvStatus);
});

const REPEAT_LABELS = { none: "", daily: "毎日", weekly: "毎週", weekdays: "月〜金" };
const REC_STATUS = { notStarted: "録画していません", recording: "録画中" };

function loadRecordings({ status, schedules, errors }) {
  const box = $("tv-recordings");
  box.replaceChildren();
  if (status) box.append(el("p", { class: "muted" }, REC_STATUS[status] || status));
  if (schedules.length) {
    box.append(el("ul", { class: "recordings" }, ...schedules.map((r) => {
      const t = timeRange(r.startDateTime, r.durationSec);
      const repeat = REPEAT_LABELS[r.repeatType] ?? r.repeatType ?? "";
      return el("li", {},
        el("span", { class: "when" },
           [t && `${t.day} ${t.range}`, r.channelName, repeat].filter(Boolean).join("　")),
        r.title || "（題名なし）");
    })));
  } else {
    box.append(el("p", { class: "muted" }, "録画予約はありません"));
  }
  box.append(el("p", { class: "muted" }, "予約の追加や削除はテレビでしてください。"));
  if (errors.length) box.append(el("p", { class: "error" }, errors.join(" / ")));
}

// --- 起動 -------------------------------------------------------------

function startPolling() {
  stopPolling();
  refreshTv();
  pollTimer = setInterval(refreshTv, POLL_MS);
}
function stopPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
}

(async () => {
  const config = await api("/api/config");
  $("tv").hidden = !config.tv;
  $("empty").hidden = config.tv;
  $("tv-name").textContent = config.tvName;
  if (config.tv) {
    startPolling();
    // 画面を見ていない間はテレビに問い合わせない
    document.addEventListener("visibilitychange", () =>
      document.hidden ? stopPolling() : startPolling());
  }
})();
