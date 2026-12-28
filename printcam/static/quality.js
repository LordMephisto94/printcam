// Chooses SD or HD for each camera. The new picture loads underneath the old
// one and takes over once it's moving, so changing quality never shows a gap.
import {replaced} from './sync.js';

const KEY = 'printcam-quality';
const CHOICES = [['auto', 'Auto'], ['sd', 'SD'], ['hd', 'HD']];
const HINTS = {auto: 'HD when the picture is large, SD when it is small', sd: 'Uses the least data', hd: 'Sharpest, uses the most data'};
const GIVE_UP = 12000;        // ms for the new picture to start
const REST = 5 * 60000;       // ms on SD after HD fails or keeps stopping

let sharp = [];               // cameras that have an HD stream
let choice = localStorage.getItem(KEY);
if (!HINTS[choice]) choice = 'auto';
let tiles = [];

export function qualityButtons(box, cams) {
  sharp = cams || [];
  box.classList.toggle('hidden', !sharp.length);
  if (box.querySelector('button')) return;
  for (const [key, text] of CHOICES) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn small';
    b.textContent = text;
    b.title = HINTS[key];
    b.setAttribute('aria-pressed', String(key === choice));
    b.addEventListener('click', () => {
      choice = key;
      localStorage.setItem(KEY, key);
      for (const o of box.querySelectorAll('button')) o.setAttribute('aria-pressed', String(o === b));
      for (const t of tiles) { t.restUntil = 0; t.check(); }
    });
    box.appendChild(b);
  }
}

// Screen pixels decide, but a phone's small screen never needs HD. The lower
// limits apply once in HD, so a window near the edge doesn't flip back and forth.
function large(el, hd) {
  if (navigator.connection?.saveData) return false;
  const w = el.getBoundingClientRect().width;
  return w >= (hd ? 960 : 1000) && w * devicePixelRatio >= (hd ? 1280 : 1400);
}

export class TileVideo {
  // onstate(state, hd) hears only about the picture being shown.
  constructor(el, cam, onstate) {
    Object.assign(this, {el, cam, onstate, player: null, hd: false, next: null, restUntil: 0, trouble: []});
  }

  // Call once the tile is on the page, so its size is known.
  start() {
    this.hd = this.wanted();
    this.player = this.load(this.hd);
    this.sizes = new ResizeObserver(() => { clearTimeout(this.settle); this.settle = setTimeout(() => this.check(), 400); });
    this.sizes.observe(this.el);
    tiles.push(this);
  }

  get hasHd() { return sharp.includes(this.cam); }

  wanted() {
    if (!this.hasHd || performance.now() < this.restUntil) return false;
    return choice === 'auto' ? large(this.el, this.hd) : choice === 'hd';
  }

  load(hd) {
    const p = document.createElement('cam-player');
    p.hd = hd;
    p.addEventListener('camstate', (e) => this.heard(p, e.detail));
    this.el.prepend(p);
    p.src = `/api/ws?src=${encodeURIComponent(this.cam)}${hd ? '&q=hd' : ''}`;
    return p;
  }

  heard(p, state) {
    if (p === this.next) {
      // A moment's grace, so there are pictures in hand when it takes over.
      if (state === 'live') { clearTimeout(this.timer); this.timer = setTimeout(() => this.swap(), 600); }
      if (state === 'error') this.failed();
      return;
    }
    if (p !== this.player) return;
    this.onstate(state, this.hd);
    if (!this.hd || document.hidden) return;
    if (state === 'error') return this.rest();
    if (['buffering', 'frozen', 'reconnecting'].includes(state)) {
      const now = performance.now();
      this.trouble = [...this.trouble.filter((t) => now - t < 60000), now];
      if (choice === 'auto' && this.trouble.length >= 3) this.rest();
    }
  }

  check() {
    if (!this.player || document.hidden) return;
    const hd = this.wanted();
    if (this.next && this.next.hd !== hd) this.drop();
    if (this.next || hd === this.hd) return;
    this.next = this.load(hd);
    this.next.classList.add('pending');
    this.timer = setTimeout(() => this.failed(), GIVE_UP);
  }

  swap() {
    const old = this.player;
    this.player = this.next;
    this.next = null;
    this.hd = this.player.hd;
    this.trouble = [];
    this.player.classList.remove('pending');
    replaced(old, this.player);
    old.stop();
    this.onstate(this.player.state, this.hd);
  }

  failed() {
    const hd = this.next?.hd;
    this.drop();
    if (hd && !document.hidden) this.restUntil = performance.now() + REST;
  }

  rest() {
    this.restUntil = performance.now() + REST;
    this.trouble = [];
    this.check();
  }

  drop() {
    clearTimeout(this.timer);
    this.next?.stop();
    this.next = null;
  }

  stop() {
    clearTimeout(this.settle);
    this.sizes?.disconnect();
    this.drop();
    this.player?.stop();
    this.player = null;
    tiles = tiles.filter((t) => t !== this);
  }
}

// Goes back to HD after a rest, and catches a change while the page was hidden.
setInterval(() => { for (const t of tiles) t.check(); }, 10000);
