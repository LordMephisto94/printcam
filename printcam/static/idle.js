// Asks "Are you still watching?" after a long time without a click, key or mouse
// move, and pauses if nobody answers, so a forgotten page stops using data.
// Hidden tabs aren't asked: their video has already stopped.
const KEY = 'printcam-ask-idle';
const ASK_AFTER = 2 * 3600000;
const ANSWER = 2 * 60000;
const $ = (id) => document.getElementById(id);

let on = localStorage.getItem(KEY) !== 'off';
let last = Date.now();
let asked = 0;          // when the question appeared, 0 while it isn't showing
let mouse = '';

// Someone is here: start the wait again.
function here() {
  last = Date.now();
  asked = 0;
  if ($('idle-ask').open) $('idle-ask').close();
}

// watching() says whether there's video to pause; pause() stops it.
export function askWhenIdle(watching, pause) {
  const box = $('idle-ask');
  const sw = $('idle-switch');
  sw.checked = on;
  sw.addEventListener('change', () => {
    on = sw.checked;
    localStorage.setItem(KEY, on ? 'on' : 'off');
    here();
  });
  $('idle-form').addEventListener('submit', (e) => { e.preventDefault(); here(); });
  box.addEventListener('cancel', here);
  document.addEventListener('visibilitychange', here);

  // Once the question shows, only an answer counts, not a bumped mouse.
  const active = () => { if (!asked) last = Date.now(); };
  for (const type of ['pointerdown', 'keydown', 'wheel', 'touchstart', 'scroll']) {
    addEventListener(type, active, {passive: true, capture: true});
  }
  // Browsers also send this when the page moves under a still mouse.
  addEventListener('pointermove', (e) => {
    const at = `${e.screenX},${e.screenY}`;
    if (at !== mouse) { mouse = at; active(); }
  }, {passive: true});

  setInterval(() => {
    if (!on || document.hidden || !watching()) return here();
    const now = Date.now();
    if (!asked) {
      if (now - last < ASK_AFTER) return;
      asked = now;
      box.showModal();
    }
    const left = Math.ceil((asked + ANSWER - now) / 1000);
    if (left <= 0) { here(); pause(); return; }
    $('idle-left').textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
  }, 1000);
}
