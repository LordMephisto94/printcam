// "Request unlimited access": asks the owner for a PIN and shows the answer in
// the same browser, on the public page and while watching.
const LABEL = {new: 'Access requested', approved: 'Your PIN is ready'};
const when = new Intl.DateTimeFormat(undefined, {weekday: 'short', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit'});

function el(tag, props = {}, ...kids) {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...kids);
  return e;
}
function field(id, label, props) {
  const l = el('label', {textContent: label});
  l.htmlFor = id;
  return el('div', {className: 'field'}, l, el('input', {id, name: id.slice(4), ...props}));
}
async function post(path, body) {
  let r;
  try {
    r = await fetch(path, {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  } catch { throw new Error("That didn't send. Check your connection and try again."); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || "That didn't work. Reload the page and try again.");
  return data;
}

// Runs the button and its dialog. onclosed() is called whenever the dialog closes.
export function askAccess(button, onclosed = () => {}) {
  const box = el('dialog', {className: 'dialog'});
  box.setAttribute('aria-labelledby', 'ask-pin-title');
  document.body.append(box);
  box.addEventListener('close', onclosed);
  let ask = null, timer = 0, drawn;

  const title = (text) => el('h2', {id: 'ask-pin-title', textContent: text});
  const close = (text = 'Close') => el('button', {type: 'button', className: 'btn quiet', textContent: text, onclick: () => box.close()});
  const problem = () => { const p = el('p', {className: 'error-text hidden'}); p.setAttribute('role', 'alert'); return p; };
  const tell = (p, text) => { p.textContent = text; p.classList.toggle('hidden', !text); };

  function form() {
    const error = problem();
    const send = el('button', {type: 'submit', className: 'btn', textContent: 'Send request'});
    const f = el('form', {}, title('Request unlimited access'),
      el('p', {className: 'muted', textContent: 'Ask the owner for a PIN, so you can watch without the time limit. Only the owner sees what you write here.'}),
      field('ask-name', 'Your name', {required: true, maxLength: 60, autocomplete: 'name'}),
      field('ask-contact', 'Email or other contact (optional)', {maxLength: 120}),
      field('ask-message', 'Message (optional)', {maxLength: 300}),
      error, el('div', {className: 'row-actions'}, send, close('Cancel')));
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      tell(error, '');
      send.disabled = true;
      try { set((await post('/api/ask', Object.fromEntries(new FormData(f)))).ask); } catch (x) { tell(error, x.message); } finally { send.disabled = false; }
    });
    return f;
  }
  function approved() {
    const error = problem();
    const go = el('button', {type: 'button', className: 'btn', textContent: 'Watch now'});
    go.addEventListener('click', async () => {
      go.disabled = true;
      try { await post('/api/login', {pin: ask.pin}); location.replace('/'); } catch { tell(error, "Signing in didn't work. Try the PIN on the sign-in page."); go.disabled = false; }
    });
    return el('div', {className: 'answer'}, title("You're in"),
      el('p', {textContent: 'The owner said yes. This is your PIN, so write it down:'}),
      el('p', {className: 'pin', textContent: ask.pin}),
      el('p', {className: 'muted', textContent: ask.expires_at ? `It works until ${when.format(new Date(ask.expires_at * 1000))}.` : 'It works until the owner turns it off.'}),
      error, el('div', {className: 'row-actions'}, go, close()));
  }
  const note = (head, text) => el('div', {className: 'answer'}, title(head), el('p', {textContent: text}), el('div', {className: 'row-actions'}, close()));

  function draw() {
    const state = ask ? ask.state : null;
    button.textContent = LABEL[state] || 'Request unlimited access';
    const key = JSON.stringify(ask);
    if (key === drawn) return;  // don't wipe what someone is typing
    drawn = key;
    box.replaceChildren(state === 'new' ? note('Request sent', "The owner will see it next time they check. Your PIN appears here if they say yes, so come back to this page in this browser.")
      : state === 'approved' ? approved()
        : state === 'declined' ? note('Not this time', "The owner said no to your request. You can still watch on the public page.")
          : form());
  }
  function set(next) {
    ask = next || null;
    draw();
    clearInterval(timer);
    if (ask && ask.state === 'new') timer = setInterval(check, 20000);
  }
  async function check() {
    if (document.hidden) return;
    try {
      const r = await fetch('/api/public', {credentials: 'same-origin'});
      if (r.ok) set((await r.json()).ask);
    } catch { /* the next check retries */ }
  }
  button.addEventListener('click', () => { draw(); box.showModal(); });
  draw();
  return {set, check, open: () => box.open};
}
