const form = document.getElementById('login');
const input = document.getElementById('pin');
const err = document.getElementById('pin-error');
const go = document.getElementById('go');

const MESSAGES = {
  wrong_pin: "That PIN didn't work. Check the digits and try again.",
  expired: 'This PIN has expired. Ask for a new one.',
  locked: 'Too many wrong PINs from this connection. Wait a bit, then try again.',
  busy: 'Too many sign-in attempts right now. Try again in a few minutes.',
};

input.addEventListener('input', () => {
  input.value = input.value.replace(/\D/g, '').slice(0, 8);
  err.textContent = '';
  input.removeAttribute('aria-invalid');
});

form.addEventListener('submit', async (e) => {
  e.preventDefault();
  const pin = input.value;
  if (!/^\d{6,8}$/.test(pin)) {
    err.textContent = 'PINs are 6 to 8 digits.';
    input.setAttribute('aria-invalid', 'true');
    input.focus();
    return;
  }
  go.disabled = true;
  go.textContent = 'Checking…';
  try {
    const r = await fetch('/api/login', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({pin}), credentials: 'same-origin',
    });
    if (r.ok) { location.replace('/'); return; }
    const body = await r.json().catch(() => ({}));
    if (body.error === 'maintenance') { location.reload(); return; }
    let msg = MESSAGES[body.error] || 'Something went wrong. Try again.';
    if (body.error === 'locked' && body.retry_after) {
      msg = `Too many wrong PINs from this connection. Try again in ${Math.ceil(body.retry_after / 60)} minutes.`;
    }
    err.textContent = msg;
    input.setAttribute('aria-invalid', 'true');
    input.select();
  } catch {
    err.textContent = "Couldn't reach the server. Check your connection and try again.";
  } finally {
    go.disabled = false;
    go.textContent = 'Watch live';
  }
});
input.focus();
