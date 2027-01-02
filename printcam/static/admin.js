import {makeGauge} from './gauge.js';

const $ = (id) => document.getElementById(id);
let publicUrl = '';
let logTab = 'views';
let cameras = [];

// ---------- formatting ----------
const dateFmt = new Intl.DateTimeFormat(undefined, {day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit'});
const when = (ts) => (ts ? dateFmt.format(new Date(ts * 1000)) : '');
function dur(s) {
  s = Math.max(0, Math.round(s || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  if (h) return `${h}h ${String(m).padStart(2, '0')}m`;
  if (m) return `${m}m ${String(sec).padStart(2, '0')}s`;
  return `${sec}s`;
}
function bytes(n) {
  n = n || 0;
  if (n >= 1e9) return `${(n / 1e9).toFixed(2)} GB`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)} MB`;
  return `${Math.round(n / 1e3)} KB`;
}

function toast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.classList.remove('hidden');
  clearTimeout(toast.tid);
  toast.tid = setTimeout(() => t.classList.add('hidden'), 3500);
}

async function api(path, body) {
  const opts = body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)};
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (r.status === 401) location.reload();  // signed out: the sign-in page takes over
  if (!r.ok) throw new Error(data.error || `Request failed (${r.status})`);
  return data;
}

// ---------- tables ----------
function table(container, headers, rows, emptyText) {
  const box = $(container);
  // Keep keyboard focus on the same control across the 5-second refresh.
  const focusKey = box.contains(document.activeElement) ? document.activeElement.dataset.key : null;
  if (!rows.length) {
    const p = document.createElement('p');
    p.className = 'empty';
    p.textContent = emptyText;
    box.replaceChildren(p);
    return;
  }
  const t = document.createElement('table');
  const thead = t.createTHead().insertRow();
  for (const h of headers) {
    const th = document.createElement('th');
    th.scope = 'col';
    th.textContent = h;
    thead.appendChild(th);
  }
  const body = t.createTBody();
  for (const cells of rows) {
    const tr = body.insertRow();
    for (const c of cells) {
      const td = tr.insertCell();
      if (c instanceof Node) td.appendChild(c);
      else if (c && typeof c === 'object') { td.textContent = c.text; if (c.cls) td.className = c.cls; }
      else td.textContent = c ?? '';
    }
  }
  box.replaceChildren(t);
  if (focusKey) box.querySelector(`[data-key="${CSS.escape(focusKey)}"]`)?.focus();
}

function pill(state) {
  const s = document.createElement('span');
  s.className = `state-pill ${state}`;
  s.textContent = {active: 'Active', expired: 'Expired', revoked: 'Revoked'}[state] || state;
  return s;
}

function button(text, cls, onClick, key) {
  const b = document.createElement('button');
  if (key) b.dataset.key = key;
  b.type = 'button';
  b.className = `btn small ${cls}`;
  b.textContent = text;
  b.addEventListener('click', onClick);
  return b;
}

// ---------- overview ----------
function renderLive(live) {
  table('live', ['Who', 'Device', 'IP address', 'Cameras', 'Watching for', 'Data used', ''],
    live.map((v) => [v.label, v.device, v.ip, v.cameras.join(', ') || 'Starting', {text: dur(v.seconds), cls: 'num'},
      {text: bytes(v.bytes), cls: 'num'},
      button('Remove', 'danger', async () => {
        if (!confirm(`Remove ${v.label} from the stream? ${v.guest ? 'They can come back in about an hour.' : 'Their PIN still works unless you revoke it too.'}`)) return;
        try { await api(`/api/live/${v.id}/kick`, {}); toast(`${v.label} was removed.`); refresh(); } catch (e) { toast(e.message); }
      }, `kick-${v.id}`)]),
    'Nobody is watching right now.');
}

function renderPins(pins) {
  table('pins', ['Who', 'PIN', 'Status', 'Expires', 'Last watched', 'Total watched', ''],
    pins.map((p) => {
      const actions = document.createElement('div');
      actions.className = 'row-actions';
      if (p.state === 'active') {
        actions.appendChild(button('Copy message', 'quiet', () => copy(shareText(p.pin, p.expires_at)), `copy-${p.id}`));
        actions.appendChild(button('Revoke', 'danger', async () => {
          if (!confirm(`Revoke the PIN for ${p.label}? Anyone using it is disconnected straight away. You can re-enable it later.`)) return;
          try { await api(`/api/pins/${p.id}/revoke`, {}); toast(`PIN for ${p.label} revoked.`); refresh(); } catch (e) { toast(e.message); }
        }, `revoke-${p.id}`));
      } else {
        const canEnable = p.state === 'revoked' && !(p.expires_at && p.expires_at * 1000 <= Date.now());
        if (canEnable) {
          actions.appendChild(button('Re-enable', 'quiet', async () => {
            try { await api(`/api/pins/${p.id}/enable`, {}); toast(`${p.label} can use the same PIN again.`); refresh(); } catch (e) { toast(e.message); }
          }, `enable-${p.id}`));
        }
        actions.appendChild(button('Remove', 'quiet', async () => {
          if (canEnable && !confirm(`Remove the PIN for ${p.label} for good? It can't be re-enabled after that.`)) return;
          try { await api(`/api/pins/${p.id}/delete`, {}); toast('PIN removed. Its history stays in the log.'); refresh(); } catch (e) { toast(e.message); }
        }, `delete-${p.id}`));
      }
      const watching = p.watching ? ` (watching now)` : '';
      return [p.label + watching, {text: p.pin, cls: 'num'}, pill(p.state), p.expires_at ? when(p.expires_at) : 'Never',
        p.last_watched ? when(p.last_watched) : 'Not yet', {text: p.view_count ? `${dur(p.watch_seconds)} over ${p.view_count} visit${p.view_count > 1 ? 's' : ''}` : '', cls: 'num'},
        actions];
    }),
    'No PINs yet. Create one above and send it to a friend.');
}

function renderPrintLine(s) {
  const el = $('print-line');
  if (!s || !s.available) { el.textContent = 'Printer status unavailable'; return; }
  el.textContent = s.state === 'printing' ? `Printing ${s.file}: ${Math.round(s.progress * 100)}%`
    : s.state === 'standby' ? 'Printer idle' : `Printer ${s.state}`;
}

async function refresh() {
  try {
    const o = await api('/api/overview');
    publicUrl = o.public_url;
    $('public-url').textContent = publicUrl.replace(/^https?:\/\//, '');
    if (document.activeElement !== $('limit')) $('limit').value = o.max_viewers;
    renderMaintenance(o.maintenance);
    renderAccess(o.cameras_off);
    renderModelAccess(o.model_hidden);
    renderPublic(o.public);
    liveCount = o.live.length;
    renderLive(o.live);
    renderPins(o.pins);
    renderPrintLine(o.status);
  } catch (e) {
    $('live').innerHTML = '';
    const p = document.createElement('p');
    p.className = 'empty';
    p.textContent = `Couldn't load the admin data: ${e.message}. Retrying.`;
    $('live').appendChild(p);
  }
}

// ---------- maintenance ----------
let inMaintenance = false;
function renderMaintenance(on) {
  inMaintenance = on;
  $('maintenance').dataset.off = String(on);
  $('h-maintenance').textContent = on ? 'Maintenance mode is on' : 'Maintenance mode is off';
  $('maintenance-text').textContent = on
    ? 'Viewers only see a page saying the 3D printer is under maintenance. This admin page still works. Open pages come back by themselves when you end it.'
    : 'Closes the whole viewer site, sign-in and public page included, and tells visitors the 3D printer is under maintenance.';
  $('maintenance-btn').textContent = on ? 'End maintenance' : 'Start maintenance';
  $('maintenance-btn').className = on ? 'btn' : 'btn quiet';
}

$('maintenance-btn').addEventListener('click', async () => {
  const on = !inMaintenance;
  if (on && liveCount && !confirm(`Start maintenance? ${liveCount === 1 ? 'The person' : `The ${liveCount} people`} watching now will lose the picture straight away.`)) return;
  const b = $('maintenance-btn');
  b.disabled = true;
  try {
    const r = await api('/api/maintenance', {on});
    renderMaintenance(r.maintenance);
    toast(r.maintenance ? 'Maintenance started. Viewers see the notice.' : 'Maintenance ended. The site is open again.');
    refresh();
    loadLog();
  } catch (e) { toast(e.message); } finally { b.disabled = false; }
});

// ---------- cameras on/off ----------
let camerasOff = false;
let liveCount = 0;

function renderAccess(off) {
  camerasOff = off;
  $('access').dataset.off = String(off);
  $('h-access').textContent = off ? 'Cameras are off' : 'Cameras are on';
  $('access-text').textContent = off
    ? 'Nobody can watch. PINs still work, and anyone who leaves the page open sees the picture again when you turn the cameras back on. The camera check below still works for you.'
    : inMaintenance ? 'Nobody can watch until you end maintenance.'
    : 'Anyone with an active PIN can watch. So can anyone at all, while the public page is on.';
  const b = $('access-btn');
  b.textContent = off ? 'Turn cameras on' : 'Turn cameras off';
  b.className = off ? 'btn' : 'btn danger';
}

$('access-btn').addEventListener('click', async () => {
  const turnOff = !camerasOff;
  if (turnOff && liveCount && !confirm(`Turn the cameras off? ${liveCount === 1 ? 'The person' : `The ${liveCount} people`} watching now will lose the picture straight away.`)) return;
  const b = $('access-btn');
  b.disabled = true;
  try {
    const r = await api('/api/access', {off: turnOff});
    renderAccess(r.cameras_off);
    toast(r.cameras_off ? 'Cameras are off. Nobody can watch.' : 'Cameras are back on.');
    refresh();
    loadLog();
  } catch (e) { toast(e.message); } finally { b.disabled = false; }
});

// ---------- 3D view on/off ----------
let modelHidden = false;
function renderModelAccess(hidden) {
  $('model-access').classList.toggle('hidden', hidden === null || hidden === undefined);
  modelHidden = Boolean(hidden);
  $('h-model').textContent = modelHidden ? '3D view is hidden' : '3D view is on';
  $('model-text').textContent = modelHidden
    ? 'Viewers only get the cameras, until you show it again.'
    : 'Viewers see the model being printed. Someone determined could copy its shape, so hide it for private prints.';
  $('model-btn').textContent = modelHidden ? 'Show 3D view' : 'Hide 3D view';
}
$('model-btn').addEventListener('click', async () => {
  $('model-btn').disabled = true;
  try {
    const r = await api('/api/model', {hidden: !modelHidden});
    renderModelAccess(r.model_hidden);
    toast(r.model_hidden ? '3D view hidden. Open pages drop it within 15 seconds.' : '3D view is back on.');
  } catch (e) { toast(e.message); } finally { $('model-btn').disabled = false; }
});

// ---------- public page ----------
let isPublic = false;
function renderPublic(p) {
  isPublic = p.on;
  $('h-public').textContent = p.on ? 'Public page is on' : 'Public page is off';
  const text = $('public-text');
  const what = `anyone can watch for ${p.minutes} minutes without a PIN, in SD, without the print's name`;
  if (p.on && !publicUrl) text.textContent = `At your viewer page's address with /public on the end, ${what}.`;
  else if (p.on) {
    const a = el('a', '', `${publicUrl.replace(/^https?:\/\//, '')}/public`);
    a.href = `${publicUrl}/public`;
    a.target = '_blank';
    a.rel = 'noopener';
    if (text.querySelector('a')?.href !== a.href) text.replaceChildren('At ', a, `, ${what}.`);
  } else text.textContent = `When it's on, ${what}.`;
  if (document.activeElement !== $('spots')) $('spots').value = p.spots;
  $('public-btn').textContent = p.on ? 'Turn public page off' : 'Turn public page on';
}
async function savePublic(change, done) {
  try {
    const r = await api('/api/public', change);
    toast(done(r));
    refresh();
    loadLog();
  } catch (e) { toast(e.message); }
}
$('public-btn').addEventListener('click', () => {
  if (!isPublic && !confirm('Turn the public page on? Anyone with the link can then see your cameras.')) return;
  savePublic({on: !isPublic}, (r) => (r.on ? 'The public page is on.' : 'The public page is off. Public visitors were disconnected.'));
});
$('spots-form').addEventListener('submit', (e) => {
  e.preventDefault();
  $('spots').blur();
  savePublic({spots: Number($('spots').value)}, (r) => `Public spots set to ${r.spots}.`);
});

// ---------- log ----------
const EVENT_TEXT = {
  maintenance_on: 'Maintenance started', maintenance_off: 'Maintenance ended',
  cameras_off: 'Cameras turned off', cameras_on: 'Cameras turned back on', print_deleted: 'Print pictures deleted',
  login_ok: 'Signed in', login_failed: 'Wrong PIN', login_expired: 'Expired PIN used', ip_locked: 'IP address locked out',
  viewer_limit: 'Turned away (viewer limit)', pin_created: 'PIN created', pin_revoked: 'PIN revoked', pin_enabled: 'PIN re-enabled', pin_removed: 'PIN removed',
  camera_report: 'Camera problem', camera_focus: 'Camera refocused', admin_login: 'Admin signed in', admin_login_failed: 'Wrong admin password', timelapse_failed: "Timelapse couldn't be made",
  access_asked: 'Asked for access', access_answered: 'Access request answered',
  request_new: 'Print request', request_answered: 'Request answered',
  viewer_removed: 'Viewer removed', setting_changed: 'Setting changed',
  stream_drop: 'Camera stream dropped', player_error: 'Player problem on their device',
};

const LOG_SHOWN = 10, LOG_MAX = 150;
let allLog = false;

/** Only the newest rows show until the button under the table is pressed. */
function trimLog() {
  const rows = [...document.querySelectorAll('#log tbody tr')];
  rows.forEach((r, i) => r.classList.toggle('hidden', !allLog && i >= LOG_SHOWN));
  $('log-more').classList.toggle('hidden', rows.length <= LOG_SHOWN);
  $('log-toggle').textContent = allLog ? 'Show fewer' : rows.length >= LOG_MAX ? `Show the last ${LOG_MAX}` : `Show all ${rows.length}`;
  $('log-toggle').setAttribute('aria-expanded', String(allLog));
}

$('log-toggle').addEventListener('click', () => {
  allLog = !allLog;
  trimLog();
  if (!allLog) $('h-log').scrollIntoView();
});

async function loadLog() {
  try {
    const l = await api('/api/log?limit=' + LOG_MAX);
    if (logTab === 'views') {
      table('log', ['Who', 'Started', 'Watched for', 'How it ended', 'Device', 'IP address', 'Cameras', 'Data used'],
        l.views.map((v) => [v.label, when(v.started_at), {text: dur((v.ended_at || v.last_seen) - v.started_at), cls: 'num'},
          v.live ? 'Still watching' : (v.end_reason || ''), v.device, v.ip, v.cameras.join(', '), {text: bytes(v.bytes), cls: 'num'}]),
        'No viewing sessions logged yet.');
    } else {
      table('log', ['When', 'What', 'Who', 'IP address', 'Details'],
        l.events.map((e) => [when(e.ts), EVENT_TEXT[e.kind] || e.kind, e.label || '', e.ip || '', e.detail || '']),
        'Nothing logged yet.');
    }
  } catch (e) {
    table('log', [], [], `Couldn't load the history: ${e.message}`);
  }
  trimLog();
}

for (const [id, tab] of [['tab-views', 'views'], ['tab-events', 'events']]) {
  $(id).addEventListener('click', () => {
    logTab = tab;
    allLog = false;
    $('tab-views').setAttribute('aria-selected', String(tab === 'views'));
    $('tab-events').setAttribute('aria-selected', String(tab === 'events'));
    loadLog();
  });
}

// ---------- create PIN ----------
function shareText(pin, expiresAt) {
  const until = expiresAt ? ` It works until ${when(expiresAt)}.` : '';
  return `Watch my 3D printer live at ${publicUrl} with PIN ${pin}.${until}`;
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast('Message copied.');
  } catch {
    toast("Couldn't copy here. Select the text and copy it by hand.");
  }
}

$('create-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('create-error').textContent = '';
  const label = $('label').value.trim();
  if (!label) { $('create-error').textContent = "Add a name so you know who the PIN is for."; $('label').focus(); return; }
  const btn = e.submitter;
  btn.disabled = true;
  try {
    const r = await api('/api/pins', {label, length: Number($('length').value), expires_in: $('expires').value ? Number($('expires').value) : null});
    $('new-pin-for').textContent = `New PIN for ${r.label}`;
    $('new-pin-value').textContent = r.pin;
    $('share-text').textContent = shareText(r.pin, r.expires_at);
    $('new-pin').classList.remove('hidden');
    $('copy').onclick = () => copy($('share-text').textContent);
    $('label').value = '';
    refresh();
    loadLog();
  } catch (err) {
    $('create-error').textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

$('limit-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    const r = await api('/api/settings', {max_viewers: Number($('limit').value)});
    toast(`Viewer limit set to ${r.max_viewers}.`);
    $('limit').blur();
  } catch (err) { toast(err.message); }
});

// ---------- print pictures ----------
const STAGES = [
  {key: 'start', name: 'Start', later: 'Taken at 3%'},
  {key: 'middle', name: 'Halfway', later: 'Taken at 50%'},
  {key: 'end', name: 'End', later: 'Taken when it finishes'},
];
const OUTCOME_TEXT = {finished: 'Finished', cancelled: 'Cancelled', error: 'Stopped with an error',
  interrupted: 'Replaced by another print', ended: 'Ended'};
let printsJson = '';
const PRINTS_SHOWN = 6;
let allPrints = false;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function printCard(p, camNames) {
  const card = el('article', 'panel print-card');
  const head = el('div', 'print-head');
  const title = el('div', 'print-title');
  title.append(el('h3', '', p.file));
  const running = p.ended_at == null;
  const length = dur((p.ended_at || Date.now() / 1000) - p.started_at);
  title.append(el('p', 'muted', `${when(p.started_at)} · ${running ? `running for ${length}` : length} · ${running ? 'Printing now' : (OUTCOME_TEXT[p.outcome] || p.outcome)}`));
  head.append(title);
  if (!running) {
    head.append(button('Delete', 'danger', async () => {
      if (!confirm(`Delete the pictures and timelapses of ${p.file}? This can't be undone.`)) return;
      try { await api(`/api/prints/${p.id}/delete`, {}); toast('Pictures deleted.'); loadPrints(); } catch (e) { toast(e.message); }
    }, `del-print-${p.id}`));
  }
  card.append(head);

  const grid = el('div', 'print-stages');
  for (const s of STAGES) {
    const shots = p.shots.filter((x) => (s.key === 'end' ? x.stage === 'finish' || x.stage === 'stopped' : x.stage === s.key));
    const col = el('div', 'print-stage');
    const label = shots.length && shots[0].stage === 'stopped' ? 'When it stopped' : s.name;
    col.append(el('p', 'stage-name', shots.length ? `${label}, ${Math.round(shots[0].progress * 100)}% · ${when(shots[0].ts)}` : label));
    if (!shots.length) col.append(el('p', 'shot-missing', running ? s.later : 'No picture taken'));
    for (const name of camNames) {
      const shot = shots.find((x) => x.cam === name);
      if (!shot) continue;
      const a = el('a', 'shot');
      a.href = `/api/shots/${shot.id}`;
      a.target = '_blank';
      a.rel = 'noopener';
      const img = el('img');
      img.loading = 'lazy';
      img.src = a.href;
      img.alt = `${name} camera, ${label.toLowerCase()} of ${p.file}`;
      a.append(img, el('span', 'shot-cam', name));
      a.setAttribute('aria-label', `Open the ${name.toLowerCase()} camera picture full size`);
      col.append(a);
    }
    grid.append(col);
  }
  card.append(grid);
  if (p.timelapses.length) {
    const list = el('div', 'row-actions');
    for (const t of p.timelapses) {
      const a = el('a', 'btn quiet small', `${t.cam} timelapse, ${Math.round(t.seconds)}s (${bytes(t.bytes)})`);
      a.href = `/api/timelapse/${t.id}`;
      a.target = '_blank';
      a.rel = 'noopener';
      list.append(a);
    }
    card.append(list);
  }
  return card;
}

/** The button under the list: only the newest prints show until it's pressed. */
function printsToggle(cards) {
  const row = el('div', 'row-actions');
  const show = () => {
    cards.forEach((c, i) => c.classList.toggle('hidden', !allPrints && i >= PRINTS_SHOWN));
    b.textContent = allPrints ? 'Show fewer' : `Show all ${cards.length} prints`;
    b.setAttribute('aria-expanded', allPrints);
  };
  const b = button('', 'quiet', () => {
    allPrints = !allPrints;
    show();
    if (!allPrints) $('h-prints').scrollIntoView();
  });
  b.dataset.key = 'prints-toggle';
  show();
  row.appendChild(b);
  return row;
}

async function loadPrints() {
  const box = $('prints');
  try {
    const r = await api('/api/prints');
    const json = JSON.stringify(r);
    if (json === printsJson) return;  // unchanged: don't rebuild under the user's focus
    printsJson = json;
    const focusKey = box.contains(document.activeElement) ? document.activeElement.dataset.key : null;
    if (!r.prints.length) {
      box.replaceChildren(el('p', 'empty panel', 'No prints recorded yet. Pictures appear here from the next print you start.'));
      return;
    }
    const cards = r.prints.map((p) => printCard(p, r.cameras));
    box.replaceChildren(...cards);
    if (cards.length > PRINTS_SHOWN) box.appendChild(printsToggle(cards));
    if (focusKey) box.querySelector(`[data-key="${CSS.escape(focusKey)}"]`)?.focus();
  } catch (e) {
    printsJson = '';
    box.replaceChildren(el('p', 'empty panel', `Couldn't load the print pictures: ${e.message}. Retrying.`));
  }
}

// ---------- progress bar on the picture ----------
let gauges = {};
const STARTER = {x1: .24, y1: .8, x2: .24, y2: .25, w: .03};

/** Drag the two ends (or use the arrow keys) to line the bar up with the printer. */
function gaugeTools(cam, pic) {
  const tools = el('div', 'gauge-tools');
  const live = makeGauge();
  pic.appendChild(live.el);
  let place = null;
  const draw = () => live.set(place, .6);

  const closed = (focus) => {
    place = null;
    draw();
    for (const h of pic.querySelectorAll('.gauge-end')) h.remove();
    const open = button(gauges[cam] ? 'Move progress bar' : 'Add progress bar', 'quiet', edit);
    const row = el('div', 'row-actions');
    row.appendChild(open);
    tools.replaceChildren(row);
    if (focus) open.focus();
  };

  const save = async (value, done) => {
    try {
      await api(`/api/gauge/${cam}`, {place: value});
      gauges[cam] = value;
      toast(done);
      closed(true);
    } catch (e) { toast(e.message); }
  };

  const end = (name, kx, ky) => {
    const h = el('button', 'gauge-end');
    h.type = 'button';
    h.setAttribute('aria-label', `${name} of the bar. Drag it, or use the arrow keys.`);
    const put = (x, y) => {
      place[kx] = Math.min(1, Math.max(0, x));
      place[ky] = Math.min(1, Math.max(0, y));
      h.style.left = `${place[kx] * 100}%`;
      h.style.top = `${place[ky] * 100}%`;
      draw();
    };
    h.addEventListener('pointerdown', (e) => { h.setPointerCapture(e.pointerId); e.preventDefault(); h.focus(); });
    h.addEventListener('pointermove', (e) => {
      if (!h.hasPointerCapture(e.pointerId)) return;
      const box = pic.getBoundingClientRect();
      put((e.clientX - box.left) / box.width, (e.clientY - box.top) / box.height);
    });
    h.addEventListener('keydown', (e) => {
      const step = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[e.key];
      if (!step) return;
      e.preventDefault();
      const by = e.shiftKey ? .02 : .003;
      put(place[kx] + step[0] * by, place[ky] + step[1] * by);
    });
    pic.appendChild(h);
    put(place[kx], place[ky]);
    return h;
  };

  function edit() {
    place = {...(gauges[cam] || STARTER)};
    const first = end('Bottom', 'x1', 'y1');
    end('Top', 'x2', 'y2');
    const label = el('label', '', 'Width');
    const range = document.createElement('input');
    Object.assign(range, {type: 'range', min: .008, max: .1, step: .001, value: place.w});
    range.addEventListener('input', () => { place.w = Number(range.value); draw(); });
    label.appendChild(range);
    const row = el('div', 'row-actions');
    row.append(button('Save', '', () => save(place, 'Progress bar saved. Viewers see it while a print runs.')),
      ...(gauges[cam] ? [button('Remove bar', 'danger', () => save(null, 'Progress bar removed.'))] : []),
      button('Cancel', 'quiet', () => closed(true)));
    tools.replaceChildren(el('p', 'muted', 'Drag the two circles to the bottom and top of where the bar should go. It shows 60% as an example.'), label, row);
    first.focus({preventScroll: true});
  }
  closed();
  return tools;
}

// ---------- camera check ----------
function buildCams(names) {
  cameras = Object.entries(names).map(([id, name]) => [id, `${name} camera`]);
  for (const [id, name] of cameras) {
    const f = document.createElement('figure');
    const img = document.createElement('img');
    img.alt = `Latest picture from the ${name.toLowerCase()}`;
    img.dataset.cam = id;
    const cap = document.createElement('figcaption');
    cap.textContent = name;
    img.addEventListener('error', () => { cap.textContent = `${name}: no picture right now`; });
    img.addEventListener('load', () => { cap.textContent = `${name}, ${new Date().toLocaleTimeString()}`; });
    const actions = document.createElement('div');
    actions.className = 'row-actions';
    actions.dataset.actions = id;
    const pic = el('div', 'cam-pic');
    pic.appendChild(img);
    f.append(pic, cap, actions, gaugeTools(id, pic));
    $('cams').appendChild(f);
  }
  refreshCams();
}
function refreshCams() {
  for (const img of $('cams').querySelectorAll('img')) img.src = `/api/snapshot/${img.dataset.cam}?t=${Date.now()}`;
}

// ---------- camera problems, requests, guesses ----------
let inboxJson = '';

function camActions(cam, key) {
  const out = [];
  if (cam.autofocus) {
    out.push(button('Autofocus', 'quiet', async (e) => {
      const b = e.currentTarget;
      b.disabled = true;
      try { await api(`/api/focus/${cam.id}`, {}); toast(`${cam.name} camera is refocusing.`); setTimeout(refreshCams, 6000); }
      catch (err) { toast(err.message); } finally { b.disabled = false; }
    }, `${key}-focus-${cam.id}`));
  }
  if (cam.power) {
    const a = el('a', 'btn quiet small', 'Open power control');
    a.href = cam.power;
    a.target = '_blank';
    a.rel = 'noopener';
    a.dataset.key = `${key}-power-${cam.id}`;
    out.push(a);
  }
  return out;
}

function reportCard(r, cam) {
  const card = el('article', 'panel print-card');
  const text = el('div', 'print-title');
  text.append(el('h3', '', `${r.cam_name} camera is ${r.text}`));
  text.append(el('p', 'muted', `Reported by ${r.label}, ${when(r.last_at)}${r.times > 1 ? `, ${r.times} reports` : ''}${r.action ? `. PrintCam: ${r.action}` : ''}`));
  const actions = el('div', 'row-actions');
  actions.append(...camActions(cam, `rep${r.id}`), button('Mark fixed', '', async () => {
    try { await api(`/api/reports/${r.id}/resolve`, {}); loadInbox(); } catch (e) { toast(e.message); }
  }, `fixed-${r.id}`));
  card.append(text, actions);
  return card;
}

const REQUEST_STATE = {new: 'New', approved: 'Approved', declined: 'Declined', printed: 'Printed'};
function requestRow(r) {
  const what = el('div', 'request-what');
  what.append(el('strong', '', r.title));
  if (r.link) {
    const a = el('a', '', r.link);
    a.href = r.link;  // the server only stores http(s) links
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    what.append(a);
  }
  if (r.note) what.append(el('span', 'muted', r.note));
  if (r.reply) what.append(el('span', 'muted', `You replied: ${r.reply}`));
  const actions = el('div', 'row-actions');
  const act = (text, cls, state, ask) => actions.append(button(text, cls, async () => {
    let reply;
    if (ask) {
      reply = prompt(ask);
      if (reply === null) return;
    }
    if (state === 'deleted' && !confirm(`Delete the request for ${r.title}?`)) return;
    try { await api(`/api/requests/${r.id}`, {state, reply}); loadInbox(); loadLog(); } catch (e) { toast(e.message); }
  }, `req-${state}-${r.id}`));
  if (r.state === 'new') {
    act('Approve', '', 'approved', `Message for ${r.label} (optional):`);
    act('Decline', 'danger', 'declined', `Reason for ${r.label} (optional):`);
  } else {
    if (r.state === 'approved') act('Mark printed', '', 'printed');
    act('Delete', 'quiet', 'deleted');
  }
  const state = el('span', `state-pill ${r.state === 'approved' || r.state === 'printed' ? 'active' : ''}`, REQUEST_STATE[r.state] || r.state);
  return [what, r.label, when(r.created_at), state, actions];
}

let guessPrint = null;
function renderGuesses(g) {
  $('guess-section').classList.toggle('hidden', !g);
  if (!g) return;
  $('guess-note').textContent = `${g.file}. ${g.words.length ? `Counts as right: ${g.words.join(', ')}.` : "The file name doesn't say what it is, so add an answer below."}`;
  // Don't overwrite an answer that's being typed; a new print starts with its own.
  if (guessPrint !== g.print || document.activeElement !== $('answers')) $('answers').value = g.extra;
  guessPrint = g.print;
  table('guesses', ['Name', 'Guess', 'When', 'Result', ''], g.rows.map((x) => {
    const mark = (text, right) => button(text, 'quiet', async () => {
      try { await api(`/api/prints/${g.print}/guesses/${x.pin_id}`, {right}); loadInbox(); } catch (e) { toast(e.message); }
    }, `mark-${right}-${x.pin_id}`);
    const actions = el('div', 'row-actions');
    if (x.right !== true) actions.append(mark('Mark right', true));
    if (x.right !== false) actions.append(mark('Mark wrong', false));
    const result = x.right === null ? 'Needs checking' : x.won ? 'Right, winning' : x.right ? 'Right' : 'Wrong';
    return [x.name, x.guess, when(x.at), `${result}${x.marked ? ' (your mark)' : ''}`, actions];
  }), 'No guesses on this print yet.');
}
$('answers-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('answers-save').disabled = true;
  try {
    await api(`/api/prints/${guessPrint}/answers`, {extra: $('answers').value});
    $('answers').blur();
    toast('Answers saved.');
    await loadInbox();
  } catch (err) { toast(err.message); } finally { $('answers-save').disabled = false; }
});

// ---------- people asking for a PIN ----------
const ASK_STATE = {new: 'Waiting', approved: 'Approved', declined: 'Declined'};
function askRow(a) {
  const actions = el('div', 'row-actions');
  const act = (text, cls, body, done) => button(text, cls, async () => {
    try { await api(`/api/ask/${a.id}`, body()); toast(done); loadInbox(); refresh(); loadLog(); } catch (e) { toast(e.message); }
  }, `ask-${text}-${a.id}`);
  if (a.state === 'new') {
    const time = $('expires').cloneNode(true);
    time.id = `ask-time-${a.id}`;
    time.dataset.key = time.id;
    time.value = '604800';
    time.setAttribute('aria-label', `How long ${a.name}'s PIN works`);
    actions.append(time, act('Approve', '', () => ({state: 'approved', expires_in: time.value ? Number(time.value) : null}), `${a.name} sees the PIN in the browser they asked from.`),
      act('Decline', 'quiet', () => ({state: 'declined'}), 'Declined.'));
  } else {
    if (a.pin) actions.append(button('Copy message', 'quiet', () => copy(shareText(a.pin, a.expires_at)), `ask-copy-${a.id}`));
    actions.append(act('Delete', 'danger', () => ({state: 'deleted'}), 'Request deleted.'));
  }
  return [a.name, a.contact || '', a.message || '', when(a.created_at), ASK_STATE[a.state] || a.state, actions];
}

async function loadInbox() {
  try {
    const d = await api('/api/inbox');
    const json = JSON.stringify(d);
    if (json === inboxJson) return;  // unchanged: keep focus and scroll where they are
    inboxJson = json;
    const waiting = d.reports.length + d.asks.filter((a) => a.state === 'new').length + d.requests.filter((r) => r.state === 'new').length;
    document.title = waiting ? `(${waiting}) PrintCam admin` : 'PrintCam admin';

    const focusKey = document.activeElement?.dataset?.key;
    $('problems').classList.toggle('hidden', !d.reports.length);
    $('problem-cards').replaceChildren(...d.reports.map((r) => reportCard(r, d.cameras.find((c) => c.id === r.cam) || {})));
    $('asks-section').classList.toggle('hidden', !d.asks.length);
    table('asks', ['Who', 'Contact', 'Message', 'Sent', 'Status', ''], d.asks.map(askRow), '');
    table('requests', ['What', 'Who', 'Sent', 'Status', ''], d.requests.map(requestRow),
      'No requests yet. Friends can send one from the watch page.');
    for (const c of d.cameras) document.querySelector(`[data-actions="${c.id}"]`)?.replaceChildren(...camActions(c, 'check'));

    renderGuesses(d.guess);
    if (focusKey) document.querySelector(`[data-key="${CSS.escape(focusKey)}"]`)?.focus();
  } catch (e) {
    inboxJson = '';
    table('requests', [], [], `Couldn't load requests and camera problems: ${e.message}. Retrying.`);
  }
}

$('logout').addEventListener('click', async () => {
  await api('/api/logout', {}).catch(() => {});
  location.reload();
});
// The camera boxes come first: the inbox adds its buttons to them.
Promise.all([api('/api/overview'), api('/api/gauges')]).then(([o, g]) => { gauges = g; buildCams(o.cameras); }).catch((e) => toast(e.message)).finally(loadInbox);
setInterval(loadInbox, 10000);
refresh();
loadLog();
setInterval(refresh, 5000);
setInterval(loadLog, 20000);
loadPrints();
setInterval(loadPrints, 30000);
setInterval(refreshCams, 15000);
