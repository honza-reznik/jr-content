window.jrcCalendarActions = (root, { refresh }) => {
  const grid = root.querySelector('#calendar-content');
  const bar = root.querySelector('[data-calendar-bulk]');
  const menu = root.querySelector('[data-calendar-menu]');
  const open = menu.querySelector('[data-calendar-open]');
  const dialog = root.querySelector('[data-calendar-date-dialog]');
  const dateInput = dialog.querySelector('input');
  const ui = window.jrcUI;
  const listeners = new AbortController();
  const on = (node, event, handler, options) => node.addEventListener(event, handler, {
    ...options, signal: listeners.signal,
  });
  const outputSelector = '[data-calendar-output]';
  const toolbar = root.querySelector('.calendar-toolbar');
  const toolbarSize = new ResizeObserver(() => {
    root.style.setProperty('--calendar-toolbar-height', `${toolbar.offsetHeight}px`);
  });
  toolbarSize.observe(toolbar);
  const outputs = () => [...grid.querySelectorAll(outputSelector)];
  const outputOf = event => event.target.closest(outputSelector);
  const linkOf = output => output.querySelector('.calendar-output-link');
  const canDate = output => output.dataset.canDate === '1';
  const canTrash = output => output.dataset.canTrash === '1';
  const canDraft = output => output.dataset.canDraft === '1';
  const canPublish = output => output.dataset.canPublish === '1';
  const selectable = output => canDate(output) || canTrash(output) || canDraft(output) || canPublish(output);
  const mobile = matchMedia('(max-width: 767px)');
  let busy = false, touchSelecting = false, lastPointerType;
  let menuSource, menuButton, menuAnchor, dateTargets = [], dateTrigger;
  let previewActive = false, refreshDeferred = false, readVersion = 0;
  const readVersions = new WeakMap();

  const selection = window.jrcCardSelection({
    cards: outputs, selectable,
    mark(output, selected) {
      output.classList.toggle('is-selected', selected);
      if (selected) linkOf(output).setAttribute('aria-describedby', 'calendar-output-selected');
      else linkOf(output).removeAttribute('aria-describedby');
    },
    onChange(chosen) {
      bar.hidden = !chosen.length;
      bar.querySelector('[data-calendar-count]').textContent = `${chosen.length} selected`;
      bar.querySelector('[data-calendar-bulk-date]').hidden = !chosen.some(canDate);
      bar.querySelector('[data-calendar-bulk-trash]').hidden = !chosen.some(canTrash);
      bar.querySelector('[data-calendar-bulk-draft]').hidden = !chosen.some(canDraft);
      bar.querySelector('[data-calendar-bulk-publish]').hidden = !chosen.some(canPublish);
      if (!chosen.length) touchSelecting = false;
    },
  });

  function closeMenu(restoreFocus = false) {
    if (menu.hidden) return;
    menu.hidden = true;
    menuButton.setAttribute('aria-expanded', 'false');
    if (restoreFocus) menuSource.focus({ preventScroll: true });
  }

  function showMenu(output, source, x, y) {
    closeMenu();
    menuSource = source;
    menuAnchor = source.getBoundingClientRect();
    menuButton = output.querySelector('[data-output-menu]');
    menuButton.setAttribute('aria-expanded', 'true');
    open.href = linkOf(output).href;
    menu.querySelector('[data-calendar-menu-date]').hidden = !canDate(output);
    menu.querySelector('[data-calendar-menu-trash]').hidden = !canTrash(output);
    menu.hidden = false;
    menu.style.left = menu.style.top = '8px';
    const { width, height } = menu.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(x, innerWidth - width - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min(y, innerHeight - height - 8))}px`;
    open.focus({ preventScroll: true });
  }

  on(grid, 'contextmenu', event => {
    const output = outputOf(event);
    if (!output) return;
    event.preventDefault();
    if (lastPointerType !== 'touch') showMenu(output, linkOf(output), event.clientX, event.clientY);
  });

  on(grid, 'keydown', event => {
    const output = outputOf(event);
    if (!output || !(event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10'))) return;
    event.preventDefault();
    const { left, bottom } = event.target.getBoundingClientRect();
    showMenu(output, event.target, left, bottom);
  });

  on(grid, 'click', event => {
    const output = outputOf(event);
    if (!output) return;
    const trigger = event.target.closest('[data-output-menu]');
    if (trigger) {
      if (!menu.hidden && menuButton === trigger) closeMenu(true);
      else {
        const { right, bottom } = trigger.getBoundingClientRect();
        showMenu(output, trigger, right, bottom + 4);
      }
      return;
    }
    if (!selectable(output)) return;
    if (event.shiftKey) {
      event.preventDefault();
      selection.range(output);
    } else if (event.metaKey || event.ctrlKey || (touchSelecting && lastPointerType === 'touch')) {
      event.preventDefault();
      selection.toggle(output);
    }
  }, { capture: true });

  on(document, 'pointerdown', event => {
    if (!menu.contains(event.target) && event.target !== menuButton) closeMenu();
  });
  on(document, 'click', event => {
    if (!outputOf(event) && !bar.contains(event.target) && !menu.contains(event.target) && !event.target.closest('dialog')) {
      selection.clear();
    }
  });
  on(document, 'keydown', event => {
    if (event.defaultPrevented || document.querySelector('dialog[open]')) return;
    if (!menu.hidden) {
      if (event.key === 'Escape') { closeMenu(true); event.preventDefault(); }
      if (event.key === 'Tab') closeMenu(true);
      if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
        const entries = [...menu.querySelectorAll('[role="menuitem"]:not([hidden])')];
        const index = entries.indexOf(document.activeElement);
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? entries.length - 1
          : (index + (event.key === 'ArrowDown' ? 1 : -1) + entries.length) % entries.length;
        entries[next].focus();
        event.preventDefault();
      }
    } else if (event.key === 'Escape' && selection.selected().length) {
      selection.clear();
      event.preventDefault();
    }
  });

  on(grid, 'pointerdown', event => { lastPointerType = event.pointerType; });

  async function send(url, ids, fields) {
    const body = new URLSearchParams(fields);
    ids.forEach(id => body.append('platform_post_ids', id));
    const csrf = document.querySelector('[name=csrfmiddlewaretoken]')?.value
      || document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/)?.[1] || '';
    const response = await fetch(url, {
      method: 'POST', body, signal: AbortSignal.timeout(30000),
      headers: { 'X-CSRFToken': csrf, 'X-Requested-With': 'XMLHttpRequest' },
    });
    if (response.status === 204) return {};
    const result = await response.json().catch(() => null);
    if (!response.ok || !result) throw new Error(result?.error || 'The server could not complete this action.');
    return result;
  }

  async function undoCalendar(url, ids, fields, title) {
    if (busy) return false;
    busy = true;
    try {
      const result = await send(url, ids, fields);
      // The view may have switched to List since the notice was shown.
      window.dispatchEvent(new CustomEvent('post-deleted'));
      if (root.isConnected) await refresh();
      ui.toast({ title: result.message || title, tone: 'success' });
    } finally {
      busy = false;
    }
  }

  function startPreview() {
    previewActive = true;
    readVersion++;
  }

  function endPreview() {
    previewActive = false;
    readVersion++;
  }

  async function changeDate(targets, fields, fromDrag = false) {
    if (busy) return;
    busy = true;
    if (fromDrag) startPreview();
    try {
      const ids = targets.map(target => target.dataset.calendarOutput);
      const result = await send(root.dataset.calendarDateUrl, ids,
        { date_only: '1', with_undo: '1', timezone: targets[0].dataset.outputTimezone, ...fields });
      const moved = result.ids || ids;
      selection.clear();
      if (moved.length) ui.toast({
        title: moved.length === 1 ? 'Publication date updated' : `${moved.length} publication dates updated`,
        tone: 'success',
        actions: result.undo ? [{ label: 'Undo', run: () => undoCalendar(root.dataset.calendarDateUrl, moved,
          { date_only: '1', action: 'undo_date', token: result.undo }) }] : [],
      });
    } catch (error) {
      ui.toast({
        tone: 'error',
        title: fromDrag && targets.length > 1 ? 'Could not move the selection' : 'Could not change the date',
        body: error.message,
      });
      if (!fromDrag) return;
    } finally {
      if (fromDrag) {
        endPreview();
        refreshDeferred = false;
      }
      busy = false;
    }
    await refresh();
  }

  function showDate(targets, trigger) {
    dateTargets = targets.filter(canDate);
    if (!dateTargets.length || busy) return;
    dateTrigger = trigger;
    dateInput.value = dateTargets[0].dataset.outputDate;
    dialog.querySelector('[data-calendar-zone]').textContent = dateTargets[0].dataset.outputTimezone;
    dialog.showModal();
    dateInput.focus();
  }

  async function trash(targets) {
    const chosen = targets.filter(canTrash);
    if (!chosen.length || busy) return;
    const label = chosen.length === 1 ? 'output' : `${chosen.length} outputs`;
    const ids = chosen.map(target => target.dataset.calendarOutput);
    if (!await ui.confirm(`Move ${label} to Trash?`, { title: 'Move to Trash', confirmLabel: 'Move to Trash' }) || busy) return;
    busy = true;
    startPreview();
    // Month and week include both a grid and an agenda copy of each output.
    const copies = outputs().filter(output => ids.includes(output.dataset.calendarOutput));
    for (const copy of copies) copy.hidden = true;
    try {
      const result = await send(root.dataset.calendarBulkUrl, ids, { action: 'trash' });
      selection.clear();
      ui.toast({
        title: chosen.length === 1 ? 'Output moved to Trash' : `${label} moved to Trash`,
        tone: 'success',
        actions: result.undo_ids?.length ? [{ label: 'Undo', run: () => undoCalendar(root.dataset.calendarBulkUrl,
          result.undo_ids, { action: 'restore' }, 'Restored from Trash') }] : [],
      });
    } catch (error) {
      for (const copy of copies) copy.hidden = false;
      ui.toast({ tone: 'error', title: 'Could not move to Trash', body: error.message });
    } finally {
      endPreview();
      refreshDeferred = false;
      busy = false;
    }
    await refresh();
  }

  async function changeStatus(action, allowed) {
    const chosen = selection.selected().filter(allowed);
    if (!chosen.length || busy) return;
    const label = chosen.length === 1 ? 'output' : `${chosen.length} outputs`;
    if (action === 'publish' &&
        !await ui.confirm(`Publish ${label} now?`, { title: 'Publish now', confirmLabel: 'Publish' })) return;
    if (busy) return;
    busy = true;
    try {
      const { count } = await send(root.dataset.calendarBulkUrl,
        chosen.map(output => output.dataset.calendarOutput), { action });
      selection.clear();
      await refresh();
      ui.toast({ tone: 'success', title: action === 'publish' ? `${count} queued for publication` : `${count} moved to Draft` });
    } catch (error) {
      ui.toast({ tone: 'error', title: 'Could not complete that action', body: error.message });
    } finally {
      busy = false;
    }
  }

  on(bar.querySelector('[data-calendar-clear]'), 'click', selection.clear);
  on(bar.querySelector('[data-calendar-bulk-draft]'), 'click', () => changeStatus('draft', canDraft));
  on(bar.querySelector('[data-calendar-bulk-publish]'), 'click', () => changeStatus('publish', canPublish));
  on(bar.querySelector('[data-calendar-bulk-date]'), 'click', event => showDate(selection.selected(), event.target));
  on(bar.querySelector('[data-calendar-bulk-trash]'), 'click', () => trash(selection.selected()));
  on(menu.querySelector('[data-calendar-menu-date]'), 'click', () => {
    const target = menuButton.closest(outputSelector);
    closeMenu(true);
    showDate([target], menuSource);
  });
  on(menu.querySelector('[data-calendar-menu-trash]'), 'click', () => {
    const target = menuButton.closest(outputSelector);
    closeMenu(true);
    trash([target]);
  });
  on(menu.querySelector('[data-calendar-copy]'), 'click', async () => {
    const output = menuButton.closest(outputSelector);
    const url = new URL(open.href);
    url.searchParams.set('tab', 'publish');
    url.searchParams.set('output', output.dataset.calendarOutput);
    url.hash = `publish-output-${output.dataset.calendarOutput}`;
    closeMenu(true);
    try {
      await navigator.clipboard.writeText(url.href);
      ui.toast({ title: 'Link copied', tone: 'success' });
    } catch {
      ui.alert(`Copy this output link: ${url.href}`);
    }
  });
  on(dialog.querySelector('[data-calendar-date-cancel]'), 'click', () => dialog.close());
  on(dialog, 'close', () => dateTrigger?.focus({ preventScroll: true }));
  on(dialog, 'submit', event => {
    event.preventDefault();
    dialog.close();
    changeDate(dateTargets, { new_datetime: dateInput.value });
  });

  const drag = window.jrcCalendarDrag(grid, {
    on, selection,
    canStart: () => !busy,
    onHold(output) {
      if (!selectable(output)) return false;
      touchSelecting = true;
      selection.add(output);
      return true;
    },
    onDrop: (targets, fields) => changeDate(targets, fields, true),
    onCancel() {
      if (refreshDeferred && !previewActive) {
        refreshDeferred = false;
        refresh();
      }
    },
  });
  function beforeSwap() {
    closeMenu();
    drag.cancel();
    selection.clear();
  }
  on(root, 'htmx:beforeRequest', event => {
    if (event.detail.target === grid) readVersions.set(event.detail.xhr, readVersion);
  });
  on(grid, 'htmx:beforeSwap', event => {
    const { target, shouldSwap, xhr } = event.detail;
    if (target !== grid || !shouldSwap) return;
    if (drag.active() || previewActive || (readVersions.has(xhr) && readVersions.get(xhr) !== readVersion)) {
      event.detail.shouldSwap = false;
      if (drag.active()) refreshDeferred = true;
      return;
    }
    beforeSwap();
  });
  on(document.body, 'calendarRefresh', () => refresh());
  on(window, 'resize', () => closeMenu());
  on(mobile, 'change', selection.clear);
  on(document, 'scroll', () => {
    if (menu.hidden) return;
    const { left, top } = menuSource.getBoundingClientRect();
    if (left !== menuAnchor.left || top !== menuAnchor.top) closeMenu();
  }, { capture: true });
  return () => {
    toolbarSize.disconnect();
    beforeSwap();
    listeners.abort();
  };
};
