/* What the final decision and the known answer have in common: the editor, the draft in this tab, and sending. */
import { createEditor } from './editor.js';
import { WORDS, drafts, post } from './shared.js';

/*
 * data        id, addresses.save and everything the editor needs
 * body        makes what is sent from the answer
 * missing     words when something besides the answer is missing
 */
export function decision(form, data, { say, body = (answer) => answer, missing = () => '' }) {
  const save = form.querySelector('[data-save]');
  let sureThatEmpty = false;

  const editor = createEditor(form, {
    say,
    onChange(answer) {
      sureThatEmpty = false;
      drafts.write(data.id, answer);
    },
  });

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    const words = editor.missing() || missing();
    if (words) {
      say(words, 'warning');
      return;
    }
    if (editor.isEmpty() && !sureThatEmpty) {
      sureThatEmpty = true;
      say('There is no box. If there is nothing to mark, press the button once more.', 'warning');
      return;
    }
    save.disabled = true;
    const reply = await post(form, data.addresses.save, body(editor.answer()));
    if (reply.state === 'ok') {
      drafts.clear();
      window.location.assign(reply.data.next);
      return;
    }
    say(reply.data?.message || WORDS[reply.state], 'warning');
    save.disabled = Boolean(reply.data?.over);
  });

  return {
    editor,

    /* Show the picture or text. A draft of this tab comes before the answer that is saved already. */
    async open(saved = null) {
      drafts.clear(data.id);
      const draft = drafts.read(data.id);
      save.disabled = true; // Until the picture or text is there.
      form.hidden = false;
      try {
        await editor.load(data, draft || saved);
      } catch (_error) {
        say('This could not be loaded. Check the connection and load the page again.', 'warning');
        return;
      }
      if (draft && !editor.isEmpty()) say('Your work from before is back. It is not saved yet.');
      save.disabled = false;
    },
  };
}
