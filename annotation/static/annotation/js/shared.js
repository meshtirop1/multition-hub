/* Sending, keeping an answer that was not sent yet, and the line that says what happens. */

const KEY = 'mlt-draft:'; // multition.js removes everything with this name at sign-out.
const SLOW = 45000;

/*
 * Post JSON once. The result is one of:
 *   ok        with data
 *   refused   with data.message, and data.over when the page has to go on
 *   closed    the page is out of date, or this work is not open to the person any more
 *   signedOut
 *   lost      nobody knows whether it arrived. Sending the same again is safe.
 */
export async function post(form, address, body = {}) {
  let answer;
  try {
    answer = await fetch(address, {
      method: 'POST',
      credentials: 'same-origin',
      redirect: 'manual',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': form.querySelector('[name="csrfmiddlewaretoken"]').value,
      },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(SLOW),
    });
    if (answer.type === 'opaqueredirect') return { state: 'signedOut' };
    if (answer.ok) return { state: 'ok', data: await answer.json() };
    if (answer.status === 409) return { state: 'refused', data: await answer.json() };
  } catch (_error) {
    return { state: 'lost' };
  }
  return { state: answer.status >= 500 || answer.status === 429 ? 'lost' : 'closed' };
}

export const WORDS = {
  lost: 'The connection was lost, so this is not sent yet. Your work is kept on this page. Please try again.',
  signedOut: 'You are signed out. Your work is kept in this tab. Sign in again and come back to this page.',
  over: 'This item is not with you any more. Load the page again to go on.',
  closed: 'This page is out of date, or the work is not open to you any more. Your work is kept in this tab. Load the page again.',
};

/* What was drawn, under the id of the task, until it is sent. Storage can be full or switched off. */
export const drafts = {
  read(id) {
    try {
      return JSON.parse(sessionStorage.getItem(KEY + id));
    } catch (_error) {
      return null;
    }
  },
  write(id, answer) {
    try {
      sessionStorage.setItem(KEY + id, JSON.stringify(answer));
    } catch (_error) { /* The drawing is still on the page. */ }
  },
  /* All of them, or all but the one that is still in use. */
  clear(except = '') {
    try {
      Object.keys(sessionStorage)
        .filter((name) => name.startsWith(KEY) && name !== KEY + except)
        .forEach((name) => sessionStorage.removeItem(name));
    } catch (_error) { /* Nothing was stored. */ }
  },
};

export function statusLine() {
  // The place stays on the page all the time. Screen readers read what is put into it.
  const status = document.querySelector('[data-status]');
  return (words, look = 'info') => {
    const line = document.createElement('p');
    line.className = `alert alert-${look}`;
    line.append(Object.assign(document.createElement('span'), { textContent: words }));
    status.replaceChildren(...(words ? [line] : []));
  };
}
