const input = document.getElementById('password');
const err = document.getElementById('error');
const go = document.getElementById('go');

document.getElementById('login').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!input.value) { err.textContent = 'Type the admin password.'; input.focus(); return; }
  go.disabled = true;
  err.textContent = '';
  try {
    const r = await fetch('/api/login', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({password: input.value})});
    if (r.ok) { location.reload(); return; }
    const body = await r.json().catch(() => ({}));
    err.textContent = body.error === 'wrong_password' ? "That password isn't right. Try again."
      : body.error === 'locked' ? `Too many wrong passwords. Try again in ${Math.ceil(body.retry_after / 60)} minutes.`
        : 'Something went wrong. Try again in a few minutes.';
    input.setAttribute('aria-invalid', 'true');
    input.select();
  } catch {
    err.textContent = "Couldn't reach PrintCam. Check that it's running.";
  } finally {
    go.disabled = false;
  }
});
input.focus();
