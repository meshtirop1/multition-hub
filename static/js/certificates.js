/* "Choose all" above a list of people. Without this script everybody is ticked one by one. */
document.addEventListener('DOMContentLoaded', () => {
  const line = document.querySelector('[data-cert-all]');
  const people = [...document.querySelectorAll('input[name="chosen"]')];
  if (!line || !people.length) return;
  const all = line.querySelector('[data-cert-all-box]');
  const show = () => {
    const ticked = people.filter((person) => person.checked).length;
    all.checked = ticked === people.length;
    all.indeterminate = ticked > 0 && ticked < people.length;
  };
  all.addEventListener('change', () => people.forEach((person) => { person.checked = all.checked; }));
  people.forEach((person) => person.addEventListener('change', show));
  line.hidden = false;
  show();
});
