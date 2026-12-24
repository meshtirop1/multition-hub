/* Asks for reading help and shows the answer without loading the page again, so that a typed review stays there. */
document.addEventListener('DOMContentLoaded', () => {
  const EVERY = 5000;
  const LONGEST = 16 * 60 * 1000;
  let timer = 0;
  let started = 0;
  let busy = false;

  const box = () => document.querySelector('[data-reading-help]');

  const show = async (answer) => {
    if (!answer.ok || answer.redirected) throw new Error('no box');
    const page = new DOMParser().parseFromString(await answer.text(), 'text/html');
    const fresh = page.querySelector('[data-reading-help]');
    const old = box();
    if (!fresh || !old) throw new Error('no box');
    fresh.querySelector('details').open = old.querySelector('details').open;
    const had = old.contains(document.activeElement);
    old.replaceWith(fresh);
    if (had) fresh.querySelector('summary').focus();
    watch();
  };

  const load = (options) => fetch(box().dataset.readingHelp, {
    credentials: 'same-origin', cache: 'no-store', headers: { 'X-Requested-With': 'fetch' }, ...options,
  }).then(show);

  const again = () => {
    timer = 0;
    if (Date.now() - started > LONGEST) return;
    load().catch(() => { timer = window.setTimeout(again, EVERY * 2); });
  };

  function watch() {
    window.clearTimeout(timer);
    const line = box() && box().querySelector('[data-reading-help-wait]');
    if (!line) return;
    if (!started) started = Date.now();
    box().querySelector('[data-reading-help-again]').hidden = true;
    timer = window.setTimeout(again, EVERY);
  }

  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (!box() || !box().contains(form)) return;
    event.preventDefault();
    if (busy) return;
    busy = true;
    started = 0;
    load({ method: 'POST', body: new FormData(form) }).catch(() => {
      const note = document.createElement('p');
      note.setAttribute('role', 'status');
      note.textContent = 'This did not reach us. Check your connection and try again.';
      form.querySelectorAll('[role="status"]').forEach((old) => old.remove());
      form.append(note);
    }).finally(() => { busy = false; });
  });

  watch();

  /* On the submission form: the question is only there for a journal that offers reading help. */
  const question = document.querySelector('[data-reading-help-journals]');
  const journal = document.getElementById('id_journal');
  if (question && journal) {
    const offered = question.dataset.readingHelpJournals.split(' ');
    const fit = () => { question.hidden = !offered.includes(journal.value); };
    journal.addEventListener('change', fit);
    fit();
  }
});
