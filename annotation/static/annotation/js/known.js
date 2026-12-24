/* The screen for a known answer: the same editor, and what the item is used for. */
import { decision } from './decision.js';
import { statusLine } from './shared.js';

export async function start(form) {
  const data = JSON.parse(document.getElementById('ann-data').textContent);
  const use = () => form.querySelector('[name="use"]:checked')?.value;
  const { open } = decision(form, data, {
    say: statusLine(),
    body: (answer) => ({ use: use(), answer }),
    missing: () => (use() ? '' : 'Choose what this item is for: the test, or a hidden check.'),
  });
  await open(data.answer);
  form.focus({ preventScroll: true }); // The keys work at once.
}
