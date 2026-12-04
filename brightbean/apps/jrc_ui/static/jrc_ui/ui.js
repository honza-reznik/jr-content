// JR Content P2-B22, AGPL-3.0. Shared progressive controls; no framework dependency.
(() => {
  'use strict';
  if (window.jrcUI) return;
  const create = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  };

  // A single surface and lifecycle for server-rendered and event-driven messages.
  const notices = new WeakMap();
  function dismiss(element) {
    clearTimeout(notices.get(element));
    notices.delete(element);
    element.hidden = true;
  }
  function notice(element, { tone = 'info' } = {}) {
    clearTimeout(notices.get(element));
    const error = tone === 'error';
    element.dataset.jrcNotice = tone;
    element.setAttribute('role', error ? 'alert' : 'status');
    element.hidden = false;
    let close = element.querySelector(':scope > .jrc-notice-close');
    if (!close) {
      close = create('button', 'jrc-notice-close', '×');
      close.type = 'button';
      close.setAttribute('aria-label', 'Dismiss message');
      close.addEventListener('click', () => dismiss(element));
      element.append(close);
    }
    const content = element.querySelector('.jrc-toast-content');
    const actions = element.querySelector('.jrc-toast-actions');
    const messageLength = content?.textContent.trim().length || element.textContent.trim().length;
    const hasLinks = !!content?.querySelector('a');
    const nonUndoAction = [...(actions?.children || [])].some(action => action.textContent.trim() !== 'Undo');
    const shortSuccess = tone === 'success' && messageLength <= 80 && !hasLinks && !nonUndoAction;
    notices.set(element, setTimeout(() => dismiss(element), shortSuccess ? 15000 : 60000));
  }
  const messages = new WeakMap();
  function message(element, text, tone = 'info') {
    if (!element) return;
    if (element.classList.contains('jrc-toast')) {
      if (!text) { dismiss(element); return; }
      element.textContent = text;
      notice(element, { tone });
      return;
    }
    element.hidden = true;
    const previous = messages.get(element);
    if (previous?.isConnected && !previous.hidden) {
      if (previous.dataset.jrcNotice === 'error') {
        if (!text || (tone === 'error' && previous.firstElementChild.textContent === text)) return;
      } else {
        dismiss(previous);
      }
    }
    if (text) messages.set(element, toast({ title: text, tone }));
  }

  function noticeHost() {
    let host = document.getElementById('jrc-notices');
    if (!host) {
      host = create('div', 'jrc-notices'); host.id = 'jrc-notices';
      (document.querySelector('main') || document.body).prepend(host);
    }
    return host;
  }

  // One layout for script and server notices: text on the left, actions after it, then the close button.
  function toastParts(box) {
    let content = box.querySelector(':scope > .jrc-toast-content');
    let actions = box.querySelector(':scope > .jrc-toast-actions');
    if (!content) {
      content = create('div', 'jrc-toast-content');
      actions = create('span', 'jrc-toast-actions');
      const controls = [...box.querySelectorAll(':scope > .jrc-toast-action')];
      content.append(...[...box.childNodes].filter(node => !controls.includes(node)));
      actions.append(...controls);
      box.append(content, actions);
    }
    return { content, actions };
  }

  function addAction(box, action, control = create('button', 'jrc-toast-action')) {
    control.type = 'button';
    const { actions } = toastParts(box);
    if (control.parentElement !== actions) actions.append(control);
    if (action.label === 'Undo') {
      // The icon comes from the shared partial (jrc_ui/partials/undo_icon.html) next to the notices.
      const icon = control.querySelector('.jrc-undo-icon')
        || document.getElementById('jrc-undo-icon')?.content.firstElementChild?.cloneNode(true);
      control.replaceChildren(...(icon ? [icon] : []), document.createTextNode('Undo'));
    } else control.textContent = action.label;
    control.addEventListener('click', async () => {
      control.disabled = true;
      try { if (await action.run() !== false) dismiss(box); }
      catch (error) { toast({ title: error.message || 'Could not complete the action.', tone: 'error' }); }
      finally { control.disabled = false; }
    });
  }

  async function restoreTrash(ticket) {
    const endpoint = new URL(ticket.url, location.href);
    if (endpoint.origin !== location.origin) throw new Error('Could not restore the item.');
    const csrf = document.querySelector('[name=csrfmiddlewaretoken]')?.value
      || document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/)?.[1] || '';
    const response = await fetch(endpoint, {
      method: 'POST', credentials: 'same-origin', signal: AbortSignal.timeout(15000),
      headers: { 'X-CSRFToken': csrf, 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ token: ticket.token }),
    });
    const result = await response.json().catch(() => null);
    if (!response.ok || !result?.message) throw new Error(result?.error || 'Could not restore the item. Check your access and try again.');
    return result.message;
  }

  const flashKey = 'jrc-flash-notices';
  function flash(detail) {
    try { sessionStorage.setItem(flashKey, JSON.stringify(detail)); } catch { /* Storage can be disabled. */ }
  }

  function trashUndo(ticket, onRestored = null) {
    return { label: 'Undo', async run() {
      const title = await restoreTrash(ticket);
      if (onRestored) await onRestored(title);
      else toast({ title, tone: 'success' });
    } };
  }

  function toast(detail) {
    if (typeof detail === 'string') detail = { title: detail };
    const host = noticeHost();
    const box = create('div', 'jrc-toast');
    const content = create('div', 'jrc-toast-content');
    if (detail.title) content.append(create('strong', '', detail.title));
    if (detail.body) content.append(create('p', '', detail.body));
    for (const item of detail.links || []) {
      try {
        const url = new URL(item.url, location.href);
        if (url.origin !== location.origin) continue;
        const link = create('a', '', item.label); link.href = url.href; content.append(link);
      } catch { /* Invalid links are omitted. */ }
    }
    const actions = create('span', 'jrc-toast-actions');
    box.append(content, actions);
    for (const action of detail.actions || []) addAction(box, action);
    if (detail.trashUndo) addAction(box, trashUndo(detail.trashUndo, title => {
      flash({ title, tone: 'success' });
      location.reload();
    }));
    host.prepend(box);
    notice(box, { tone: detail.tone || 'info' });
    // Toasts are disposable; inline surfaces stay in place for the next message.
    new MutationObserver((_, observer) => {
      if (box.hidden) { observer.disconnect(); box.remove(); }
    }).observe(box, { attributes: true, attributeFilter: ['hidden'] });
    return box;
  }

  // Native dialog gives us a focus trap, inert background and top-layer rendering.
  // Queue requests so two overlapping async operations never confirm one another.
  let dialogQueue = Promise.resolve();
  function ask(text, options = {}) {
    const task = dialogQueue.then(() => new Promise(resolve => {
      const previous = document.activeElement;
      const dialog = create('dialog', 'jrc-dialog');
      dialog.setAttribute('aria-labelledby', 'jrc-dialog-title');
      dialog.setAttribute('aria-describedby', 'jrc-dialog-text');
      const heading = create('h2', '', options.title || (options.alert ? 'Notice' : 'Confirm action'));
      heading.id = 'jrc-dialog-title';
      const body = create(options.content ? 'div' : 'p', '', text); body.id = 'jrc-dialog-text';
      let input = null;
      if (options.input !== undefined) {
        input = create('input', 'jrc-dialog-input'); input.type = 'text'; input.maxLength = 100;
        input.value = options.input; input.setAttribute('aria-label', options.inputLabel || 'Name');
        body.append(input);
      }
      if (options.content) body.append(options.content);
      const actions = create('div', 'jrc-dialog-actions');
      const cancel = create('button', 'jrc-dialog-cancel', options.cancelLabel || 'Cancel'); cancel.type = 'button';
      const accept = create('button', options.danger === false || options.alert ? 'jrc-primary' : 'jrc-danger', options.confirmLabel || (options.alert ? 'OK' : 'Confirm'));
      accept.type = 'button';
      cancel.addEventListener('click', () => dialog.close('cancel'));
      accept.addEventListener('click', () => dialog.close('confirm'));
      if (!options.alert) actions.append(cancel);
      actions.append(accept); dialog.append(heading, body, actions); document.body.append(dialog);
      dialog.addEventListener('keydown', event => {
        if (event.key === 'Escape') event.stopPropagation();
        if (event.key === 'Enter') {
          if (event.repeat) event.preventDefault();
          else if (!event.target.closest('button')) { event.preventDefault(); dialog.close('confirm'); }
        }
        if (event.key === 'Tab') {
          const first = input || (options.content?.querySelector('button, input:not([aria-hidden=true]), select:not([aria-hidden=true]), [tabindex="0"]')) || (options.alert ? accept : cancel);
          if (event.shiftKey && document.activeElement === first) { event.preventDefault(); accept.focus(); }
          else if (!event.shiftKey && document.activeElement === accept) { event.preventDefault(); first.focus(); }
        }
      });
      dialog.addEventListener('close', () => {
        const accepted = dialog.returnValue === 'confirm'; dialog.remove();
        if (previous?.isConnected) previous.focus({ preventScroll: true });
        resolve(input ? (accepted ? input.value : null) : accepted);
      }, { once: true });
      dialog.showModal();
      (input || (options.alert ? accept : cancel)).focus();
      input?.select();
    }));
    dialogQueue = task.catch(() => false);
    return task;
  }

  const selects = new WeakMap();
  let activeSelect = null, sequence = 0;
  function enhance(select) {
    if (selects.has(select)) return;
    const wrapper = create('span', `${select.className} jrc-select`);
    const trigger = create('button', 'jrc-select-trigger'); trigger.type = 'button';
    const label = create('span', 'jrc-select-value');
    const arrow = create('span', 'jrc-select-arrow'); arrow.setAttribute('aria-hidden', 'true');
    const chevron = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    chevron.setAttribute('viewBox', '0 0 20 20');
    chevron.setAttribute('fill', 'none');
    chevron.setAttribute('stroke', 'currentColor');
    chevron.setAttribute('stroke-width', '1.6');
    chevron.setAttribute('stroke-linecap', 'round');
    chevron.setAttribute('stroke-linejoin', 'round');
    const chevronPath = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    chevronPath.setAttribute('d', 'm5 7.5 5 5 5-5');
    chevron.append(chevronPath);
    arrow.append(chevron);
    const leading = select.parentElement.querySelector('[data-jrc-select-leading]');
    if (leading) trigger.append(...[...leading.childNodes].map(node => node.cloneNode(true)));
    trigger.append(label, arrow);
    const list = create('div', 'jrc-select-list');
    list.id = `jrc-select-${++sequence}`; label.id = `${list.id}-value`;
    // Clear is a sibling action, not an interactive child of the ARIA listbox.
    const optionsList = create('div'); optionsList.id = `${list.id}-options`;
    optionsList.setAttribute('role', 'listbox'); optionsList.tabIndex = -1;
    list.hidden = true; list.setAttribute('popover', 'manual');
    trigger.setAttribute('aria-haspopup', 'listbox');
    trigger.setAttribute('aria-controls', optionsList.id); trigger.setAttribute('aria-expanded', 'false');
    select.before(wrapper); wrapper.append(select, trigger);
    select.classList.add('jrc-native-select'); select.tabIndex = -1; select.setAttribute('aria-hidden', 'true');
    let current = -1, query = '', typedAt = 0, validationNotice = null;
    const options = () => [...select.options];
    const disabled = option => option.disabled || option.parentElement.disabled || option.hidden;
    function sync() {
      const selected = options().filter(option => option.selected);
      label.textContent = selected.map(option => option.label).join(', ') || select.getAttribute('aria-label') || 'Choose…';
      trigger.title = label.textContent;
      trigger.disabled = select.matches(':disabled');
      trigger.setAttribute('aria-required', String(select.required));
      trigger.setAttribute('aria-invalid', String(!select.validity.valid));
      const labels = [...select.labels || []].map(node => { node.id ||= `jrc-label-${++sequence}`; return node.id; });
      const labelledby = select.getAttribute('aria-labelledby') || labels.join(' ');
      if (labelledby) {
        trigger.setAttribute('aria-labelledby', `${labelledby} ${label.id}`); optionsList.setAttribute('aria-labelledby', labelledby);
      } else {
        const name = select.getAttribute('aria-label') || select.title || select.name || 'Choose an option';
        trigger.setAttribute('aria-label', `${name}: ${label.textContent}`); optionsList.setAttribute('aria-label', name);
      }
      if (select.hasAttribute('aria-describedby')) trigger.setAttribute('aria-describedby', select.getAttribute('aria-describedby'));
      wrapper.hidden = select.hidden || select.classList.contains('hidden') || select.style.display === 'none';
      wrapper.classList.toggle('hidden', select.classList.contains('hidden'));
      wrapper.classList.toggle('is-selected', select.classList.contains('cal-filter-select') && selected.some(option => option.value !== ''));
      if (select.validity.valid && validationNotice) validationNotice = null;
      if (!list.hidden) render();
    }
    function render() {
      list.querySelector('.jrc-select-clear')?.remove();
      optionsList.replaceChildren();
      optionsList.setAttribute('aria-multiselectable', String(select.multiple));
      if (select.multiple) {
        const clear = create('button', 'jrc-select-clear', 'Clear — all'); clear.type = 'button';
        clear.disabled = !select.selectedOptions.length;
        clear.addEventListener('click', () => {
          options().forEach(option => { option.selected = false; });
          select.dispatchEvent(new Event('input', { bubbles: true }));
          select.dispatchEvent(new Event('change', { bubbles: true })); sync(); close();
        });
        list.prepend(clear);
      }
      if (!optionsList.parentNode) list.append(optionsList);
      let group = null;
      options().forEach((option, index) => {
        if (option.hidden) return;
        const parent = option.parentElement;
        if (parent.tagName === 'OPTGROUP' && parent !== group) { optionsList.append(create('div', 'jrc-select-group', parent.label)); group = parent; }
        const row = create('div', 'jrc-select-option'); row.id = `${list.id}-${index}`;
        row.setAttribute('role', 'option'); row.dataset.index = index;
        row.setAttribute('aria-selected', String(option.selected)); row.setAttribute('aria-disabled', String(disabled(option)));
        row.classList.toggle('is-active', index === current);
        const check = create('span', 'jrc-select-check', option.selected ? '✓' : ''); check.setAttribute('aria-hidden', 'true');
        const text = create('span', '', option.label || '\u00a0');
        if (option.dataset.icon) {
          const icon = [...wrapper.parentElement.querySelectorAll('template[data-jrc-select-icon]')].find(node => node.dataset.jrcSelectIcon === option.dataset.icon);
          if (icon) text.prepend(icon.content.cloneNode(true));
        }
        row.append(text, check); optionsList.append(row);
      });
      const focused = list.querySelector('.is-active');
      if (focused) { optionsList.setAttribute('aria-activedescendant', focused.id); focused.scrollIntoView({ block: 'nearest' }); }
      else optionsList.removeAttribute('aria-activedescendant');
    }
    function position() {
      if (list.hidden) return;
      if (!select.isConnected || !trigger.getClientRects().length) { close(false); return; }
      const rect = trigger.getBoundingClientRect();
      const edge = innerWidth < 1024 ? 16 : 8, gap = 4;
      const preferredWidth = select.hasAttribute('data-jrc-select-fit') ? rect.width : Math.max(rect.width, 220);
      const width = Math.min(preferredWidth, innerWidth - edge * 2);
      const below = innerHeight - rect.bottom - edge - gap, above = rect.top - edge - gap;
      const up = below < 180 && above > below;
      list.style.width = `${width}px`;
      list.style.left = `${Math.max(edge, Math.min(rect.left, innerWidth - width - edge))}px`;
      // Leave room for one option and the list padding, even if this overlaps the trigger.
      const maxHeight = Math.min(innerHeight - edge * 2, Math.max(56, Math.min(320, up ? above : below)));
      list.style.maxHeight = `${maxHeight}px`;
      const top = up ? rect.top - gap - list.offsetHeight : rect.bottom + gap;
      list.style.top = `${Math.max(edge, Math.min(top, innerHeight - edge - list.offsetHeight))}px`;
    }
    function open() {
      sync(); if (trigger.disabled) return;
      activeSelect?.close(false); activeSelect = api;
      current = select.selectedIndex;
      if (current < 0 || disabled(select.options[current])) current = options().findIndex(option => !disabled(option));
      (select.closest('dialog') || document.body).append(list);
      list.hidden = false; list.showPopover();
      trigger.setAttribute('aria-expanded', 'true'); render(); position(); optionsList.focus({ preventScroll: true });
    }
    function close(focus = true) {
      if (list.hidden) return;
      list.hidePopover(); list.hidden = true; trigger.setAttribute('aria-expanded', 'false');
      list.remove(); if (activeSelect === api) activeSelect = null;
      if (focus && trigger.isConnected) trigger.focus({ preventScroll: true });
    }
    function choose(index) {
      const option = select.options[index]; if (!option || disabled(option)) return;
      if (!select.multiple && select.selectedIndex === index) { close(); return; }
      if (select.multiple) option.selected = !option.selected; else select.selectedIndex = index;
      select.dispatchEvent(new Event('input', { bubbles: true }));
      select.dispatchEvent(new Event('change', { bubbles: true }));
      sync(); if (!select.multiple) close();
    }
    function keydown(event) {
      if (event.key === 'Escape' && !list.hidden) { event.preventDefault(); event.stopPropagation(); close(); return; }
      if (event.key === 'Tab') {
        const clear = list.querySelector('.jrc-select-clear:not(:disabled)');
        if (!event.shiftKey && event.target === optionsList && clear) { event.preventDefault(); clear.focus(); return; }
        close(false); trigger.focus(); return;
      }
      if (event.target.closest('.jrc-select-clear') && ['Enter', ' '].includes(event.key)) return;
      if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
        event.preventDefault(); if (list.hidden) { open(); return; }
        optionsList.focus({ preventScroll: true });
        const enabled = options().map((option, index) => disabled(option) ? -1 : index).filter(index => index >= 0);
        const step = event.key === 'ArrowUp' ? -1 : 1;
        const position = enabled.indexOf(current);
        current = event.key === 'Home' ? enabled[0] : event.key === 'End' ? enabled.at(-1) : enabled[(position + step + enabled.length) % enabled.length];
        render(); return;
      }
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault(); if (list.hidden) open(); else choose(current); return;
      }
      if (event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
        event.preventDefault(); if (list.hidden) open();
        const now = Date.now(); query = now - typedAt > 700 ? event.key : query + event.key; typedAt = now;
        // Repeating one letter cycles through the matching entries.
        const prefix = [...query].every(letter => letter === query[0]) ? query[0] : query;
        const all = options();
        for (let step = 1; step <= all.length; step++) {
          const index = (current + step) % all.length;
          if (!disabled(all[index]) && all[index].label.toLocaleLowerCase().startsWith(prefix.toLocaleLowerCase())) { current = index; render(); break; }
        }
      }
    }
    const api = { sync, close, position, trigger };
    selects.set(select, api);
    trigger.addEventListener('click', () => list.hidden ? open() : close());
    trigger.addEventListener('keydown', keydown); trigger.addEventListener('focus', sync);
    select.addEventListener('focus', () => trigger.focus());
    list.addEventListener('keydown', keydown);
    list.addEventListener('click', event => { const row = event.target.closest('[data-index]'); if (row) choose(Number(row.dataset.index)); });
    select.addEventListener('change', sync);
    select.addEventListener('invalid', event => {
      event.preventDefault(); trigger.focus();
      if (!validationNotice?.isConnected) validationNotice = toast({ title: select.validationMessage, tone: 'error' });
      else message(validationNotice, select.validationMessage, 'error');
    });
    new MutationObserver(sync).observe(select, { subtree: true, childList: true, characterData: true, attributes: true });
    sync();
  }
  function scan(root) {
    if (root.nodeType !== 1 && root.nodeType !== 9) return;
    if (root.matches?.('select')) enhance(root);
    root.querySelectorAll('select').forEach(enhance);
    const pending = root.matches?.('[data-jrc-notice]') ? [root] : [];
    pending.push(...root.querySelectorAll('[data-jrc-notice]'));
    for (const element of pending) {
      if (element.querySelector('.jrc-notice-close')) continue;
      const undo = element.querySelector('[data-jrc-trash-undo]');
      if (undo) addAction(element, trashUndo(undo.dataset, title => {
        flash({ title, tone: 'success' });
        location.reload();
      }), undo);
      notice(element, { tone: element.dataset.jrcNotice });
    }
  }
  document.addEventListener('pointerdown', event => {
    if (activeSelect && !event.target.closest('.jrc-select-list, .jrc-select')) activeSelect.close(false);
  });
  document.addEventListener('click', event => {
    if (event.target.closest('.jrc-select-trigger, .jrc-select-list')) return;
    const label = event.target.closest('label');
    const select = label?.control;
    if (selects.has(select)) { event.preventDefault(); selects.get(select).trigger.focus(); }
  });
  document.addEventListener('reset', event => setTimeout(() => event.target.querySelectorAll('select').forEach(select => selects.get(select)?.sync()), 0));
  document.addEventListener('scroll', () => activeSelect?.position(), true);
  window.addEventListener('resize', () => activeSelect?.position());
  document.addEventListener('htmx:confirm', async event => {
    if (!event.detail.question) return;
    event.preventDefault();
    if (await ask(event.detail.question)) event.detail.issueRequest(true);
  });
  const approvedForms = new WeakSet(), pendingForms = new WeakSet();
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (!form.matches('form[data-jrc-confirm], form[data-confirm-publication]')) return;
    if (approvedForms.has(form)) { approvedForms.delete(form); return; }
    event.preventDefault(); event.stopImmediatePropagation();
    if (pendingForms.has(form)) return;
    pendingForms.add(form);
    const submitter = event.submitter;
    const text = form.dataset.jrcConfirm || `Mark ${form.dataset.confirmPublication} as published? Confirm that you have published it on the channel.`;
    try {
      if (await ask(text, { danger: !form.hasAttribute('data-confirm-publication') })) {
        approvedForms.add(form);
        try { form.requestSubmit(submitter?.isConnected ? submitter : undefined); } finally { approvedForms.delete(form); }
      }
    } finally { pendingForms.delete(form); }
  }, true);
  window.addEventListener('htmx-error', event => toast({ title: event.detail.message, tone: 'error' }));
  document.addEventListener('showToast', event => toast(event.detail), true);
  window.jrcUI = { confirm: ask, prompt: (text, value = "") => ask(text, { title: "Rename version", input: value, inputLabel: "Version name", confirmLabel: "Save", danger: false }), dialog: (title, content) => ask("", { title, content, alert: true, confirmLabel: "Close" }), alert: text => ask(text, { alert: true }), message, notice, toast, flash, trashUndo,
    refresh: root => { scan(root || document); (root || document).querySelectorAll('select').forEach(select => selects.get(select)?.sync()); } };
  const start = () => {
    const host = noticeHost();
    const scrollArea = host.closest('main[data-jrc-app-main]');
    if (scrollArea) {
      const desktop = matchMedia('(min-width: 1024px)');
      const offset = () => {
        // Sticky offsets count from the scrolling area's padding edge. The stack sticks at its outer
        // edge, and a sticky header below it starts where the stack ends, so the header moves by
        // the same height the stack adds to the page flow.
        const edge = desktop.matches ? parseFloat(getComputedStyle(scrollArea).paddingTop) || 0 : 0;
        host.style.top = desktop.matches ? `${-edge}px` : '';
        if (desktop.matches && host.offsetHeight) {
          scrollArea.style.setProperty('--jrc-notices-offset', `${host.offsetHeight - edge}px`);
        } else scrollArea.style.removeProperty('--jrc-notices-offset');
      };
      const place = () => {
        // On phones notices reserve space between the navigation and the scrolling content.
        if (desktop.matches) scrollArea.prepend(host);
        else scrollArea.before(host);
        offset();
      };
      desktop.addEventListener('change', place);
      new ResizeObserver(offset).observe(host);
      place();
    }
    scan(document);
    try {
      const stored = sessionStorage.getItem(flashKey);
      sessionStorage.removeItem(flashKey);
      if (stored) toast(JSON.parse(stored));
    } catch { /* Storage can be disabled. */ }
    new MutationObserver(records => {
      for (const record of records) {
        for (const node of record.addedNodes) scan(node);
        if (record.type === 'attributes' && record.target.matches('fieldset')) record.target.querySelectorAll('select').forEach(select => selects.get(select)?.sync());
      }
      activeSelect?.position();
    }).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled'] });
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
