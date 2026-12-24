/*
 * Accounts App JavaScript (accounts/static/accounts/js/accounts.js)
 * Loaded on login, MFA verification, invitation activation, account security, and invite staff views.
 */

document.addEventListener('DOMContentLoaded', () => {
  // Normalize whitespace on 6-digit TOTP or recovery code inputs
  const mfaInput = document.getElementById('id_code');
  if (mfaInput) {
    mfaInput.addEventListener('input', () => {
      const cleaned = mfaInput.value.replace(/\s+/g, '').toUpperCase();
      if (cleaned !== mfaInput.value) {
        mfaInput.value = cleaned;
      }
    });
  }

  // Live minimum-length indicator on password setup / activation forms
  const newPasswordInput = document.querySelector('input[type="password"][name*="password1"], input[type="password"][name="new_password1"]');
  if (newPasswordInput) {
    const meter = document.createElement('span');
    meter.className = 'accounts-pw-meter';
    meter.setAttribute('aria-live', 'polite');
    newPasswordInput.insertAdjacentElement('afterend', meter);

    const syncMeter = () => {
      const len = newPasswordInput.value.length;
      if (len === 0) {
        meter.textContent = '';
        meter.classList.remove('is-strong');
      } else if (len < 10) {
        meter.textContent = `Password length: ${len}/10 characters minimum`;
        meter.classList.remove('is-strong');
      } else {
        meter.textContent = `Password length: ${len} characters (meets minimum length)`;
        meter.classList.add('is-strong');
      }
    };
    newPasswordInput.addEventListener('input', syncMeter);
    syncMeter();
  }

  // Prevent accidental double submissions on auth/security forms
  document.querySelectorAll('body[data-app="accounts"] form').forEach((form) => {
    form.addEventListener('submit', () => {
      const btn = form.querySelector('button[type="submit"]');
      if (btn && !btn.disabled) {
        btn.dataset.originalLabel = btn.textContent || '';
        btn.disabled = true;
        btn.textContent = 'Processing...';
      }
    });
  });
});
