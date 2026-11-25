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

  // A single lifecycle for server-rendered, inline and event-driven messages.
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
    if (!error) notices.set(element, setTimeout(() => dismiss(element), 60000));
  }
  function message(element, text, tone = 'info') {
    if (!element) return;
    element.textContent = text || '';
    if (text) notice(element, { tone }); else dismiss(element);
  }
  function toast(detail) {
    if (typeof detail === 'string') detail = { title: detail };
    let host = document.getElementById('jrc-notices');
    if (!host) {
      host = create('div', 'jrc-notices'); host.id = 'jrc-notices';
      document.body.append(host);
    }
    const box = create('div', 'jrc-toast');
    box.append(create('strong', '', detail.title || ''), create('p', '', detail.body || ''));
    for (const item of detail.links || []) {
      try {
        const url = new URL(item.url, location.href);
        if (url.origin !== location.origin) continue;
        const link = create('a', '', item.label); link.href = url.href; box.append(link);
      } catch { /* Invalid links are omitted. */ }
    }
    host.append(box);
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
      const body = create('p', '', text); body.id = 'jrc-dialog-text';
      const actions = create('div', 'jrc-dialog-actions');
      const cancel = create('button', 'jrc-dialog-cancel', 'Cancel'); cancel.type = 'button';
      const accept = create('button', options.danger === false || options.alert ? 'jrc-primary' : 'jrc-danger', options.confirmLabel || (options.alert ? 'OK' : 'Confirm'));
      accept.type = 'button';
      cancel.addEventListener('click', () => dialog.close('cancel'));
      accept.addEventListener('click', () => dialog.close('confirm'));
      if (!options.alert) actions.append(cancel);
      actions.append(accept); dialog.append(heading, body, actions); document.body.append(dialog);
      dialog.addEventListener('keydown', event => {
        if (event.key === 'Escape') event.stopPropagation();
        if (event.key === 'Enter') { event.preventDefault(); dialog.close('confirm'); }
        if (event.key === 'Tab') {
          const first = options.alert ? accept : cancel;
          if (event.shiftKey && document.activeElement === first) { event.preventDefault(); accept.focus(); }
          else if (!event.shiftKey && document.activeElement === accept) { event.preventDefault(); first.focus(); }
        }
      });
      dialog.addEventListener('close', () => {
        const accepted = dialog.returnValue === 'confirm'; dialog.remove();
        if (previous?.isConnected) previous.focus({ preventScroll: true });
        resolve(accepted);
      }, { once: true });
      dialog.showModal();
      (options.alert ? accept : cancel).focus();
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
    const arrow = create('span', 'jrc-select-arrow', '⌄'); arrow.setAttribute('aria-hidden', 'true');
    trigger.append(label, arrow);
    const list = create('div', 'jrc-select-list');
    list.id = `jrc-select-${++sequence}`; list.setAttribute('role', 'listbox');
    list.tabIndex = -1; list.hidden = true; list.setAttribute('popover', 'manual');
    trigger.setAttribute('aria-haspopup', 'listbox');
    trigger.setAttribute('aria-controls', list.id); trigger.setAttribute('aria-expanded', 'false');
    select.before(wrapper); wrapper.append(select, trigger);
    select.classList.add('jrc-native-select'); select.tabIndex = -1; select.setAttribute('aria-hidden', 'true');
    let current = -1, query = '', typedAt = 0;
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
        trigger.setAttribute('aria-labelledby', labelledby); list.setAttribute('aria-labelledby', labelledby);
      } else {
        const name = select.getAttribute('aria-label') || select.title || select.name || 'Choose an option';
        trigger.setAttribute('aria-label', `${name}: ${label.textContent}`); list.setAttribute('aria-label', name);
      }
      if (select.hasAttribute('aria-describedby')) trigger.setAttribute('aria-describedby', select.getAttribute('aria-describedby'));
      wrapper.hidden = select.hidden || select.style.display === 'none';
      if (!list.hidden) render();
    }
    function render() {
      list.replaceChildren();
      list.setAttribute('aria-multiselectable', String(select.multiple));
      let group = null;
      options().forEach((option, index) => {
        if (option.hidden) return;
        const parent = option.parentElement;
        if (parent.tagName === 'OPTGROUP' && parent !== group) { list.append(create('div', 'jrc-select-group', parent.label)); group = parent; }
        const row = create('div', 'jrc-select-option'); row.id = `${list.id}-${index}`;
        row.setAttribute('role', 'option'); row.dataset.index = index;
        row.setAttribute('aria-selected', String(option.selected)); row.setAttribute('aria-disabled', String(disabled(option)));
        row.classList.toggle('is-active', index === current);
        const check = create('span', 'jrc-select-check', option.selected ? '✓' : ''); check.setAttribute('aria-hidden', 'true');
        row.append(create('span', '', option.label || '\u00a0'), check); list.append(row);
      });
      const focused = list.querySelector('.is-active');
      if (focused) { list.setAttribute('aria-activedescendant', focused.id); focused.scrollIntoView({ block: 'nearest' }); }
      else list.removeAttribute('aria-activedescendant');
    }
    function position() {
      if (list.hidden) return;
      if (!select.isConnected || !trigger.getClientRects().length) { close(false); return; }
      const rect = trigger.getBoundingClientRect(), edge = 8;
      const width = Math.min(Math.max(rect.width, 220), innerWidth - edge * 2);
      const below = innerHeight - rect.bottom - edge, above = rect.top - edge;
      const up = below < 180 && above > below;
      list.style.width = `${width}px`;
      list.style.left = `${Math.max(edge, Math.min(rect.left, innerWidth - width - edge))}px`;
      list.style.maxHeight = `${Math.max(40, Math.min(320, up ? above : below))}px`;
      list.style.top = up ? 'auto' : `${rect.bottom + 4}px`;
      list.style.bottom = up ? `${innerHeight - rect.top + 4}px` : 'auto';
    }
    function open() {
      sync(); if (trigger.disabled) return;
      activeSelect?.close(false); activeSelect = api;
      current = select.selectedIndex;
      if (current < 0 || disabled(select.options[current])) current = options().findIndex(option => !disabled(option));
      (select.closest('dialog') || document.body).append(list);
      list.hidden = false; list.showPopover();
      trigger.setAttribute('aria-expanded', 'true'); render(); position(); list.focus({ preventScroll: true });
    }
    function close(focus = true) {
      if (list.hidden) return;
      list.hidePopover(); list.hidden = true; trigger.setAttribute('aria-expanded', 'false');
      list.remove(); if (activeSelect === api) activeSelect = null;
      if (focus && trigger.isConnected) trigger.focus({ preventScroll: true });
    }
    function choose(index) {
      const option = select.options[index]; if (!option || disabled(option)) return;
      if (select.multiple) option.selected = !option.selected; else select.selectedIndex = index;
      select.dispatchEvent(new Event('input', { bubbles: true }));
      select.dispatchEvent(new Event('change', { bubbles: true }));
      sync(); if (!select.multiple) close();
    }
    function keydown(event) {
      if (event.key === 'Escape' && !list.hidden) { event.preventDefault(); event.stopPropagation(); close(); return; }
      if (event.key === 'Tab') { close(false); trigger.focus(); return; }
      if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
        event.preventDefault(); if (list.hidden) { open(); return; }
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
    select.addEventListener('invalid', event => { event.preventDefault(); trigger.focus(); toast({ title: select.validationMessage, tone: 'error' }); });
    new MutationObserver(sync).observe(select, { subtree: true, childList: true, characterData: true, attributes: true });
    sync();
  }
  function inlineNotice(element) {
    if (!element || element.closest('.sr-only, [role=progressbar], .jrc-select-list')) return;
    const text = [...element.childNodes].filter(node => !node.classList?.contains('jrc-notice-close')).map(node => node.textContent).join('').trim();
    if (!text || /^(Loading|Saving|Uploading|Processing)[.…]*$/i.test(text)) return;
    const tone = element.dataset.state === 'error' || element.getAttribute('role') === 'alert' || element.matches('.script-error, .script-compare-error, .text-red-700, .text-red-800, [data-comment-error], [data-delete-error], [data-video-error], [data-video-final-error], [data-transcript-error]') ? 'error' : 'info';
    notice(element, { tone });
  }
  function scan(root) {
    if (root.nodeType !== 1 && root.nodeType !== 9) return;
    if (root.matches?.('select')) enhance(root);
    root.querySelectorAll('select').forEach(enhance);
    const surfaces = root.matches?.('[role=status], [role=alert]') ? [root] : [];
    surfaces.push(...root.querySelectorAll('[role=status], [role=alert]'));
    for (const element of surfaces) if (!element.hasAttribute('data-jrc-notice') && !element.hidden && !element.classList.contains('hidden')) inlineNotice(element);
    const pending = root.matches?.('[data-jrc-notice]') ? [root] : [];
    pending.push(...root.querySelectorAll('[data-jrc-notice]'));
    for (const element of pending) if (!notices.has(element) && !element.querySelector('.jrc-notice-close')) notice(element, { tone: element.dataset.jrcNotice });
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
  document.addEventListener('showToast', event => toast(event.detail));
  window.jrcUI = { confirm: ask, alert: text => ask(text, { alert: true }), message, notice, toast,
    refresh: root => { scan(root || document); (root || document).querySelectorAll('select').forEach(select => selects.get(select)?.sync()); } };
  const start = () => {
    scan(document);
    new MutationObserver(records => {
      for (const record of records) {
        for (const node of record.addedNodes) scan(node);
        if (record.type === 'childList' && [...record.addedNodes].some(node => !node.classList?.contains('jrc-notice-close'))) {
          const surface = record.target.closest?.('[role=status], [role=alert]');
          if (surface && (!surface.hidden || surface.hasAttribute('data-jrc-notice')) && !surface.classList.contains('hidden')) inlineNotice(surface);
        }
        if (record.type === 'attributes' && record.target.matches('fieldset')) record.target.querySelectorAll('select').forEach(select => selects.get(select)?.sync());
      }
      activeSelect?.position();
    }).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['disabled'] });
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
