// Keep the screen on while a camera is playing. The browser only does this by itself
// for a large enough video, so ask for it. It drops the lock whenever the page is hidden,
// the system can drop it at any time, and it refuses in battery saver: hence the re-checks.
const GRACE = 60000;  // keep the lock through short reconnects
let lock = null;
let asking = false;
let lastLive = -Infinity;
let told = false;

const playing = () => [...document.querySelectorAll('cam-player')].some((p) => p.state === 'live' || p.state === 'buffering');

async function check() {
  if (playing()) lastLive = performance.now();
  const watching = document.querySelector('cam-player') && performance.now() - lastLive < GRACE;
  if (!watching) {
    if (lock) lock.release().catch(() => {});
    lock = null;
    return;
  }
  if (lock || asking || document.hidden || !navigator.wakeLock) return;
  asking = true;
  try {
    const got = await navigator.wakeLock.request('screen');
    lock = got;
    got.addEventListener('release', () => { if (lock === got) lock = null; });
    if (got.released) lock = null;
  } catch (e) {
    if (!told && !document.hidden) {
      told = true;
      console.warn(`screen can't be kept awake: ${e.name}: ${e.message}`);
    }
  } finally {
    asking = false;
  }
}

export function keepAwake() {
  document.addEventListener('visibilitychange', check);
  document.addEventListener('camstate', check, true);
  setInterval(check, 5000);
  check();
}
