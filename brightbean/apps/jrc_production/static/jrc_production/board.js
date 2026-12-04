// JR Content board (F3-B02, P2-B09, P2-B23), AGPL-3.0. Trash has its own panel (P2-B26).
// P2-B23: no checkboxes, "⋯" or drag handles. A click opens a card; Shift / Cmd / Ctrl select; the whole
// card drags (a movement threshold tells a drag from a click; on touch only after holding the card);
// a held finger starts selecting on a phone. Every change goes through the one batch endpoint, whose
// refusals carry the concrete reason (services.move_refusal). Notices and confirmations are jrcUI's.
(() => {
  'use strict';
  const root = document.querySelector('[data-board-actions]');
  if (!root) return;
  const ui = window.jrcUI;
  const storageKey = 'jrc-board-action-results';
  const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;
  let busy = false;

  function report(rows, summary) {
    const failures = rows.filter(row => !row.ok && !row.dismissed);
    if (failures.length) {
      ui.toast({
        title: failures.length === 1 ? `Not changed: ${failures[0].title}` : `${plural(failures.length, 'item')} not changed`,
        body: failures.length === 1 ? failures[0].message : failures.map(row => `${row.title}: ${row.message}`).join('\n'),
        tone: 'error',
      });
    }
    const done = rows.filter(row => row.ok);
    if (!done.length) return;
    const moved = done.filter(row => row.undo || row.drop_undo);
    ui.toast({
      title: summary || (done.length === 1 ? done[0].message : `${plural(done.length, 'item')} changed`),
      body: done.length === 1 ? done[0].title : done.map(row => `${row.title}: ${row.message}`).join('\n'),
      tone: done.every(row => row.changed === false) ? 'info' : 'success',
      actions: moved.length ? [{ label: 'Undo', async run() {
        const action = moved[0].drop_undo ? 'undo_drop' : 'undo_move';
        const back = await send(moved.map(row => ({ id: row.id, title: row.title, token: row.undo || row.drop_undo })), action);
        if (!back) throw new Error('Wait for the current action to finish and try again.');
        if (back.some(row => row.ok)) reloadWith(back); else report(back);
      } }] : [],
    });
  }

  // P2-INT5: requests and the move window come from the shared mover (stage-move.js, P2-B25), which also
  // serves the Stage field of the content detail; the board keeps its notices, Undo and reload (P2-B23).
  // items: [{id, stage, title}]; send returns the per-item results (also for a lost connection).
  const mover = window.jrcStageMove.create({
    url: root.dataset.boardActions,
    onBusy: on => { busy = on; if (on) root.setAttribute('aria-busy', 'true'); else root.removeAttribute('aria-busy'); },
    onSubmit: act,
  });
  const send = (items, action, fields = {}) => mover.send(items, action, fields);
  try {
    const previous = sessionStorage.getItem(storageKey);
    sessionStorage.removeItem(storageKey);
    if (previous) { const saved = JSON.parse(previous); report(saved.rows, saved.summary); }
  } catch { /* Browser storage may be disabled. */ }

  function reloadWith(rows, summary) {
    try { sessionStorage.setItem(storageKey, JSON.stringify({ rows, summary })); } catch { /* Shown below instead. */ }
    location.reload();
  }

  const grid = root.querySelector('.board-grid');
  const quick = document.getElementById('quick-search');
  const mobileStage = document.getElementById('mobile-stage');
  const advanced = root.querySelector('[data-board-filter-form]');
  const activeFilters = advanced ? new FormData(advanced) : new FormData();
  const cards = () => [...grid.querySelectorAll('.board-card')];
  const item = card => ({ id: card.dataset.post, stage: card.dataset.stage, title: card.querySelector('h3')?.textContent.trim() || 'Content' });
  const movesOf = card => (card.dataset.moves || '').split(' ').filter(Boolean);
  const stageLabel = stage => grid.querySelector(`.board-column[data-stage="${stage}"]`)?.getAttribute('aria-label') || stage;
  const dialogOpen = () => Boolean(document.querySelector('dialog[open]'));

  // ---- Counts (quick filter, removed and added cards) ----
  function refreshCounts() {
    for (const column of grid.querySelectorAll('.board-column')) {
      const list = column.querySelector('.board-cards');
      const all = [...list.querySelectorAll('.board-card')];
      const shown = all.filter(card => !card.hidden).length;
      column.querySelector('[data-stage-count]').textContent = shown;
      column.classList.toggle('is-empty', shown === 0);
      if (!all.length && !list.querySelector('.board-empty')) {
        const empty = document.createElement('p'); empty.className = 'board-empty'; empty.textContent = 'Empty'; list.append(empty);
      }
      if (all.length) list.querySelector('.board-empty')?.remove();
      const option = mobileStage.querySelector(`option[value="${column.dataset.stage}"]`);
      if (option && !column.hidden) option.textContent = `${option.dataset.label} (${shown})`;
    }
    const total = root.querySelector('[data-board-total]');
    if (total) {
      const count = cards().length;
      total.dataset.boardTotal = String(count);
      total.textContent = plural(count, 'item');
    }
    document.getElementById('board-no-results').hidden = cards().some(card => !card.hidden);
  }

  // ---- Selection: Shift = range, Cmd/Ctrl = add or remove, a held finger on touch (JRC-4, JRC-5) ----
  const bar = root.querySelector('.board-bulk');
  const selectable = card => card.dataset.selectable === '1';
  let touchSelecting = false;
  function mark(card, on) {
    card.classList.toggle('is-selected', on);
    // Keep the state on the focusable link, so navigating cards announces their selection too.
    if (selectable(card)) card.querySelector('.board-card-link').setAttribute('aria-describedby', on ? 'board-card-selected' : 'board-card-unselected');
  }
  function showSelection(chosen) {
    if (bar) {
      bar.hidden = !chosen.length;
      bar.querySelector('#selection-count').textContent = `${chosen.length} selected`;
      // Each action shows when at least one selected card allows it (Approve has its own button, so
      // Move is for other stages or for asking for approval). Cards added in place count the same.
      const offer = (selector, allowed) => { bar.querySelector(selector).hidden = !chosen.some(allowed); };
      offer('[data-bulk-move]', card => movesOf(card).some(stage => stage !== 'approved' || card.dataset.canApprove !== '1'));
      offer('[data-bulk-approve]', card => card.dataset.canApprove === '1');
      offer('[data-bulk-trash]', card => card.dataset.canTrash === '1');
    }
    root.classList.toggle('is-selecting', chosen.length > 0);
    if (!chosen.length) touchSelecting = false;
  }
  const {
    selected, update: updateSelection, add: addSelection, toggle, range: selectRange, clear: clearSelection,
  } = window.jrcCardSelection({ cards, selectable, mark, onChange: showSelection });
  document.getElementById('clear-selection')?.addEventListener('click', clearSelection);
  root.addEventListener('click', event => {
    if (!event.defaultPrevented && !event.target.closest('.board-card, .board-bulk, #card-action-menu, dialog, button, a, input, label, select')) {
      clearSelection();
    }
  });

  // A gesture that dragged or held a card must not also open it.
  let suppressClick = false, lastPointer = 'mouse';
  grid.addEventListener('click', event => {
    const card = event.target.closest('.board-card');
    if (suppressClick) {
      suppressClick = false;
      event.preventDefault();
      if (card) event.stopImmediatePropagation();
      return;
    }
    if (!card) return;
    const modifier = event.shiftKey || event.metaKey || event.ctrlKey;
    const tapToSelect = touchSelecting && lastPointer !== 'mouse';
    if (!modifier && !tapToSelect) return; // An ordinary click opens the content (the title link covers the card).
    if (!selectable(card)) { if (tapToSelect) event.preventDefault(); return; }
    event.preventDefault();
    if (event.shiftKey) selectRange(card); else toggle(card);
  }, true);

  // ---- Title filter on this board, Find more = the full search (JRC-7) ----
  function filter() {
    const needle = quick.value.trim().toLocaleLowerCase();
    // After Find more the server already narrowed the board; the same text must not hide its results.
    const serverQuery = (root.dataset.boardQuery || '').trim().toLocaleLowerCase();
    for (const card of cards()) {
      card.hidden = Boolean(needle) && needle !== serverQuery && !card.querySelector('h3').textContent.toLocaleLowerCase().includes(needle);
      if (card.hidden) mark(card, false);
    }
    refreshCounts();
    updateSelection();
  }
  quick?.addEventListener('input', filter);
  const helpToggle = root.querySelector('.board-help-toggle');
  helpToggle?.addEventListener('click', () => {
    const help = document.getElementById('board-help');
    help.hidden = !help.hidden;
    helpToggle.setAttribute('aria-expanded', String(!help.hidden));
  });

  // ---- Actions ----
  async function act(items, action, fields = {}) {
    finish(await mover.withAlternatives(items, action, fields));
  }
  function finish(rows) {
    if (!rows?.length) return;
    // Nothing changed: explain where the board is; otherwise reload it and show the results there.
    if (rows.some(row => row.ok && row.changed !== false)) reloadWith(rows); else report(rows);
  }
  function removeCards(ids) {
    for (const id of ids) grid.querySelector(`.board-card[data-post="${id}"]`)?.remove();
    refreshCounts();
    updateSelection();
  }
  async function trash(chosen) {
    chosen = chosen.filter(card => card.dataset.canTrash === '1');
    if (!chosen.length) return;
    const items = chosen.map(item);
    const question = items.length === 1 ? `Move “${items[0].title}” to Trash?` : `Move ${items.length} selected items to Trash?`;
    if (!await ui.confirm(question, { title: 'Move to Trash', confirmLabel: 'Move to Trash' })) return;
    const rows = await send(items, 'trash');
    if (!rows) return;
    const moved = rows.filter(row => row.ok);
    if (rows.some(row => !row.ok)) report(rows.filter(row => !row.ok));
    if (!moved.length) return;
    removeCards(moved.map(entry => entry.id));
    const reversible = moved.filter(row => row.trash_undo);
    ui.toast({
      title: `${plural(moved.length, 'item')} moved to Trash`,
      body: reversible.some(row => row.clears_publication_date)
        ? 'Undo will restore content without its scheduled publication date.' : '',
      tone: 'success',
      actions: reversible.length ? [{ label: 'Undo', async run() {
        const back = await send(reversible.map(row => ({ id: row.id, title: row.title, token: row.trash_undo })), 'restore');
        if (!back) throw new Error('Wait for the current action to finish and try again.');
        const restored = back.filter(row => row.ok).length;
        if (restored) reloadWith(back, restored > 1 ? `${restored} items restored from Trash` : undefined);
        else report(back);
      } }] : [],
    });
  }

  // The window and the move rule are shared with the detail's Stage (stage-move.js).
  const describe = card => ({ ...item(card), canApprove: card.dataset.canApprove === '1', moves: movesOf(card), card });
  const openAction = (chosen, target = '', kind = 'move') => mover.openAction(chosen.map(describe), target, kind);
  bar?.querySelector('[data-bulk-move]')?.addEventListener('click', () => openAction(selected()));
  bar?.querySelector('[data-bulk-approve]')?.addEventListener('click', () => openAction(selected(), 'approved', 'approve'));
  bar?.querySelector('[data-bulk-trash]')?.addEventListener('click', () => trash(selected()));
  // Approved needs the comment field, Ready the date; a move nobody may make is sent so the server says why.
  const moveTo = (chosen, target) => mover.move(chosen.map(describe), target);

  const canDropHere = (card, target) => card.dataset.stage !== target
    || target === 'script' && card.dataset.dropScript === '1';

  function offersDrop(card, target) {
    if (target === 'published') return card.dataset.dropPublished === '1';
    if (target === 'ready' && card.dataset.waitingForApproval === '1') return card.dataset.dropReady === '1';
    return target === 'script' && card.dataset.dropScript === '1' || movesOf(card).includes(target);
  }

  async function dropOnStage(chosen, stage) {
    const items = chosen.filter(card => canDropHere(card, stage)).map(describe);
    if (stage === 'ready') {
      const needsApproval = ({ card }) => card.dataset.waitingForApproval === '1';
      const waiting = items.filter(needsApproval);
      if (!waiting.length) return mover.move(items, stage);
      const scheduling = items.filter(entry => !needsApproval(entry));
      const rows = await confirmDrop(waiting, stage);
      if (scheduling.length) {
        const fields = scheduling.some(entry => entry.moves.includes(stage))
          ? await new Promise(resolve => mover.openAction(scheduling, stage, 'move', resolve))
          : { stage };
        if (fields) rows.push(...(await mover.withAlternatives(scheduling, 'move', fields) || []));
      }
      finish(rows);
    } else if (['script', 'published'].includes(stage)) {
      finish(await confirmDrop(items, stage));
    } else {
      mover.move(items, stage);
    }
  }

  async function confirmDrop(items, stage) {
    const preview = await send(items, 'preview_drop', { stage });
    if (!preview) return [];
    const eligible = preview.filter(row => row.ok);
    const refused = preview.filter(row => !row.ok);
    if (!eligible.length) return refused;
    const count = eligible.length;
    const outputs = eligible.reduce((total, row) => total + row.count, 0);
    const changed = plural(outputs, 'output');
    if (stage === 'published') {
      if (!await ui.confirm(`Mark ${count} ${count === 1 ? 'content' : 'contents'} (${changed}) as published?`,
        { title: 'Mark as published', confirmLabel: 'Mark as published', danger: false })) return refused;
    } else if (stage === 'ready') {
      if (!await ui.confirm(`Approve ${changed} waiting for review?`,
        { title: 'Approve outputs', confirmLabel: 'Approve', danger: false })) return refused;
    } else if (outputs) {
      if (!await ui.confirm(`This clears the publication plan of ${changed}.`,
        { title: 'Move to Script', confirmLabel: 'Move to Script', danger: false })) return refused;
    }

    const confirmed = eligible.map(row => ({ ...items.find(item => item.id === row.id), token: row.drop_token }));
    return refused.concat(await send(confirmed, 'drop', { stage }) || []);
  }
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.defaultPrevented && menu.hidden && !dialogOpen() && selected().length) {
      clearSelection();
      event.preventDefault();
    }
  });

  // ---- Card menu: right-click, or the context-menu key / Shift+F10 on a focused card (JRC-5) ----
  const menu = document.getElementById('card-action-menu');
  let menuSource = null;
  function closeMenu(focus = false) { if (menu.hidden) return; menu.hidden = true; if (focus) menuSource?.focus(); }
  function showMenu(card, x, y) {
    menu.replaceChildren();
    menuSource = card.querySelector('.board-card-link');
    const add = (label, callback) => {
      const button = document.createElement('button');
      button.type = 'button'; button.role = 'menuitem'; button.textContent = label;
      button.addEventListener('click', () => { closeMenu(); callback(); });
      menu.append(button);
    };
    const open = document.createElement('a');
    open.href = menuSource.href; open.textContent = 'Open content'; open.role = 'menuitem';
    menu.append(open);
    if (selectable(card)) add(card.classList.contains('is-selected') ? 'Deselect' : 'Select', () => toggle(card));
    for (const value of movesOf(card)) {
      const label = value === 'approved' ? (card.dataset.canApprove === '1' ? 'Approve…' : 'Request approval…') : `Move to ${stageLabel(value)}${value === 'ready' ? '…' : ''}`;
      add(label, () => moveTo([card], value));
    }
    if (card.dataset.canTrash === '1') add('Move to Trash…', () => trash([card]));
    add('Copy link', async () => {
      try { await navigator.clipboard.writeText(menuSource.href); ui.toast({ title: 'Link copied', tone: 'success', body: item(card).title }); }
      catch { ui.alert(`Copy this content link: ${menuSource.href}`); }
    });
    menu.hidden = false; menu.style.left = '8px'; menu.style.top = '8px';
    const box = menu.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(x, innerWidth - box.width - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min(y, innerHeight - box.height - 8))}px`;
    menu.querySelector('[role=menuitem]').focus();
  }
  grid.addEventListener('contextmenu', event => {
    const card = event.target.closest('.board-card');
    if (!card) return;
    event.preventDefault();
    // A held finger selects (and drags); the phone's own long-press menu would cover the board.
    if (lastPointer === 'mouse') showMenu(card, event.clientX, event.clientY);
  });
  grid.addEventListener('keydown', event => {
    const card = event.target.closest('.board-card');
    if (!card || !(event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10'))) return;
    event.preventDefault();
    const box = card.getBoundingClientRect();
    showMenu(card, box.left + 12, box.top + 24);
  });
  document.addEventListener('pointerdown', event => { if (!event.target.closest('#card-action-menu')) closeMenu(); });
  document.addEventListener('keydown', event => {
    if (menu.hidden) return;
    if (event.key === 'Escape') { closeMenu(true); event.preventDefault(); }
    if (event.key === 'Tab') closeMenu();
    if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      const entries = [...menu.querySelectorAll('[role=menuitem]')];
      const index = entries.indexOf(document.activeElement);
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? entries.length - 1 : (index + (event.key === 'ArrowDown' ? 1 : -1) + entries.length) % entries.length;
      entries[next].focus(); event.preventDefault();
    }
  });

  // ---- Drag the whole card (JRC-6) ----
  const DRAG_DISTANCE = 6, TOUCH_SLOP = 10, HOLD_MS = 450;
  let press = null, drag = null;
  function scrollParent(element) {
    for (let node = element.parentElement; node; node = node.parentElement) {
      const style = getComputedStyle(node);
      if (/(auto|scroll)/.test(style.overflowY) && node.scrollHeight > node.clientHeight) return node;
    }
    return document.scrollingElement;
  }
  function highlight(column) {
    if (drag.column === column) return;
    drag.column?.classList.remove('is-drop-target', 'is-drop-refused');
    drag.column = column && drag.cards.some(card => canDropHere(card, column.dataset.stage)) ? column : null;
    if (!drag.column) return;
    drag.column.classList.add('is-drop-target');
    // Allowed for none of the dragged cards: still droppable, the server then says why.
    drag.column.classList.toggle('is-drop-refused', !drag.cards.some(card => offersDrop(card, drag.column.dataset.stage)));
  }
  function startDrag() {
    const card = press.card;
    clearTimeout(press.timer);
    const group = card.classList.contains('is-selected') ? selected() : [card];
    const box = card.getBoundingClientRect();
    const ghost = card.cloneNode(true);
    ghost.dataset.boardProperties = root.dataset.boardProperties;
    ghost.classList.add('board-drag-ghost');
    ghost.classList.remove('is-selected');
    ghost.removeAttribute('data-post');
    ghost.setAttribute('aria-hidden', 'true');
    ghost.style.width = `${box.width}px`;
    if (group.length > 1) {
      const badge = document.createElement('span'); badge.className = 'board-drag-count'; badge.textContent = String(group.length); ghost.append(badge);
    }
    document.body.append(ghost);
    drag = { card, cards: group, ghost, dx: press.x - box.left, dy: press.y - box.top, x: press.x, y: press.y, column: null, frame: 0 };
    group.forEach(other => other.classList.add('is-dragging'));
    document.body.classList.add('board-is-dragging');
    suppressClick = true;
    closeMenu();
    drag.frame = requestAnimationFrame(autoScroll);
  }
  function moveDrag(x, y) {
    drag.x = x; drag.y = y;
    drag.ghost.style.transform = `translate(${x - drag.dx}px, ${y - drag.dy}px) rotate(1.5deg)`;
    highlight(document.elementFromPoint(x, y)?.closest('.board-column') || null);
  }
  // Near an edge the board scrolls: sideways in the column row, up and down inside a column (or the
  // page on a phone, where the columns are stacked).
  function autoScroll() {
    if (!drag) return;
    const edge = 48, step = 14;
    const area = grid.getBoundingClientRect();
    if (grid.scrollWidth > grid.clientWidth) {
      if (drag.x > area.right - edge) grid.scrollLeft += step;
      else if (drag.x < area.left + edge) grid.scrollLeft -= step;
    }
    const column = drag.column || document.elementFromPoint(drag.x, drag.y)?.closest('.board-column');
    const vertical = column && column.scrollHeight > column.clientHeight ? column : scrollParent(grid);
    const box = vertical === document.scrollingElement ? { top: 0, bottom: innerHeight } : vertical.getBoundingClientRect();
    if (drag.y > box.bottom - edge) vertical.scrollTop += step;
    else if (drag.y < box.top + edge) vertical.scrollTop -= step;
    highlight(document.elementFromPoint(drag.x, drag.y)?.closest('.board-column') || null);
    drag.frame = requestAnimationFrame(autoScroll);
  }
  function endDrag(dropped) {
    if (!drag) return;
    cancelAnimationFrame(drag.frame);
    const { cards: group, column } = drag;
    drag.ghost.remove();
    column?.classList.remove('is-drop-target', 'is-drop-refused');
    group.forEach(other => other.classList.remove('is-dragging'));
    document.body.classList.remove('board-is-dragging');
    drag = null;
    if (dropped && column) dropOnStage(group, column.dataset.stage);
  }
  function endPress() { if (press) clearTimeout(press.timer); press = null; }
  grid.addEventListener('dragstart', event => event.preventDefault());
  grid.addEventListener('pointerdown', event => {
    lastPointer = event.pointerType;
    suppressClick = false;
    if (event.button !== 0 || drag || busy) return;
    const card = event.target.closest('.board-card');
    if (!card) return;
    press = { card, x: event.clientX, y: event.clientY, id: event.pointerId, type: event.pointerType, held: false, timer: 0 };
    if (event.pointerType === 'mouse') return;
    // Touch: a quick swipe scrolls; holding the card selects it, and moving the held finger drags it.
    press.timer = setTimeout(() => {
      if (!press || press.card !== card) return;
      press.held = true;
      if (selectable(card)) {
        touchSelecting = true;
        addSelection(card);
        suppressClick = true;
        navigator.vibrate?.(12);
      }
    }, HOLD_MS);
  });
  window.addEventListener('pointermove', event => {
    if (!press || event.pointerId !== press.id) return;
    const distance = Math.hypot(event.clientX - press.x, event.clientY - press.y);
    if (!drag) {
      if (press.type === 'mouse') { if (distance > DRAG_DISTANCE && event.buttons & 1) startDrag(); }
      else if (!press.held) { if (distance > TOUCH_SLOP) endPress(); }
      else if (distance > DRAG_DISTANCE) startDrag();
    }
    if (drag) { event.preventDefault(); moveDrag(event.clientX, event.clientY); }
  });
  window.addEventListener('pointerup', event => {
    if (!press || event.pointerId !== press.id) return;
    if (drag) { moveDrag(event.clientX, event.clientY); endDrag(true); }
    endPress();
  });
  window.addEventListener('pointercancel', event => {
    if (!press || event.pointerId !== press.id) return;
    endDrag(false);
    endPress();
  });
  // Once a card is held, the finger moves the card, not the page.
  grid.addEventListener('touchmove', event => { if (press?.held || drag) event.preventDefault(); }, { passive: false });
  window.addEventListener('blur', () => { endDrag(false); endPress(); });

  // ---- New content made in the window (base page) appears on this board when the filters show it ----
  document.addEventListener('jrc:content-created', event => {
    const data = event.detail || {};
    const channel = root.dataset.boardChannel || '';
    const accounts = data.accounts || [];
    const shown = !root.dataset.boardQuery && (!channel || (channel === 'none' ? !accounts.length : accounts.includes(channel)));
    const list = grid.querySelector(`.board-column[data-stage="${data.stage}"] .board-cards`);
    if (!shown || !list || !data.card) return;
    const template = document.createElement('template');
    template.innerHTML = data.card.trim();
    const card = template.content.querySelector('.board-card');
    if (!card || card.dataset.client !== root.querySelector('.board-views')?.dataset.client || list.closest('section').hidden) return;
    const category = activeFilters.get('category');
    const author = activeFilters.get('author');
    if (category && category !== card.dataset.category) return;
    if (author && author !== card.dataset.author) return;
    if (activeFilters.has('only_mine') && card.dataset.author !== root.dataset.boardUser) return;
    const start = activeFilters.get('date_from');
    const end = activeFilters.get('date_to');
    const day = card.querySelector('[data-board-date]')?.dataset.boardDate;
    if ((start || end) && (!day || (start && day < start) || (end && day > end))) return;
    // Board order (P2-B03): dated cards first by date, then undated ones in creation order.
    const when = card.querySelector('time')?.getAttribute('datetime');
    const before = when
      ? [...list.querySelectorAll('.board-card')].find(other => { const date = other.querySelector('time')?.getAttribute('datetime'); return !date || date > when; })
      : null;
    list.insertBefore(card, before || null);
    refreshCounts();
    filter();
    card.classList.add('is-new');
    card.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  });
  filter();
})();
