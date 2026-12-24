/* The screen of a checker: the answers side by side, and an editor for the final one. */
import { decision } from './decision.js';
import { showAnswer } from './editor.js';
import { drafts, statusLine } from './shared.js';

export async function start(form) {
  const data = JSON.parse(document.getElementById('ann-data').textContent);
  const say = statusLine();

  data.sides.filter((side) => side.answer).forEach((side) => {
    showAnswer(document.querySelector(`[data-side="${side.letter}"]`), side.answer, data.names, data.width, data.height);
  });

  const { editor, open } = decision(form, data, { say });

  document.querySelectorAll('[data-take]').forEach((button) => {
    button.addEventListener('click', () => {
      const side = data.sides.find((one) => one.letter === button.dataset.take);
      const left = editor.fill(side.answer);
      drafts.write(data.id, editor.answer());
      say(left ? 'Labels that the guide no longer has were left out.' : `Your decision starts from answer ${side.letter}.`);
      form.focus();
    });
  });

  await open();
}
