'use strict';
const navToggle = document.querySelector('.studio-nav-toggle');
if (navToggle) {
  navToggle.addEventListener('click', () => {
    const open = navToggle.getAttribute('aria-expanded') !== 'true';
    navToggle.setAttribute('aria-expanded', String(open));
    document.querySelector('.studio-navigation').classList.toggle('is-open', open);
  });
}
const search = document.querySelector('[data-opportunity-search]');
if (search) {
  const filters = [...document.querySelectorAll('[data-opportunity-filter]')];
  const cards = [...document.querySelectorAll('[data-opportunity]')];
  const tally = document.querySelector('[data-opportunity-tally]');
  const empty = document.querySelector('[data-opportunity-empty]');
  let filter = 'all';
  const refresh = () => {
    const term = search.value.trim().toLowerCase();
    let matches = 0;
    cards.forEach(card => {
      const match = (filter === 'all' || card.dataset[filter] === 'yes') && card.dataset.keywords.toLowerCase().includes(term);
      card.hidden = !match;
      if (match) matches++;
    });
    if (tally) tally.textContent = `${matches} ${matches === 1 ? 'opportunity' : 'opportunities'}`;
    if (empty) empty.hidden = matches !== 0;
  };
  filters.forEach(button => button.addEventListener('click', () => {
    filter = button.dataset.opportunityFilter;
    filters.forEach(item => item.setAttribute('aria-pressed', String(item === button)));
    refresh();
  }));
  search.addEventListener('input', refresh);
  refresh();
}
document.querySelectorAll('[data-studio-dialog-close]').forEach(button => {
  button.addEventListener('click', () => button.closest('dialog').close());
});
