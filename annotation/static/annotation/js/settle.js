/* The screen of a checker: the answers side by side, and an editor for the final one. */
import { createEditor, showAnswer } from './editor.js';
import { WORDS, drafts, post, statusLine } from './shared.js';

export async function start(form) {
  const data = JSON.parse(document.getElementById('ann-data').textContent);
  const say = statusLine();
  const save = form.querySelector('[data-save]');
  let sureThatEmpty = false;

  data.sides.filter((side) => side.answer).forEach((side) => {
    showAnswer(document.querySelector(`[data-side="${side.letter}"]`), side.answer, data.names, data.width, data.height);
  });

  const editor = createEditor(form, {
    say,
    onChange(answer) {
      sureThatEmpty = false;
      drafts.write(data.id, answer);
    },
  });

  document.querySelectorAll('[data-take]').forEach((button) => {
    button.addEventListener('click', () => {
      const side = data.sides.find((one) => one.letter === button.dataset.take);
      const left = editor.fill(side.answer);
      drafts.write(data.id, editor.answer());
      say(left ? 'Labels that the guide no longer has were left out.' : `Your decision starts from answer ${side.letter}.`);
      form.focus();
    });
  });

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    const missing = editor.missing();
    if (missing) {
      say(missing, 'warning');
      return;
    }
    if (editor.isEmpty() && !sureThatEmpty) {
      sureThatEmpty = true;
      say('There is no box. If there is nothing to mark, press the button once more.', 'warning');
      return;
    }
    save.disabled = true;
    const reply = await post(form, data.addresses.settle, editor.answer());
    if (reply.state === 'ok') {
      drafts.clear();
      window.location.assign(reply.data.next);
      return;
    }
    say(reply.data?.message || WORDS[reply.state], 'warning');
    save.disabled = Boolean(reply.data?.over);
  });

  drafts.clear(data.id);
  const before = drafts.read(data.id);
  save.disabled = true; // Until the picture or text is there.
  form.hidden = false;
  try {
    await editor.load(data, before);
  } catch (_error) {
    say('This could not be loaded. Check the connection and load the page again.', 'warning');
    return;
  }
  if (before && !editor.isEmpty()) say('Your work from before is back. It is not saved yet.');
  save.disabled = false;
}
