import {askAccess} from './ask.js';

const $ = (id) => document.getElementById(id);
const clock = new Intl.DateTimeFormat(undefined, {hour: 'numeric', minute: '2-digit'});
const ask = askAccess($('ask'));
let timer = 0;

function show(title, text, canStart) {
  $('title').textContent = title;
  $('text').textContent = text;
  $('go').classList.toggle('hidden', !canStart);
  $('small').classList.toggle('hidden', !canStart);
  $('ask').className = canStart ? 'btn quiet' : 'btn';
}

async function load() {
  clearTimeout(timer);
  let s;
  try {
    const r = await fetch('/api/public', {credentials: 'same-origin'});
    if (r.status === 503) return location.reload();  // maintenance: the server has a page for it
    if (!r.ok) throw new Error();
    s = await r.json();
  } catch {
    show('Watch the printer live', '', false);
    $('error').textContent = "Couldn't reach the printer's page. Check your connection and reload.";
    return;
  }
  // A link from another site arrives without the cookie, so this page can show to someone already watching.
  if (s.member) return location.replace('/');
  if (s.watching) return location.replace('/public');
  ask.set(s.ask);
  $('ask').classList.toggle('hidden', !s.on && !s.ask);
  $('go').textContent = `Watch for ${s.minutes} minutes`;
  if (!s.on) return show('The public page is closed', 'Only people with a PIN can watch right now.', false);
  if (s.wait > 0) {
    show('Your time is up for now', `Thanks for watching. You can watch again at ${clock.format(new Date(Date.now() + s.wait * 1000))}, or ask the owner for a PIN to watch without the limit.`, false);
    timer = setTimeout(load, Math.min(s.wait + 1, 3600) * 1000);
    return;
  }
  show('Watch the printer live', `See the 3D printer working, live from its cameras. Anyone can watch for ${s.minutes} minutes at a time.`, true);
}

$('go').addEventListener('click', async () => {
  const go = $('go');
  $('error').textContent = '';
  go.disabled = true;
  try {
    const r = await fetch('/api/public', {method: 'POST', credentials: 'same-origin'});
    if (r.ok) return location.replace('/public');
    const e = (await r.json().catch(() => ({}))).error;
    if (e === 'maintenance') return location.reload();
    if (e === 'wait') await load(); else $('error').textContent = e || 'Something went wrong. Try again.';
  } catch {
    $('error').textContent = "Couldn't reach the printer's page. Check your connection and try again.";
  }
  go.disabled = false;
});
load();
