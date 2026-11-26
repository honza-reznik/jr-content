// JR Content board and Trash (F3-B02, P2-B09, P2-B23), AGPL-3.0.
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

  // One notice per action. Errors stay until closed, other notices go after 60 s (P2-B22 rule).
  function report(rows, summary) {
    if (!rows.length) return null;
    const failed = rows.filter(row => !row.ok);
    const done = rows.length - failed.length;
    let title = summary;
    if (!title && rows.length === 1) title = failed.length ? `Not changed: ${rows[0].title}` : rows[0].message;
    if (!title) title = failed.length ? `${plural(done, 'item')} changed, ${failed.length} not changed` : `${plural(done, 'item')} changed`;
    const body = rows.length === 1
      ? (failed.length ? rows[0].message : rows[0].title)
      : (failed.length ? failed : rows).map(row => `${row.title}: ${row.message}`).join('\n');
    return ui.toast({ title, body, tone: failed.length ? 'error' : 'info' });
  }
  try {
    const previous = sessionStorage.getItem(storageKey);
    sessionStorage.removeItem(storageKey);
    if (previous) { const saved = JSON.parse(previous); report(saved.rows || saved, saved.summary); }
  } catch { /* Browser storage may be disabled. */ }

  // items: [{id, stage, title}]; returns the per-item results (also for a lost connection).
  async function send(items, action, fields = {}) {
    if (busy || !items.length) return null;
    busy = true;
    root.setAttribute('aria-busy', 'true');
    const rows = [];
    try {
      for (let offset = 0; offset < items.length; offset += 100) {
        const chunk = items.slice(offset, offset + 100);
        const response = await fetch(root.dataset.boardActions, {
          method: 'POST', credentials: 'same-origin', signal: AbortSignal.timeout(90000),
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': document.querySelector('[name=csrfmiddlewaretoken]').value },
          body: JSON.stringify({ action, items: chunk.map(item => ({ id: item.id, expected_stage: item.stage })), ...fields }),
        });
        if (!response.ok) throw new Error('The action could not be completed. Refresh the page and check the items before trying again.');
        const data = await response.json();
        for (const row of data.results) rows.push({ ...row, title: chunk.find(item => item.id === row.id)?.title || 'Content' });
      }
    } catch (error) {
      rows.push({ ok: false, title: 'Connection', message: error.message || 'Connection lost. Refresh the board to check the result.' });
    } finally {
      busy = false;
      root.removeAttribute('aria-busy');
    }
    return rows;
  }
  function reloadWith(rows, summary) {
    try { sessionStorage.setItem(storageKey, JSON.stringify({ rows, summary })); } catch { /* Shown below instead. */ }
    location.reload();
  }

  if (root.hasAttribute('data-trash-page')) {
    const trashItem = row => ({ id: row.dataset.post, stage: '', title: row.querySelector('.board-trash-title strong')?.textContent || 'Content' });
    async function manage(rows, action) {
      const results = await send(rows.map(trashItem), action);
      if (!results) return;
      if (results.some(row => row.ok)) reloadWith(results); else report(results);
    }
    root.addEventListener('click', async event => {
      const row = event.target.closest('[data-post]');
      if (event.target.closest('[data-restore]')) manage([row], 'restore');
      if (event.target.closest('[data-purge]') && await ui.confirm('Permanently delete this content and its saved work? This cannot be undone.', { title: 'Delete permanently', confirmLabel: 'Delete permanently' })) manage([row], 'purge');
      if (event.target.closest('#empty-trash') && await ui.confirm('Permanently delete all content you may delete in Trash? This cannot be undone.', { title: 'Empty trash', confirmLabel: 'Delete permanently' })) {
        manage([...root.querySelectorAll('[data-post]:has([data-purge])')], 'purge');
      }
    });
    return;
  }

  const grid = root.querySelector('.board-grid');
  const quick = document.getElementById('quick-search');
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
      const option = document.querySelector(`#mobile-stage option[value="${column.dataset.stage}"]`);
      if (option) option.textContent = `${option.dataset.label} (${shown})`;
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
  const selected = () => cards().filter(card => card.classList.contains('is-selected'));
  let anchor = null, touchSelecting = false;
  function mark(card, on) { card.classList.toggle('is-selected', on); }
  function updateSelection() {
    const chosen = selected();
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
    if (!chosen.length) { anchor = null; touchSelecting = false; }
  }
  function clearSelection() { selected().forEach(card => mark(card, false)); updateSelection(); }
  function toggle(card) { mark(card, !card.classList.contains('is-selected')); anchor = card; updateSelection(); }
  function selectRange(card) {
    const order = cards().filter(other => selectable(other) && !other.hidden && other.getClientRects().length);
    if (!anchor || !order.includes(anchor)) { mark(card, true); anchor = card; updateSelection(); return; }
    const [start, end] = [order.indexOf(anchor), order.indexOf(card)].sort((a, b) => a - b);
    order.slice(start, end + 1).forEach(other => mark(other, true));
    updateSelection();
  }
  document.getElementById('clear-selection')?.addEventListener('click', clearSelection);

  // A gesture that dragged or held a card must not also open it.
  let suppressClick = false, lastPointer = 'mouse';
  grid.addEventListener('click', event => {
    const card = event.target.closest('.board-card');
    if (suppressClick) { suppressClick = false; if (card) { event.preventDefault(); event.stopImmediatePropagation(); } return; }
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
  const controls = root.querySelector('[data-board-controls]');
  controls?.querySelector('[data-board-channel-filter]')?.addEventListener('change', () => {
    // The channel filter applies at once; text typed only to filter titles is not sent as a search.
    quick.value = root.dataset.boardQuery || '';
    controls.requestSubmit();
  });
  const helpToggle = root.querySelector('.board-help-toggle');
  helpToggle?.addEventListener('click', () => {
    const help = document.getElementById('board-help');
    help.hidden = !help.hidden;
    helpToggle.setAttribute('aria-expanded', String(!help.hidden));
  });
  document.getElementById('mobile-stage')?.addEventListener('change', event => {
    if (event.target.value) grid.dataset.mobileStage = event.target.value; else delete grid.dataset.mobileStage;
  });

  // ---- Actions ----
  async function act(chosen, action, fields = {}) {
    const rows = await send(chosen.map(item), action, fields);
    if (!rows) return;
    // Nothing changed: explain where the board is; otherwise reload it and show the results there.
    if (rows.some(row => row.ok)) reloadWith(rows); else report(rows);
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
    const moved = items.filter(entry => rows.some(row => row.ok && row.id === entry.id));
    if (rows.some(row => !row.ok)) report(rows.filter(row => !row.ok));
    if (!moved.length) return;
    removeCards(moved.map(entry => entry.id));
    // JRC-4: Undo brings back exactly the items this action moved.
    const notice = ui.toast({ title: `${plural(moved.length, 'item')} moved to Trash` });
    const undo = document.createElement('button');
    undo.type = 'button'; undo.className = 'board-undo'; undo.textContent = 'Undo';
    undo.addEventListener('click', async () => {
      undo.disabled = true;
      const back = await send(moved, 'restore');
      if (!back) { undo.disabled = false; return; }
      notice.querySelector('.jrc-notice-close')?.click();
      const restored = back.filter(row => row.ok).length;
      if (restored) reloadWith(back, `${plural(restored, 'item')} restored from Trash`); else report(back);
    });
    notice.insertBefore(undo, notice.querySelector('.jrc-notice-close'));
  }

  const dialog = document.getElementById('board-action-dialog');
  const stage = document.getElementById('action-stage');
  let actionCards = [], actionKind = 'move';
  function actionFields() {
    document.getElementById('action-comment-wrap').hidden = stage.value !== 'approved'
      || (actionKind !== 'approve' && actionCards.every(card => card.dataset.canApprove !== '1'));
    document.getElementById('action-date-wrap').hidden = stage.value !== 'ready';
    document.getElementById('action-date').required = stage.value === 'ready';
    document.getElementById('board-action-hint').textContent = stage.value === 'approved'
      ? (actionKind === 'approve' || actionCards.every(card => card.dataset.canApprove === '1') ? 'Confirm approval. Each item follows this client’s review steps. Items you cannot approve stay in place with the reason.' : 'Eligible items will be sent for approval; no review step is skipped.')
      : 'Each item is checked separately. Items that cannot move stay in their stage with the reason.';
  }
  function openAction(chosen, target = '', kind = 'move') {
    if (!chosen.length || busy) return;
    actionCards = chosen;
    actionKind = kind;
    const choices = chosen.length === 1 ? movesOf(chosen[0]) : null;
    for (const option of stage.options) option.disabled = choices !== null && !choices.includes(option.value);
    if (target) stage.value = target;
    else stage.value = [...stage.options].find(option => !option.disabled)?.value || 'idea';
    stage.disabled = Boolean(target);
    document.getElementById('action-date').value = '';
    document.getElementById('action-comment').value = '';
    document.getElementById('board-action-title').textContent = `${stage.value === 'approved' ? 'Approve / request approval' : 'Move content'} · ${plural(chosen.length, 'item')}`;
    actionFields();
    ui.refresh(dialog);
    dialog.showModal();
  }
  stage.addEventListener('change', () => {
    document.getElementById('board-action-title').textContent = `${stage.value === 'approved' ? 'Approve / request approval' : 'Move content'} · ${plural(actionCards.length, 'item')}`;
    actionFields();
  });
  document.getElementById('cancel-board-action').addEventListener('click', () => dialog.close());
  document.getElementById('board-action-form').addEventListener('submit', event => {
    event.preventDefault();
    dialog.close();
    act(actionCards, actionKind, { stage: stage.value, scheduled_at: document.getElementById('action-date').value, comment: document.getElementById('action-comment').value });
  });
  bar?.querySelector('[data-bulk-move]')?.addEventListener('click', () => openAction(selected()));
  bar?.querySelector('[data-bulk-approve]')?.addEventListener('click', () => openAction(selected(), 'approved', 'approve'));
  bar?.querySelector('[data-bulk-trash]')?.addEventListener('click', () => trash(selected()));
  // A move to Approved needs a comment field, Ready a date; elsewhere the move is made at once. When no
  // card may make the move, it is sent anyway so the server explains why (JRC-6).
  function moveTo(chosen, target) {
    chosen = chosen.filter(card => card.dataset.stage !== target);
    if (!chosen.length) return;
    if (['approved', 'ready'].includes(target) && chosen.some(card => movesOf(card).includes(target))) openAction(chosen, target);
    else act(chosen, 'move', { stage: target });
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
      try { await navigator.clipboard.writeText(menuSource.href); ui.toast({ title: 'Link copied', body: item(card).title }); }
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
    drag.column = column && column.dataset.stage !== drag.card.dataset.stage ? column : null;
    if (!drag.column) return;
    drag.column.classList.add('is-drop-target');
    // Allowed for none of the dragged cards: still droppable, the server then says why.
    drag.column.classList.toggle('is-drop-refused', !drag.cards.some(card => movesOf(card).includes(drag.column.dataset.stage)));
  }
  function startDrag() {
    const card = press.card;
    clearTimeout(press.timer);
    const group = card.classList.contains('is-selected') ? selected() : [card];
    const box = card.getBoundingClientRect();
    const ghost = card.cloneNode(true);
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
    if (dropped && column) moveTo(group, column.dataset.stage);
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
        if (!card.classList.contains('is-selected')) { mark(card, true); anchor = card; }
        touchSelecting = true;
        updateSelection();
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
    if (!card) return;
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
  updateSelection();
})();
