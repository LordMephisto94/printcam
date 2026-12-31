// The server sends this page for every address during maintenance. Once the site
// answers normally again, reloading shows whatever was asked for.
async function check() {
  try {
    if ((await fetch('/api/public', {credentials: 'same-origin'})).ok) return location.reload();
  } catch { /* offline: the next check tries again */ }
  setTimeout(check, 15000);
}
setTimeout(check, 15000);
document.addEventListener('visibilitychange', async () => {
  if (document.hidden) return;
  try { if ((await fetch('/api/public', {credentials: 'same-origin'})).ok) location.reload(); } catch { /* same */ }
});
