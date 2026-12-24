// Everything on the watch page besides video, status and pictures:
// reactions, guess the model, timelapses, print requests, camera problems.
import {startModel, setModel, moveHead} from './model.js';

const $ = (id) => document.getElementById(id);
const REACTIONS = [
  ['fire', '🔥', 'Fire'], ['love', '😍', 'Love it'], ['wow', '🤯', 'Mind blown'],
  ['clap', '👏', 'Applause'], ['laugh', '😂', 'Funny'], ['scream', '😱', 'Oh no'],
];
const calm = matchMedia('(prefers-reduced-motion: reduce)');
let cameras = {};
let started = false;
let last = '';
let autofocus = [];
let source = null;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
function toast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.classList.remove('hidden');
  clearTimeout(toast.tid);
  toast.tid = setTimeout(() => t.classList.add('hidden'), 5000);
}
function showError(id, msg) {
  $(id).textContent = msg;
  $(id).classList.toggle('hidden', !msg);
}
async function post(path, body) {
  let r;
  try {
    r = await fetch(path, {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  } catch { throw new Error("That didn't send. Check your connection and try again."); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || "That didn't work. Reload the page and try again.");
  return data;
}
const visible = () => !$('watch').classList.contains('hidden');

// ---------- reactions ----------
function buildReactions() {
  for (const [kind, face, name] of REACTIONS) {
    const b = el('button', 'btn react');
    b.type = 'button';
    b.dataset.kind = kind;
    b.dataset.name = name;
    const f = el('span', 'face', face);
    f.setAttribute('aria-hidden', 'true');
    b.append(f, el('span', 'n'));
    b.addEventListener('click', async () => {
      try { await post('/api/react', {kind}); } catch (e) { toast(e.message); }
    });
    $('reactions').append(b);
  }
  setCounts({});
}
function setCounts(counts) {
  for (const b of $('reactions').children) {
    const n = counts[b.dataset.kind] || 0;
    b.dataset.n = n;
    b.querySelector('.n').textContent = n || '';
    b.setAttribute('aria-label', n ? `${b.dataset.name}, sent ${n} time${n > 1 ? 's' : ''}` : b.dataset.name);
  }
}
function arrived(kind) {
  const found = REACTIONS.find((r) => r[0] === kind);
  const b = $('reactions').querySelector(`[data-kind="${kind}"]`);
  if (!found || !b) return;
  const counts = Object.fromEntries([...$('reactions').children].map((x) => [x.dataset.kind, Number(x.dataset.n)]));
  counts[kind] += 1;
  setCounts(counts);
  // The rise shows friends the reaction happened; without motion the count alone does.
  if (calm.matches || document.hidden || $('floats').childElementCount > 30) return;
  const f = el('span', 'float', found[1]);
  f.style.left = `${8 + Math.random() * 84}%`;
  f.addEventListener('animationend', () => f.remove());
  $('floats').append(f);
}
function listen() {
  if (source && source.readyState !== EventSource.CLOSED) return;
  source = new EventSource('/api/events');
  source.onmessage = (e) => { const m = JSON.parse(e.data); if (m.react) arrived(m.react); else if (m.head) moveHead(m); };
}

// ---------- guess the model ----------
const verdict = (right) => (right === null ? 'The owner will check it' : right ? 'Right' : 'Not this time');
function renderGuess(g, game) {
  // Not playing means no game on the page at all.
  const show = g && game.choice && (g.open || g.board.length);
  $('guess').classList.toggle('hidden', !show);
  if (!show) return;
  $('guess-form').classList.toggle('hidden', !g.open || Boolean(g.mine) || game.wait);
  const others = `${g.count} ${g.count === 1 ? 'guess' : 'guesses'} so far`;
  $('guess-sub').textContent = g.open
    ? `${g.mine ? `You said "${g.mine.guess}". ${verdict(g.mine.right)}.` : game.wait ? "You've already seen this print, so you can guess from the next one."
      : "The first right guess wins. You get one guess and can't change it."} Everyone's guesses appear when the print is halfway. ${others}.`
    : `It's ${g.file}. ${g.board.some((x) => x.won) ? 'The first right guess wins.' : g.board.some((x) => x.right === null) ? 'The owner still has to check the guesses.' : 'Nobody got it this time.'}`;
  $('guess-board').replaceChildren(...g.board.map((x) => {
    const li = el('li', x.won ? 'won' : '');
    li.append(el('span', 'who', x.name + (x.me ? ' (you)' : '')), el('span', 'said', x.guess));
    if (x.wins) li.append(el('span', 'muted', `${x.wins} win${x.wins > 1 ? 's' : ''}`));
    li.append(el(x.won ? 'strong' : 'span', 'when', x.won ? 'Winner' : verdict(x.right)));
    return li;
  }));
}

// ---------- playing or not ----------
let game = null;
let canGuess = false;
function renderGame(next, g) {
  const before = game;
  game = next;
  canGuess = Boolean(g && g.open);
  const sw = $('game-switch');
  if (!sw.disabled) sw.checked = game.choice === true;
  $('game-help').textContent = game.wait ? "You're in from the next print. You've already seen this one, so you can't guess on it."
    : game.locked ? "This print's name and 3D model are hidden until you guess or it's halfway. If you turn this off now, you can't guess on this print."
      : game.choice ? "Each print's name and 3D model stay hidden until you guess or the print is halfway."
        : canGuess ? 'You see everything straight away. If you turn this on now, you can guess from the next print.'
          : 'You see everything straight away, but you can\'t guess.';
  if (before && (before.locked !== game.locked || before.choice !== game.choice)) document.dispatchEvent(new Event('gamechange'));
  ask();
}
function ask() {
  const d = $('game-ask');
  if (!game || game.choice !== null || !visible()) { if (d.open) d.close(); return; }
  if (!d.open) d.showModal();
}
async function choose(playing) {
  const controls = [$('game-switch'), $('ask-yes'), $('ask-no')];
  const errorId = $('game-ask').open ? 'ask-error' : 'game-error';
  showError(errorId, '');
  for (const c of controls) c.disabled = true;
  try {
    await post('/api/game', {playing});
    last = '';
  } catch (e) {
    showError(errorId, e.message);
  }
  for (const c of controls) c.disabled = false;
  $('game-switch').checked = Boolean(game && game.choice);
  await refreshExtras();
}

// ---------- timelapse ----------
let shownVideos = '';
function renderTimelapse(t) {
  $('timelapse').classList.toggle('hidden', !t);
  const key = JSON.stringify(t);
  if (key === shownVideos) return;  // don't restart a video that's playing
  shownVideos = key;
  $('timelapse-videos').replaceChildren();
  if (!t) return;
  $('timelapse-sub').textContent = t.file;
  for (const v of t.videos) {
    const f = el('figure');
    const video = el('video');
    video.controls = true;
    video.preload = 'none';
    video.playsInline = true;
    video.poster = `/api/timelapse/${v.id}/poster`;
    video.src = `/api/timelapse/${v.id}`;
    video.setAttribute('aria-label', `${v.cam} camera timelapse of ${t.file}`);
    const cap = el('figcaption');
    const a = el('a', '', `Download (${(v.bytes / 1e6).toFixed(1)} MB)`);
    a.href = `/api/timelapse/${v.id}?download`;
    a.setAttribute('aria-label', `Download the ${v.cam.toLowerCase()} camera timelapse, ${(v.bytes / 1e6).toFixed(1)} megabytes`);
    cap.append(el('span', '', `${v.cam} camera, ${Math.round(v.seconds)} seconds`), a);
    f.append(video, cap);
    $('timelapse-videos').append(f);
  }
}

// ---------- print requests ----------
const REQUEST_STATE = {new: 'Waiting for an answer', approved: 'Approved', declined: 'Declined', printed: 'Printed'};
function renderRequests(list) {
  $('request-list').replaceChildren(...list.map((r) => {
    const li = el('li');
    li.append(el('span', 'who', r.title), el('span', `state-pill ${r.state === 'approved' || r.state === 'printed' ? 'active' : ''}`, REQUEST_STATE[r.state] || r.state));
    if (r.reply) li.append(el('p', 'muted', `Owner: ${r.reply}`));
    return li;
  }));
}

// ---------- loading ----------
export async function refreshExtras() {
  if (!started || !visible() || document.hidden) return;
  listen();
  try {
    const r = await fetch('/api/extras', {credentials: 'same-origin'});
    if (!r.ok) return;  // signed out or cameras off: the heartbeat handles those
    const text = await r.text();
    if (text === last) return ask();
    last = text;
    const d = JSON.parse(text);
    autofocus = d.autofocus;
    setCounts(d.reactions);
    renderGuess(d.guess, d.game);
    renderGame(d.game, d.guess);
    renderTimelapse(d.timelapse);
    renderRequests(d.requests);
    setModel(d.model);
  } catch { /* the next poll retries */ }
}

async function submit(button, errorId, work) {
  showError(errorId, '');
  button.disabled = true;
  try { await work(); last = ''; refreshExtras(); } catch (e) { showError(errorId, e.message); } finally { button.disabled = false; }
}

export function startExtras(cams) {
  if (started) return;
  started = true;
  cameras = cams;
  buildReactions();
  startModel();

  $('ask-form').addEventListener('submit', (e) => { e.preventDefault(); choose(true); });
  $('ask-no').addEventListener('click', () => choose(false));
  $('game-ask').addEventListener('close', ask);  // it needs an answer, so Escape brings it back
  $('game-switch').addEventListener('change', (e) => choose(e.target.checked));
  const menu = $('settings');
  document.addEventListener('click', (e) => { if (!menu.contains(e.target)) menu.open = false; });
  menu.addEventListener('keydown', (e) => { if (e.key === 'Escape' && menu.open) { menu.open = false; menu.querySelector('summary').focus(); } });
  $('go-guess').addEventListener('click', () => {
    $('guess').scrollIntoView({behavior: calm.matches ? 'auto' : 'smooth', block: 'center'});
    ($('guess-name').value ? $('guess-text') : $('guess-name')).focus({preventScroll: true});
  });

  $('guess-name').value = localStorage.getItem('printcam-name') || '';
  $('guess-form').addEventListener('submit', (e) => {
    e.preventDefault();
    submit($('guess-btn'), 'guess-error', async () => {
      const name = $('guess-name').value.trim();
      const mine = await post('/api/guess', {name, guess: $('guess-text').value});
      localStorage.setItem('printcam-name', name);
      $('guess-text').value = '';
      toast(mine.right === null ? 'Guess saved. The owner will check it.' : mine.right ? "That's right!" : 'Not this time. The name and model are showing now.');
    });
  });

  $('request-form').addEventListener('submit', (e) => {
    e.preventDefault();
    submit($('req-btn'), 'req-error', async () => {
      await post('/api/requests', {title: $('req-title').value, link: $('req-link').value, note: $('req-note').value});
      $('request-form').reset();
      toast('Request sent.');
    });
  });

  const dialog = $('problem');
  for (const [id, name] of Object.entries(cameras)) {
    const l = el('label'), i = el('input');
    i.type = 'radio'; i.name = 'cam'; i.value = id; i.required = true;
    l.append(i, ` ${name}`);
    $('problem-cams').append(l);
  }
  const hint = () => {
    const f = new FormData($('problem-form'));
    $('problem-hint').textContent = f.get('problem') === 'blurry' && autofocus.includes(f.get('cam'))
      ? 'Sending this refocuses the camera. The picture may blur for a few seconds, for everyone.'
      : 'This lets the owner know.';
  };
  $('problem-form').addEventListener('change', hint);
  $('problem-btn').addEventListener('click', () => { $('problem-form').reset(); showError('problem-error', ''); hint(); dialog.showModal(); });
  $('problem-cancel').addEventListener('click', () => dialog.close());
  $('problem-form').addEventListener('submit', (e) => {
    e.preventDefault();
    submit($('problem-send'), 'problem-error', async () => {
      const f = new FormData($('problem-form'));
      const r = await post('/api/report', {cam: f.get('cam'), problem: f.get('problem')});
      dialog.close();
      toast(r.focused ? 'Refocusing the camera now. Give it a few seconds.' : 'Thanks, that has been passed on to the owner.');
    });
  });

  refreshExtras();
  setInterval(refreshExtras, 15000);
  document.addEventListener('visibilitychange', refreshExtras);
}
