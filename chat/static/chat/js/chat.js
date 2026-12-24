/*
 * One open conversation. The page works without this file: the form is sent and the page loads again.
 *
 * It asks for messages after the newest one it has, every 3 seconds while it is in sight and less often when nothing
 * happens. It stops when the page is hidden, the person is signed out or the conversation is not open to them any more.
 * The server sends finished HTML in which every message is already escaped.
 */
(() => {
  const page = document.querySelector('[data-chat]');
  if (!page) return;

  const FASTEST = 3000;
  const SLOWEST = 20000;
  const QUIET_AFTER = 10;
  const log = page.querySelector('[data-log]');
  const list = log.querySelector('ol');
  const status = page.querySelector('[data-status]');
  const closed = page.querySelector('[data-closed]');
  const form = page.querySelector('[data-write]');
  let last = Number(page.dataset.last);
  let quiet = 0;
  let timer = 0;
  let asking = false;
  let over = false;

  const say = (text) => { if (status.textContent !== text) status.textContent = text; };
  const atEnd = () => log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  const toEnd = () => { log.scrollTop = log.scrollHeight; };

  function place(html) {
    const holder = document.createElement('template');
    holder.innerHTML = html;
    let added = false;
    for (const line of [...holder.content.querySelectorAll('li')]) {
      const old = document.getElementById(line.id);
      if (old) {
        // Unchanged lines stay, or a screen reader would read them again.
        if ('removed' in line.dataset && !('removed' in old.dataset)) old.replaceWith(line);
        continue;
      }
      const number = Number(line.dataset.number);
      // A message from above the part that is shown was taken back. It is not on this page.
      if ('removed' in line.dataset && list.firstElementChild && number < Number(list.firstElementChild.dataset.number)) continue;
      const next = [...list.children].find((item) => Number(item.dataset.number) > number);
      list.insertBefore(line, next || null);
      added = true;
    }
    page.querySelector('.chat-none').hidden = list.children.length > 0;
    return added;
  }

  function take(answer, own) {
    const follow = own || atEnd();
    const added = place(answer.html);
    last = Math.max(last, answer.last);
    if (added && follow) toEnd();
    if (answer.closed && form && !form.hidden) {
      closed.textContent = answer.closed;
      closed.hidden = false;
      // A text that was not sent stays in sight, so that it can be copied.
      form.querySelector('button').disabled = true;
      if (!form.elements.body.value.trim()) form.hidden = true;
    }
    return added;
  }

  function stop(text) {
    over = true;
    clearTimeout(timer);
    say(text);
    if (form) form.querySelector('button').disabled = true;
  }

  /* True when the page has to stop. A sign-in page instead of an answer means that the session is over. */
  function ended(response) {
    if (response.status === 401 || response.type === 'opaqueredirect') {
      stop('You are signed out. Copy a text you have not sent, then sign in again.');
      return true;
    }
    if (response.status === 404) {
      stop('This conversation is not open to you any more.');
      return true;
    }
    return false;
  }

  const request = (address, options = {}) => fetch(address, {
    credentials: 'same-origin', cache: 'no-store', redirect: 'manual', ...options,
    headers: { Accept: 'application/json', ...options.headers },
  });

  function plan(wait) {
    clearTimeout(timer);
    if (!over && !document.hidden) timer = setTimeout(ask, wait);
  }

  async function ask() {
    if (asking || over || document.hidden) return;
    asking = true;
    let wait = SLOWEST;
    try {
      const response = await request(`${page.dataset.news}?after=${last}`, { headers: { 'X-Background-Request': '1' } });
      if (ended(response)) return;
      if (!response.ok) throw new Error(String(response.status));
      const answer = await response.json();
      quiet = take(answer) ? 0 : quiet + 1;
      wait = answer.more ? 0 : Math.min(SLOWEST, FASTEST * 1.3 ** Math.max(0, quiet - QUIET_AFTER));
      say('');
    } catch (_error) {
      say('No connection. The page keeps trying.');
    } finally {
      asking = false;
      plan(wait);
    }
  }

  function wake() {
    quiet = 0;
    plan(0);
  }

  document.addEventListener('visibilitychange', () => { if (document.hidden) clearTimeout(timer); else wake(); });
  window.addEventListener('online', wake);

  /* Send a form and show the answer. Returns whether it worked, and never throws. */
  async function post(target, failed) {
    const data = new URLSearchParams(new FormData(target));
    data.set('after', last);
    try {
      const response = await request(target.action, { method: 'POST', body: data });
      if (ended(response)) return false;
      const isAnswer = (response.headers.get('Content-Type') || '').startsWith('application/json');
      if (response.ok && isAnswer) {
        take(await response.json(), true);
        quiet = 0;
        plan(FASTEST);
        return true;
      }
      failed(isAnswer ? (await response.json()).error
        : 'The security check of the site stopped this. Leave out code, passwords and numbers of patients or cards. '
          + 'If the text has none of these, load the page again.', response.status);
    } catch (_error) {
      failed('This did not reach us. Check the connection and try again.', 0);
    }
    return false;
  }

  list.addEventListener('submit', async (event) => {
    const target = event.target.closest('[data-take-back]');
    if (!target) return;
    event.preventDefault();
    if (over || !window.confirm('Take back this message? Its text is deleted for everybody.')) return;
    const button = target.querySelector('button');
    button.disabled = true;
    if (!await post(target, say)) button.disabled = false;
    else log.focus({ preventScroll: true });
  });

  if (form) {
    const field = form.elements.body;
    const key = form.elements.client_key;
    const button = form.querySelector('button');
    const error = form.querySelector('[data-error]');
    let triedText = null;

    const newKey = () => {
      // randomUUID needs https. These numbers only have to differ, so this is enough on other addresses.
      const parts = crypto.getRandomValues(new Uint8Array(16));
      parts[6] = (parts[6] & 15) | 64;
      parts[8] = (parts[8] & 63) | 128;
      key.value = [...parts].map((part) => part.toString(16).padStart(2, '0')).join('');
    };
    const show = (text) => {
      error.textContent = text;
      error.hidden = !text;
    };

    newKey();
    let sending = false;
    const send = async () => {
      const text = field.value;
      if (sending || over || button.disabled || !text.trim()) return;
      // The same text after a lost answer keeps its key, so it is stored once. Another text is another message.
      if (triedText !== null && triedText !== text) newKey();
      triedText = text;
      sending = true;
      button.disabled = true;
      field.readOnly = true;
      show('');
      const sent = await post(form, show);
      sending = false;
      field.readOnly = false;
      if (!over && closed.hidden) button.disabled = false;
      if (sent) {
        field.value = '';
        triedText = null;
        newKey();
      }
      field.focus();
    };
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      send();
    });
    field.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        send();
      }
    });
    field.addEventListener('input', () => { if (quiet > QUIET_AFTER) wake(); });
  }

  toEnd();
  plan(FASTEST);
})();
