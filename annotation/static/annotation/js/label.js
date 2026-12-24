/*
 * The screen of an annotator. The server chooses each item, and this page only shows what it gets.
 */
import { createEditor } from './editor.js';
import { WORDS, drafts, post, statusLine } from './shared.js';

const ASK_FOR_TIME = 10 * 60 * 1000; // Every ten minutes while somebody works, so nobody is signed out either.
const TIME_IS_SHORT = 5 * 60 * 1000;

export function start(form) {
  const find = (name) => form.querySelector(`[data-${name}]`);
  const after = document.querySelector('[data-after]');
  const say = statusLine();
  const buttons = [find('save'), find('ask-send')];
  let task = null;
  let ready = false; // The picture or text is there, so an answer makes sense.
  let busy = false;
  let sureThatEmpty = false;
  let worked = false; // Since the server was last asked for more time.

  const editor = createEditor(form, {
    say,
    onChange(answer) {
      worked = true;
      sureThatEmpty = false;
      if (task) drafts.write(task.id, answer);
    },
  });

  function wait(on) {
    busy = on;
    buttons.forEach((button) => { button.disabled = on || !ready; });
    form.setAttribute('aria-busy', String(on));
  }

  async function show(data, words = '') {
    const wasTest = task?.test;
    task = data.task;
    ready = false;
    form.hidden = !task;
    after.hidden = Boolean(task);
    if (task) drafts.clear(task.id);
    if (!task) {
      say([words, data.message].filter(Boolean).join(' '));
      return;
    }
    wait(busy); // Nothing can be sent before the picture or text is there.
    find('test').hidden = !task.test;
    find('ask').hidden = task.test;
    find('ask').open = false;
    find('note').value = '';
    find('guide').textContent = task.guide;
    sureThatEmpty = false;
    say(words || (wasTest && !task.test ? 'You passed the test. The real work starts now.' : ''), words ? 'warning' : 'success');
    form.focus();
    await load();
  }

  async function load() {
    const { id } = task;
    const before = drafts.read(id);
    try {
      await editor.load(task, before);
    } catch (_error) {
      if (task?.id !== id) return;
      say('This could not be loaded. Check the connection and load the page again.', 'warning');
      after.hidden = false;
      return;
    }
    if (task?.id !== id) return;
    if (before && !editor.isEmpty()) say('Your work from before is back. It is not sent yet.');
    ready = true;
    wait(false);
  }

  /* One request at a time. When nobody knows whether it arrived, the same answer can be sent again. */
  async function send(address, body) {
    if (busy) return;
    wait(true);
    const { state, data } = await post(form, address, body);
    if (state === 'ok') {
      drafts.clear();
      await show(data);
    } else if (state === 'refused' && data.over) {
      drafts.clear();
      const next = await post(form, form.dataset.next);
      if (next.state === 'ok') await show(next.data, data.message);
      else fail(next.state);
    } else if (state === 'refused') {
      say(data.message, 'warning');
    } else {
      fail(state);
    }
    wait(false);
  }

  function fail(state) {
    say(WORDS[state] || WORDS.lost, 'warning');
    if (state === 'closed' || state === 'signedOut' || !task) after.hidden = false;
  }

  /* The item is not with this person any more, so the page shows nothing of it. The next one is taken by hand. */
  function gone(words) {
    task = null;
    ready = false;
    editor.clear();
    form.hidden = true;
    after.hidden = false;
    say(words, 'warning');
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (!task || !ready || busy) return;
    const missing = editor.missing();
    if (missing) {
      say(missing, 'warning');
    } else if (editor.isEmpty() && !sureThatEmpty) {
      sureThatEmpty = true;
      say('There is no box yet. If there is nothing to mark, press "Save and next" once more.', 'warning');
    } else {
      send(task.addresses.save, editor.answer());
    }
  });

  find('ask-send').addEventListener('click', () => {
    if (task && ready) send(task.addresses.ask, { note: find('note').value });
  });

  setInterval(async () => {
    if (!task || busy) return;
    const { id } = task;
    if (worked) {
      worked = false;
      const { state, data } = await post(form, task.addresses.keep);
      if (task?.id !== id || busy) return;
      if (state === 'ok') task.until = data.until;
      else if (state === 'refused' || state === 'closed') gone(data?.message || WORDS.over);
      else if (state === 'signedOut') fail(state);
      return;
    }
    const until = new Date(task.until);
    if (until <= Date.now()) {
      gone(WORDS.over);
      return;
    }
    if (until - Date.now() < TIME_IS_SHORT + ASK_FOR_TIME) {
      const clock = until.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
      say(`This one goes back at ${clock} if nothing changes. Change something or save it to keep it.`, 'warning');
    }
  }, ASK_FOR_TIME);

  window.addEventListener('online', () => { if (task && ready && !busy) say('You are online again. You can save now.'); });

  (async () => {
    say('Loading.');
    const { state, data } = await post(form, form.dataset.next);
    if (state === 'ok') await show(data);
    else fail(state);
  })();
}
