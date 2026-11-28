// Shared range and toggle behavior for the board and the calendar.
window.jrcCardSelection = ({ cards, selectable, mark, onChange }) => {
  let anchor = null;
  const selected = () => cards().filter(card => card.classList.contains('is-selected'));
  function update() {
    const chosen = selected();
    if (!chosen.length) anchor = null;
    onChange(chosen);
  }
  function add(card) {
    if (!card.classList.contains('is-selected')) {
      mark(card, true);
      anchor = card;
    }
    update();
  }
  function toggle(card) {
    mark(card, !card.classList.contains('is-selected'));
    anchor = card;
    update();
  }
  function range(card) {
    const visible = cards().filter(other => selectable(other) && !other.hidden && other.getClientRects().length);
    const from = visible.indexOf(anchor), to = visible.indexOf(card);
    if (from < 0) {
      mark(card, true);
      anchor = card;
    } else if (to >= 0) {
      visible.slice(Math.min(from, to), Math.max(from, to) + 1).forEach(other => mark(other, true));
    }
    update();
  }
  function clear() {
    selected().forEach(card => mark(card, false));
    update();
  }
  return { selected, update, add, toggle, range, clear };
};
