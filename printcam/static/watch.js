import './player.js';
import {askAccess} from './ask.js';
import {keepAwake} from './awake.js';
import {startExtras, refreshExtras} from './extras.js';
import {makeGauge} from './gauge.js';
import {askWhenIdle} from './idle.js';
import {allowModel} from './model.js';
import {qualityButtons, TileVideo} from './quality.js';
import {syncPlayers} from './sync.js';

const $ = (id) => document.getElementById(id);
const STATE_TEXT = {
  connecting: 'Connecting…', live: 'Live', buffering: 'Catching up…',
  reconnecting: 'Reconnecting…', paused: 'Paused', error: 'Camera unavailable', frozen: 'Picture stuck, reconnecting…',
};
const guest = document.body.classList.contains('guest');  // here without a PIN, for a few minutes
let cameras = {};
let hasModel = true;
let active = [];
let videos = [];       // one TileVideo per camera on the page
let ended = false;
let off = false;       // owner switched the cameras off; the page waits and resumes by itself
let idle = false;      // paused because nobody answered "still watching?"
let current = null;    // the chosen view, restored when the cameras come back

function fmtDur(s) {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h ? `${h}h ${String(m).padStart(2, '0')}m` : `${m}m`;
}

// ---------- session ending / full ----------
function showNotice(title, text, btnText, action) {
  ended = true;
  notice(title, text, btnText, action);
}

function notice(title, text, btnText, action) {
  stopAll();
  $('watch').classList.add('hidden');
  $('leave').classList.add('hidden');
  $('settings').classList.add('hidden');
  for (const d of document.querySelectorAll('dialog[open]')) d.close();
  $('hello').textContent = '';
  $('notice-title').textContent = title;
  $('notice-text').textContent = text;
  const b = $('notice-btn');
  b.textContent = btnText;
  b.onclick = action;
  $('notice').classList.remove('hidden');
  b.focus();
}
const toLogin = () => location.replace('/');

let ask = null;        // a public visitor's "Request unlimited access"
let endsAt = 0;

// The public page explains what happens next, once nobody is halfway through asking for a PIN.
function visitOver() {
  ended = true;
  stopAll();
  $('guest-left').textContent = '0:00';
  if (!ask || !ask.open()) location.replace('/public');
}

function setLeft(seconds) {
  if (seconds != null) endsAt = Date.now() + seconds * 1000;
}

function countDown() {
  if (ended || !endsAt) return;
  const left = Math.max(0, Math.ceil((endsAt - Date.now()) / 1000));
  $('guest-left').textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
  if (!left) beatSoon();
}

function sessionEnded() {
  if (guest) return visitOver();
  showNotice('Your viewing session has ended',
    'The owner ended it, or the PIN was switched off or ran out. Ask for a new PIN if you want to keep watching.',
    'Enter a PIN', toLogin);
}

function camerasOff() {
  if (off || idle) return;
  off = true;
  notice('The cameras are off for now',
    "The owner has switched them off. Keep this page open and the picture comes back by itself when they're turned on again.",
    'Leave', leave);
}

function camerasOn() {
  off = false;
  $('notice').classList.add('hidden');
  $('watch').classList.remove('hidden');
  $('leave').classList.remove('hidden');
  $('settings').classList.remove('hidden');
  $('hello').textContent = hello;
  if (current) show(current); else buildViews();
  pollStatus();
  galleryJson = '';
  loadGallery();
  startExtras(cameras);
  refreshExtras();
}

// Leaves too, so the viewing spot is free for someone else.
function pauseIdle() {
  idle = true;
  navigator.sendBeacon('/api/leave?why=idle');
  notice('Paused to save data', "You didn't answer, so the video stopped. Pick up where the print is now whenever you like.",
    'Keep watching', resume);
}

async function resume() {
  if (!idle) return;
  idle = false;
  await beat();
  if (!ended && !off) camerasOn();
}

function full(limit) {
  showNotice('All viewing spots are taken',
    `Only ${limit} people can watch at once, so the home internet connection keeps up. Try again in a few minutes.`,
    'Try again', () => location.reload());
}

// ---------- cameras ----------
function buildViews() {
  const all = Object.keys(cameras);
  const options = Object.entries(cameras).map(([id, name]) => ({key: id, text: `${name} camera`, cams: [id]}));
  if (all.length > 1) options.push({key: 'both', text: all.length === 2 ? 'Both cameras' : 'All cameras', cams: all});
  if (hasModel) options.push({key: 'cams', text: all.length > 1 ? 'Cameras only' : 'Camera only', cams: all, noModel: true});
  const saved = localStorage.getItem('printcam-view-v2');
  // Phones start on one camera: two live streams at once is too much for many of them.
  const fallback = (matchMedia('(min-width: 900px)').matches && options.find((o) => o.key === 'both')) || options[0];
  const start = options.find((o) => o.key === saved) || fallback;
  $('views').classList.toggle('hidden', options.length < 2);
  for (const o of options) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn small';
    b.textContent = o.text;
    b.dataset.key = o.key;
    b.addEventListener('click', () => show(o));
    $('views').appendChild(b);
  }
  show(start);
}

function stopAll() {
  for (const v of videos) v.stop();
  videos = [];
  $('stage').replaceChildren();
  bars = {};
}

function show(option) {
  if (ended || off) return;
  current = option;
  localStorage.setItem('printcam-view-v2', option.key);
  for (const b of $('views').children) b.setAttribute('aria-pressed', String(b.dataset.key === option.key));
  stopAll();
  active = option.cams;
  allowModel(!option.noModel);
  $('stage').classList.toggle('both', option.cams.length > 1);
  $('stage').classList.toggle('many', option.cams.length > 2);
  for (const cam of option.cams) $('stage').appendChild(tile(cam));
  for (const v of videos) v.start();
  syncPlayers(videos.map((v) => v.player));
  beat();
}

function tile(cam) {
  const t = document.createElement('figure');
  t.className = 'tile';
  t.setAttribute('aria-label', `${cameras[cam]} camera`);

  const overlay = document.createElement('div');
  overlay.className = 'tile-overlay';
  overlay.textContent = `Connecting to the ${cameras[cam].toLowerCase()} camera…`;

  const bar = document.createElement('figcaption');
  bar.className = 'tile-bar';
  const name = document.createElement('span');
  name.className = 'tile-name';
  name.textContent = `${cameras[cam]} camera`;
  const right = document.createElement('span');
  right.className = 'row-actions';
  const st = document.createElement('span');
  st.className = 'cam-state';
  st.dataset.state = 'connecting';
  st.innerHTML = '<span class="dot" aria-hidden="true"></span><span class="txt"></span>';
  st.querySelector('.txt').textContent = STATE_TEXT.connecting;
  const fs = document.createElement('button');
  fs.type = 'button';
  fs.className = 'btn quiet small';
  fs.textContent = 'Full screen';
  fs.setAttribute('aria-label', `Show the ${cameras[cam].toLowerCase()} camera full screen`);
  right.append(st, fs);
  bar.append(name, right);

  const video = new TileVideo(t, cam, (state, hd) => {
    st.dataset.state = state;
    st.querySelector('.txt').textContent = state === 'live' && video.hasHd ? `Live ${hd ? 'HD' : 'SD'}` : STATE_TEXT[state] || state;
    overlay.classList.toggle('hidden', state === 'live' || state === 'buffering');
    // A dropped stream may mean the owner switched the cameras off: ask now rather than at the next beat.
    if (state === 'reconnecting' || state === 'error') beatSoon();
    if (state === 'reconnecting') overlay.textContent = 'Lost the picture. Reconnecting…';
    if (state === 'frozen') { overlay.textContent = 'The picture got stuck. Reconnecting…'; overlay.classList.remove('hidden'); }
    if (state === 'error') overlay.textContent = "This camera isn't sending a picture right now. Retrying…";
  });
  fs.addEventListener('click', () => {
    const v = video.player?.querySelector('video');
    if (t.requestFullscreen) t.requestFullscreen().catch(() => {});
    else if (v && v.webkitEnterFullscreen) v.webkitEnterFullscreen();
  });
  const g = makeGauge();
  bars[cam] = g;
  t.append(g.el, overlay, bar);
  drawBars();
  videos.push(video);
  return t;
}

// ---------- heartbeat ----------
function collectStats() {
  const out = {};
  for (const p of document.querySelectorAll('cam-player:not(.pending)')) {
    const cam = new URL(p.wsURL || 'ws://x/?src=').searchParams.get('src');
    const st = p.stats && p.stats();
    if (cam && st) out[cam] = st;
  }
  return out;
}

async function beat() {
  if (ended || idle) return;
  try {
    const r = await fetch('/api/heartbeat', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({cameras: active, playback: collectStats()}), credentials: 'same-origin',
    });
    if (r.status === 401) return sessionEnded();
    if (r.status === 429) return full((await r.json()).limit);
    if (r.status === 503) {
      if ((await r.json().catch(() => ({}))).error === 'maintenance') return location.reload();
      return camerasOff();
    }
    if (!r.ok) return;
    if (off) camerasOn();
    const b = await r.json();
    setLeft(b.left);
    $('viewer-count').textContent = b.viewers > 1 ? `${b.viewers} people watching` : "You're the only one watching";
  } catch { /* network blip: the next beat retries */ }
}

let lastSoon = 0;
function beatSoon() {
  if (Date.now() - lastSoon < 3000) return;
  lastSoon = Date.now();
  beat();
}

// ---------- print status ----------
const STATE_LINE = {
  printing: 'Printing now', paused: 'Paused', complete: 'Finished', cancelled: 'Cancelled',
  error: 'Stopped with an error', standby: 'Not printing',
};

// The bar on the camera picture. It stays full after a print finishes, until the next one starts.
let bars = {};
let lastStatus = {};
function drawBars() {
  const s = lastStatus;
  const on = s.available && ['printing', 'paused', 'complete'].includes(s.state);
  for (const [cam, g] of Object.entries(bars)) g.set(on ? s.gauges?.[cam] : null, s.state === 'complete' ? 1 : s.progress);
}

function renderStatus(s) {
  lastStatus = s;
  drawBars();
  const box = $('status');
  box.setAttribute('aria-busy', 'false');
  box.replaceChildren();
  const add = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; e.textContent = text; box.appendChild(e); return e; };

  if (!s.available) {
    add('p', 'state-line', "Print status isn't available right now. The cameras still work.");
    return;
  }
  if (s.state === 'standby' || (!s.file && !s.secret)) {
    add('h2', '', 'Nothing printing right now');
    add('p', 'state-line', 'The cameras stay live, so check back when a print is running.');
    return;
  }
  if (guest) {
    add('h2', '', STATE_LINE[s.state] || s.state);
  } else {
    add('p', 'state-line', STATE_LINE[s.state] || s.state);
    add('h2', '', s.secret ? 'Name hidden until you guess' : s.file);
  }
  const pct = Math.round((s.state === 'complete' ? 1 : s.progress) * 100);
  const prog = document.createElement('div');
  prog.className = 'progress';
  prog.innerHTML = '<div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-label="Print progress"><span></span></div><span class="pct"></span>';
  prog.querySelector('.bar').setAttribute('aria-valuenow', String(pct));
  prog.querySelector('.bar span').style.width = `${pct}%`;
  prog.querySelector('.pct').textContent = `${pct}%`;
  box.appendChild(prog);

  const facts = document.createElement('dl');
  facts.className = 'facts';
  const fact = (k, v) => { const d = document.createElement('div'); const dt = document.createElement('dt'); const dd = document.createElement('dd'); dt.textContent = k; dd.textContent = v; d.append(dt, dd); facts.appendChild(d); };
  fact('Running for', fmtDur(s.elapsed));
  if (s.state === 'printing') fact('Time left', s.eta ? `about ${fmtDur(s.eta)}` : 'working it out');
  if (s.layer && s.layers) fact('Layer', `${s.layer} of ${s.layers}`);
  fact('Nozzle', s.nozzle[1] ? `${s.nozzle[0]} / ${s.nozzle[1]} °C` : `${s.nozzle[0]} °C`);
  fact('Bed', s.bed[1] ? `${s.bed[0]} / ${s.bed[1]} °C` : `${s.bed[0]} °C`);
  box.appendChild(facts);
}

async function pollStatus() {
  if (ended || off || idle) return;
  try {
    const r = await fetch('/api/status', {credentials: 'same-origin'});
    if (r.status === 401) return sessionEnded();
    if (r.status === 503) return;  // cameras off: the heartbeat shows the notice
    renderStatus(await r.json());
  } catch {
    renderStatus({available: false});
  }
}

// ---------- print pictures ----------
const STAGES = [
  {key: 'start', name: 'Start', later: 'Taken at 3%'},
  {key: 'middle', name: 'Halfway', later: 'Taken at 50%'},
  {key: 'end', name: 'End', later: 'Taken when it finishes'},
];
const OUTCOME = {finished: 'Finished', cancelled: 'Cancelled', error: 'Stopped with an error'};
let galleryJson = '';

function renderGallery(p) {
  const box = $('gallery');
  if (!p || (!p.running && !p.shots.length)) { box.classList.add('hidden'); return; }
  $('gallery-title').textContent = p.running ? 'Pictures of this print' : 'Pictures of the last print';
  $('gallery-sub').textContent = p.running ? 'Taken automatically as it goes.'
    : `${p.file} · ${OUTCOME[p.outcome] || 'Ended'} ${p.ended_at ? fmtDay(p.ended_at) : ''}`.trim();
  const grid = $('gallery-stages');
  grid.replaceChildren();
  for (const s of STAGES) {
    const shots = p.shots.filter((x) => (s.key === 'end' ? x.stage === 'finish' || x.stage === 'stopped' : x.stage === s.key));
    const col = document.createElement('div');
    col.className = 'print-stage';
    const label = shots.length && shots[0].stage === 'stopped' ? 'When it stopped' : s.name;
    const name = document.createElement('p');
    name.className = 'stage-name';
    name.textContent = shots.length ? `${label}, ${Math.round(shots[0].progress * 100)}%` : label;
    col.appendChild(name);
    if (!shots.length) {
      const m = document.createElement('p');
      m.className = 'shot-missing';
      m.textContent = p.running ? s.later : 'No picture';
      col.appendChild(m);
    }
    for (const shot of shots) {
      const a = document.createElement('a');
      a.className = 'shot';
      a.href = `/api/shots/${shot.id}`;
      a.target = '_blank';
      a.rel = 'noopener';
      a.setAttribute('aria-label', `Open the ${shot.cam.toLowerCase()} camera picture full size`);
      const img = document.createElement('img');
      img.loading = 'lazy';
      img.src = a.href;
      img.alt = `${shot.cam} camera, ${label.toLowerCase()} of ${p.file || 'this print'}`;
      const cam = document.createElement('span');
      cam.className = 'shot-cam';
      cam.textContent = shot.cam;
      a.append(img, cam);
      col.appendChild(a);
    }
    grid.appendChild(col);
  }
  box.classList.remove('hidden');
}

const dayFmt = new Intl.DateTimeFormat(undefined, {weekday: 'short', day: 'numeric', month: 'short'});
const fmtDay = (ts) => `on ${dayFmt.format(new Date(ts * 1000))}`;

async function loadGallery() {
  if (guest || ended || off || idle) return;
  try {
    const r = await fetch('/api/print', {credentials: 'same-origin'});
    if (!r.ok) return;  // signed out or cameras off: the heartbeat handles those
    const json = await r.text();
    if (json === galleryJson) return;  // unchanged: don't reload the pictures
    galleryJson = json;
    renderGallery(JSON.parse(json).print);
  } catch { /* the next poll retries */ }
}

// ---------- start ----------
async function start() {
  const r = await fetch('/api/me', {credentials: 'same-origin'});
  if (!r.ok) return toLogin();
  const me = await r.json();
  cameras = me.cameras;
  qualityButtons($('quality'), me.hd);
  hasModel = me.model;
  hello = guest ? '' : `Watching as ${me.label}`;
  $('hello').textContent = hello;
  setInterval(beat, 10000);
  setInterval(pollStatus, 5000);
  setInterval(loadGallery, 30000);
  keepAwake();
  if (guest) {
    ask = askAccess($('guest-ask'), () => { if (ended) location.replace('/public'); });
    ask.check();
    setInterval(countDown, 1000);
  } else askWhenIdle(() => videos.length > 0, pauseIdle);
  // A guess or a change of mind shows or hides the print's name: don't wait for the next poll.
  document.addEventListener('gamechange', () => { pollStatus(); galleryJson = ''; loadGallery(); });
  await beat();
  if (ended || off) return;
  if (!current) buildViews();
  pollStatus();
  loadGallery();
  startExtras(cameras);
}

let hello = '';

async function leave() {
  ended = true;
  stopAll();
  await fetch(guest ? '/api/leave' : '/api/logout', {method: 'POST', credentials: 'same-origin'}).catch(() => {});
  toLogin();
}
$('leave').addEventListener('click', leave);
addEventListener('pagehide', () => { if (!ended) navigator.sendBeacon('/api/leave'); });

start();
