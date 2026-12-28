// With two cameras: keeps their pictures at the same moment, and brings them up
// together. With one, or more than two, it does nothing.
//
// The cameras' clocks agree, but each stream starts on its own next full frame
// and then keeps whatever delay it happened to start with. For each one, the
// quickest recent delivery tells how its media time maps to this device's clock;
// that gives how far behind live the picture really is. The picture that is
// ahead is slowed slightly until both are equally behind.
const WINDOW = 10000;       // ms of deliveries to learn from
const START = 0.020;        // s apart before correcting (a frame lasts 0.067)
const STOP = 0.006;         // s apart when the correction ends
const HOLD_MAX = 2500;      // ms the first picture waits for the other
const webkit = /AppleWebKit/.test(navigator.userAgent) && !/(Chrome|Chromium|Edg|OPR)\//.test(navigator.userAgent);

let players = [];
let held = false;
let firstLive = 0;
let apart = null;           // smoothed seconds between the pictures: positive when the first is further behind
let slowing = null;
let lastSeek = 0;

// Called for every delivery: the newest media time the player now holds.
export function delivered(player, end) {
  const now = performance.now(), log = player.arrivals || (player.arrivals = []);
  log.push([now, now / 1000 - end]);
  while (log.length && now - log[0][0] > WINDOW) log.shift();
}
export function restarted(player) {
  player.arrivals = [];
  if (players.includes(player)) { apart = null; release(); }
}

function behind(p) {
  const v = p.video;
  if (!v || v.paused || v.seeking || v.readyState < 3 || !p.arrivals || p.arrivals.length < 5) return null;
  let base = Infinity;
  for (const [, d] of p.arrivals) base = Math.min(base, d);
  return performance.now() / 1000 - v.currentTime - base;
}
function rate(p, r) {
  if (!p.video) return;
  p.video.syncRate = r;
  if (p.video.playbackRate <= 1) p.video.playbackRate = r;  // above 1 it is catching up with live: leave it
}
function release() {
  for (const p of players) rate(p, 1);
  slowing = null;
}
function reveal() {
  held = false;
  for (const p of players) p.closest('.tile')?.classList.remove('held');
}

export function syncPlayers(list) {
  release();
  players = list;
  apart = null;
  hold();
}
// One picture took over from another (quality.js): learn its delay afresh, without covering anything.
export function replaced(old, next) {
  release();
  players = players.map((p) => (p === old ? next : p));
  apart = null;
}
// Cover the pictures until both can appear at once.
export function hold() {
  held = players.length === 2;
  firstLive = 0;
  for (const p of players) p.closest('.tile')?.classList.toggle('held', held);
}
export const apartMs = () => (apart === null ? null : Math.round(apart * 1000));

function tick() {
  if (players.length !== 2 || document.hidden) return;
  const [a, b] = players, da = behind(a), db = behind(b), now = performance.now();
  if (held) {
    if (!firstLive && (a.state === 'live' || b.state === 'live')) firstLive = now;
    if (firstLive && now - firstLive > HOLD_MAX) reveal();
  }
  if (da === null || db === null) { release(); apart = null; return; }
  const gap = da - db;
  apart = apart === null || held ? gap : apart + (gap - apart) * 0.2;
  const size = Math.abs(apart), ahead = apart > 0 ? b : a;
  // Big steps are a jump: unseen while covered, and rare afterwards.
  const jump = held ? size > START : size > (webkit ? 0.15 : 0.6) && now - lastSeek > 8000;
  if (jump) {
    const v = ahead.video, to = v.currentTime - size;
    if (v.buffered.length && to > v.buffered.start(0)) {
      release();
      v.currentTime = to;
      lastSeek = now;
      apart = null;
      return;
    }
  }
  if (held && size <= START) reveal();
  if (webkit) return;  // Safari stutters when the speed changes
  if (slowing && (size < STOP || slowing !== ahead)) release();
  else if (slowing || size > START) {
    slowing = ahead;
    rate(ahead, 1 - Math.min(0.1, Math.max(0.02, size * 0.6)));
  }
}
setInterval(tick, 100);
document.addEventListener('visibilitychange', () => { if (!document.hidden) hold(); });
