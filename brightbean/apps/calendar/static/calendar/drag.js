window.jrcCalendarDrag = (grid, { on, selection, canStart, onHold, onDrop, onCancel }) => {
  const selector = '.calendar-output.is-draggable';
  const dropSelector = '.cal-drop';
  const scroller = grid.closest('main') || document.scrollingElement;
  const wallTime = value => Date.parse(`${value.length === 10 ? value + 'T00:00' : value}Z`);
  const dateTime = value => new Date(value).toISOString().slice(0, 16);
  const cellDate = cell => cell.dataset.dropDate || cell.dataset.dropDatetime;
  const dateLabel = new Intl.DateTimeFormat('en', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
  let press, drag, suppressClick = false;

  function startDrag() {
    const { card } = press;
    const source = card.closest(dropSelector);
    const chosen = card.classList.contains('is-selected') ? selection.selected() : [];
    const cards = [...new Map([card, ...chosen].map(output => [output.dataset.calendarOutput, output])).values()];
    const ids = new Set(cards.map(output => output.dataset.calendarOutput));
    const originals = [...grid.querySelectorAll('[data-calendar-output]')]
      .filter(output => ids.has(output.dataset.calendarOutput));
    const preview = document.createElement('div');
    preview.className = 'calendar-drag-preview';
    preview.setAttribute('aria-hidden', 'true');
    const box = card.getBoundingClientRect();
    preview.style.width = `${Math.min(box.width, 272)}px`;
    const stack = document.createElement('div');
    stack.className = 'calendar-drag-stack';
    stack.inert = true;
    preview.append(stack);
    // A compact stack stays usable on a phone even for selections spanning many days.
    for (const output of cards.slice(0, 3).reverse()) {
      const copy = output.cloneNode(true);
      copy.classList.remove('is-selected');
      copy.removeAttribute('data-calendar-output');
      copy.querySelector('[data-output-menu]')?.remove();
      stack.append(copy);
    }
    const label = document.createElement('span');
    const outside = document.createElement('ul');
    if (cards.length > 1) {
      label.className = 'calendar-drag-count';
      label.textContent = `${cards.length} outputs`;
      outside.className = 'calendar-drag-outside';
      outside.hidden = true;
      outside.tabIndex = -1;
      preview.append(label, outside);
    }
    document.body.append(preview);
    originals.forEach(output => output.classList.add('calendar-drag-origin'));
    const layout = source.closest('.calendar-desktop-grid, .calendar-mobile-agenda') || grid;
    const cells = new Map([...layout.querySelectorAll(dropSelector)].map(cell => [cellDate(cell), cell]));
    const revisions = Object.fromEntries(cards.map(output => [output.dataset.calendarOutput, output.dataset.outputDateRevision]));
    drag = {
      card, cards, originals, source, cells, preview, label, outside, revisions, highlights: [], target: null, fields: null,
    };
    suppressClick = true;
    grid.classList.add('cal-dragging');
    drag.frame = requestAnimationFrame(autoScroll);
  }

  function clearTargets() {
    for (const [cell, label] of drag.highlights) {
      cell.classList.remove('cal-drop-active');
      label?.remove();
    }
    drag.highlights = [];
  }

  function showTargets(target) {
    if (target === drag.target) return;
    clearTargets();
    drag.target = target;
    drag.fields = null;
    const { card, cards, cells, source, label, outside, revisions } = drag;
    outside.replaceChildren();
    outside.hidden = true;
    if (cards.length > 1) label.textContent = `${cards.length} outputs`;
    if (!target || target === source) return;
    const { dropDate, dropDatetime } = target.dataset;
    if (cards.length === 1) {
      drag.fields = dropDate ? { new_date: dropDate } : { new_datetime: dropDatetime };
      target.classList.add('cal-drop-active');
      drag.highlights.push([target]);
      return;
    }

    // Treat local dates as a continuous wall clock here, just as on the server
    // before it checks whether the shifted local times exist in the workspace zone.
    const delta = wallTime(cellDate(target)) - wallTime(cellDate(source));
    const sourceTime = card.dataset.outputDate;
    const anchorTime = dateTime(wallTime(sourceTime) + delta);
    drag.fields = {
      action: 'shift_date', anchor: card.dataset.calendarOutput,
      source_revisions: JSON.stringify(revisions),
      ...(dropDate ? { new_date: anchorTime.slice(0, 10) } : { new_datetime: anchorTime }),
    };

    const destinations = new Map();
    for (const output of cards) {
      const shiftedTime = wallTime(output.dataset.outputDate) + delta;
      const shifted = dateTime(shiftedTime);
      const key = dropDate ? shifted.slice(0, 10) : shifted.slice(0, 13) + ':00';
      const cell = cells.get(key);
      const format = output.querySelector('.calendar-format-label').textContent;
      const title = output.querySelector('.calendar-output-title').textContent;
      const description = `${format} · ${title}`;
      if (!cell) {
        const item = document.createElement('li');
        const time = document.createElement('time');
        time.dateTime = shifted;
        time.textContent = `${dateLabel.format(shiftedTime)} · ${shifted.slice(11)}`;
        item.append(description, time);
        outside.append(item);
        continue;
      }
      if (!destinations.has(cell)) destinations.set(cell, []);
      destinations.get(cell).push(description);
    }
    for (const [cell, titles] of destinations) {
      const marker = document.createElement('span');
      marker.className = 'calendar-drop-preview';
      marker.textContent = titles.length === 1 ? titles[0] : `${titles.length} outputs`;
      marker.title = titles.join('\n');
      cell.classList.add('cal-drop-active');
      cell.append(marker);
      drag.highlights.push([cell, marker]);
    }
    if (outside.childElementCount) {
      label.textContent += ` · ${outside.childElementCount} outside this view`;
      outside.hidden = false;
    }
  }

  function targetAt(x, y) {
    const underneath = document.elementsFromPoint(x, y).find(element => !drag.preview.contains(element));
    const cell = underneath?.closest(dropSelector);
    return cell && drag.cells.get(cellDate(cell)) === cell ? cell : null;
  }

  function moveDrag(x, y) {
    drag.x = x;
    drag.y = y;
    showTargets(targetAt(x, y));
    const { preview, target } = drag;
    const width = preview.offsetWidth;
    const height = preview.offsetHeight;
    const touch = press.type === 'touch';
    const left = touch ? x - width / 2
      : x + width + 20 < innerWidth ? x + 12 : x - width - 12;
    // Keep the agenda's date heading readable when the preview sits above a destination.
    const heading = touch ? target?.querySelector('.calendar-agenda-heading') : null;
    const upperEdge = heading ? Math.min(y - 16, heading.getBoundingClientRect().top - 8) : y - 16;
    const above = upperEdge - height;
    let top = above >= 8 ? above : y + 24;
    if (touch && target?.classList.contains('cal-drop-active')) {
      const markers = [...grid.querySelectorAll('.calendar-drop-preview')]
        .map(marker => marker.getBoundingClientRect());
      const previewLeft = Math.max(8, Math.min(left, innerWidth - width - 8));
      const overlapsMarker = candidate => markers.some(marker =>
        previewLeft < marker.right && previewLeft + width > marker.left
        && candidate < marker.bottom && candidate + height > marker.top);
      if (overlapsMarker(top)) {
        const bounds = target.getBoundingClientRect();
        const candidates = [bounds.top - height - 8, bounds.bottom + 8, 8, innerHeight - height - 8]
          .filter(candidate => candidate >= 8 && candidate + height <= innerHeight && !overlapsMarker(candidate));
        if (candidates.length) top = candidates.sort((a, b) => Math.abs(a - top) - Math.abs(b - top))[0];
      }
    }
    preview.style.transform = `translate(${Math.max(8, Math.min(left, innerWidth - width - 8))}px, ${Math.max(8, Math.min(top, innerHeight - height - 8))}px)`;
  }

  function autoScroll() {
    const { x, y } = drag;
    const area = scroller.getBoundingClientRect();
    if (x >= area.left && x < area.right && y >= area.top && y < Math.min(area.bottom, innerHeight)) {
      if (y < Math.max(area.top, 0) + 60) scroller.scrollTop -= 14;
      else if (y > Math.min(area.bottom, innerHeight) - 60) scroller.scrollTop += 14;
    }
    drag.frame = requestAnimationFrame(autoScroll);
  }

  function finish(drop = false, notify = true) {
    clearTimeout(press?.timer);
    press = null;
    if (!drag) return;
    const { cards, fields, frame, originals, preview } = drag;
    cancelAnimationFrame(frame);
    clearTargets();
    preview.remove();
    originals.forEach(output => output.classList.remove('calendar-drag-origin'));
    grid.classList.remove('cal-dragging');
    drag = null;
    if (drop && fields) onDrop(cards, fields);
    else if (notify) onCancel();
  }

  on(grid, 'dragstart', event => event.preventDefault());
  on(window, 'pointerdown', event => { if (event.isPrimary && !drag) suppressClick = false; }, { capture: true });
  on(window, 'click', event => {
    if (!suppressClick || !event.detail) return;
    suppressClick = false;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, { capture: true });
  on(grid, 'pointerdown', event => {
    if (press || !canStart() || !event.isPrimary || event.button !== 0 || event.target.closest('[data-output-menu]')) return;
    const card = event.target.closest('[data-calendar-output]');
    if (!card) return;
    const { clientX: x, clientY: y, pointerId: id, pointerType: type } = event;
    press = { card, x, y, id, type, held: false };
    if (type === 'touch') press.timer = setTimeout(() => {
      press.held = onHold(card);
      suppressClick = press.held;
    }, 450);
  });
  on(window, 'pointermove', event => {
    if (event.pointerId !== press?.id) return;
    if (press.type === 'mouse' && !(event.buttons & 1)) {
      finish();
      return;
    }
    const { clientX: x, clientY: y } = event;
    const distance = Math.hypot(x - press.x, y - press.y);
    if (!drag) {
      if (press.type === 'touch' && !press.held) {
        if (distance > 10) finish();
        return;
      }
      if (distance <= 6 || !canStart() || !press.card.matches(selector)) return;
      startDrag();
    }
    event.preventDefault();
    moveDrag(x, y);
  });
  on(window, 'pointerup', event => {
    if (event.pointerId !== press?.id) return;
    if (drag) showTargets(targetAt(event.clientX, event.clientY));
    finish(true);
  });
  on(window, 'pointercancel', event => { if (event.pointerId === press?.id) finish(); });
  on(scroller, 'scroll', () => { if (drag) moveDrag(drag.x, drag.y); });
  on(window, 'blur', () => finish());
  on(window, 'resize', () => finish());
  on(window, 'keydown', event => {
    if (event.key === 'Escape' && drag) { finish(); event.preventDefault(); }
  }, { capture: true });
  // A swipe before the hold scrolls normally. A held card follows the finger.
  on(grid, 'touchmove', event => {
    if (press?.held && press.card.matches(selector)) event.preventDefault();
  }, { passive: false });

  return { active: () => Boolean(drag), cancel: () => finish(false, false) };
};
