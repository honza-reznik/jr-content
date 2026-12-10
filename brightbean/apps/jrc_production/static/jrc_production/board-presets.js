// Content board views and filters (P2-B40).
(() => {
  const views = document.querySelector('.board-views');
  if (!views) return;

  const root = views.closest('.content-board-page');
  const controls = root.querySelector('[data-board-controls]');
  const quick = controls.querySelector('#quick-search');
  const channel = controls.querySelector('[data-board-channel-filter]');
  const advanced = root.querySelector('[data-board-filter-form]');
  const appliedFilters = new FormData(advanced);
  const dateFrom = advanced.elements.date_from;
  const dateTo = advanced.elements.date_to;
  const { client, view, saveUrl } = views.dataset;
  const csrfToken = root.querySelector('[name="csrfmiddlewaretoken"]').value;

  const activeLink = views.querySelector('[aria-current="page"]');
  const list = activeLink.closest('.board-view-list');
  if (activeLink.offsetLeft + activeLink.offsetWidth > list.clientWidth + list.offsetLeft) {
    const firstLink = list.querySelector('a');
    list.scrollLeft = activeLink.offsetLeft - firstLink.offsetLeft;
  }

  for (const button of root.querySelectorAll('[data-open-board-panel]')) {
    button.addEventListener('click', () => {
      const panel = document.getElementById(button.dataset.openBoardPanel);
      if (panel.id === 'board-filters') {
        advanced.reset();
        dateTo.setCustomValidity('');
      }
      if (panel.id === 'board-properties') propertyError.hidden = true;
      panel.showModal();
    });
  }
  root.querySelectorAll('[data-close-board-panel]').forEach(button => {
    button.addEventListener('click', () => button.closest('dialog').close());
  });

  const properties = root.querySelector('#board-properties');
  const propertyError = properties.querySelector('[data-property-error]');
  const propertyInputs = properties.querySelectorAll('input, [data-property-save]');
  const enabledProperties = () => root.dataset.boardProperties.split(' ').filter(Boolean).join(',');
  const propertySource = new URLSearchParams(views.dataset.sessionQuery);
  propertySource.delete('properties');
  let propertyWrite = Promise.resolve();
  properties.addEventListener('change', () => {
    root.dataset.boardProperties = [...properties.querySelectorAll('input:checked')].map(input => input.value).join(' ');
    const url = new URL(location.href);
    url.searchParams.set('properties', enabledProperties());
    history.replaceState(history.state, '', url);
    const clearSearch = root.querySelector('[data-clear-board-search]');
    if (clearSearch) {
      const href = new URL(clearSearch.href);
      href.searchParams.set('properties', enabledProperties());
      clearSearch.href = href;
    }
    const body = new URLSearchParams({
      action: 'remember_properties',
      workspace: client,
      properties: enabledProperties(),
      source: propertySource.toString(),
    });
    propertyWrite = propertyWrite.then(() => fetch(saveUrl, {
      method: 'POST',
      body,
      headers: { 'X-CSRFToken': csrfToken },
      keepalive: true,
    })).catch(() => {});
  });

  let propertyTarget = view;
  let propertyScope = activeLink.dataset.presetScope || 'personal';
  function setPropertySelection(raw) {
    const selected = new Set((raw || '').split(/\s+/).filter(Boolean));
    for (const input of properties.querySelectorAll('input[type="checkbox"]')) input.checked = selected.has(input.value);
    root.dataset.boardProperties = [...selected].join(' ');
  }
  function openViewEditor(action, scope = 'personal', targetView = view) {
    form.reset();
    form.dataset.action = action;
    form.dataset.targetView = targetView;
    if (action === 'create') form.elements.name.value = '';
    const scopeField = form.querySelector('[data-view-scope]');
    scopeField.hidden = action === 'rename' || !form.querySelector('[value="shared"]');
    const selectedScope = form.querySelector(`[name="scope"][value="${scope}"]`);
    if (selectedScope) selectedScope.checked = true;
    const label = action === 'create' ? 'Save view' : 'Rename view';
    form.querySelector('h2').textContent = label;
    submit.textContent = label;
    errorMessage.hidden = true;
    editor.showModal();
  }

  properties.querySelector('[data-property-save="me"]')?.addEventListener('click', event => {
    save('save_personal_properties', new FormData(), event.currentTarget, propertyTarget);
  });
  properties.querySelector('[data-property-save="all"]')?.addEventListener('click', event => {
    if (propertyScope === 'shared') {
      save('update', new FormData(), event.currentTarget, propertyTarget);
    } else {
      properties.close();
      openViewEditor('create', 'shared', propertyTarget);
    }
  });
  properties.querySelector('[data-property-save="new"]')?.addEventListener('click', () => {
    properties.close();
    openViewEditor('create', 'personal', propertyTarget);
  });

  function filterParams(advancedValues, fullSearch = false) {
    const params = new URLSearchParams(advancedValues);
    const query = root.dataset.boardQuery;
    const text = quick.value.trim();
    params.set('channel', channel.value);
    params.set('q', fullSearch ? text : query);
    if (!fullSearch && text !== query) params.set('title', text);
    for (const [key, value] of [...params]) {
      if (!value) params.delete(key);
    }
    return params;
  }

  function openFiltered(params) {
    params.set('client', client);
    params.set('view', view);
    params.set('filters', '1');
    params.set('properties', enabledProperties());
    location.search = params.toString();
  }

  controls.addEventListener('submit', event => {
    event.preventDefault();
    openFiltered(filterParams(appliedFilters, true));
  });
  channel.addEventListener('change', () => openFiltered(filterParams(appliedFilters)));
  root.querySelector('#mobile-stage').addEventListener('change', event => {
    const params = filterParams(appliedFilters);
    if (event.target.value) params.set('stage', event.target.value); else params.delete('stage');
    openFiltered(params);
  });
  advanced.addEventListener('submit', event => {
    event.preventDefault();
    if (dateFrom.value && dateTo.value && dateTo.value < dateFrom.value) {
      dateTo.setCustomValidity('The end date must be on or after the start date.');
      dateTo.reportValidity();
      return;
    }
    openFiltered(filterParams(new FormData(advanced)));
  });
  advanced.addEventListener('input', () => dateTo.setCustomValidity(''));
  advanced.querySelector('[data-clear-board-filters]').addEventListener('click', () => {
    openFiltered(filterParams(new FormData()));
  });

  const editor = root.querySelector('#board-save-view');
  if (!editor) return;
  const form = editor.querySelector('form');
  const menus = [...views.querySelectorAll('.board-view-menu')];
  const errorMessage = form.querySelector('[role="alert"]');
  const submit = form.querySelector('[type="submit"]');
  const ui = window.jrcUI;
  const actions = [...views.querySelectorAll('[data-view-action]')];
  let pending = false;

  async function save(action, fields = new FormData(), propertyButton = null, targetView = view) {
    if (pending) return;
    pending = true;
    submit.disabled = true;
    if (propertyButton) {
      propertyError.hidden = true;
      for (const input of propertyInputs) input.disabled = true;
    }
    fields.set('action', action);
    fields.set('workspace', client);
    fields.set('id', targetView);
    if (action === 'create' || action === 'update') {
      for (const [key, value] of filterParams(appliedFilters)) fields.set(key, value);
    }
    if (action === 'save_personal_properties' || action === 'create' || action === 'update') {
      fields.set('properties', enabledProperties());
    }

    try {
      const response = await fetch(saveUrl, {
        method: 'POST',
        body: fields,
        headers: { 'X-CSRFToken': csrfToken },
      }).catch(() => {
        // The browser's own text ("Failed to fetch") does not say what was not saved.
        throw new Error('The view could not be saved. Check your connection and try again.');
      });
      const data = await response.json().catch(() => ({}));
      const saved = action === 'save_personal_properties' ? data.saved === true : Boolean(data.url);
      if (!response.ok || !saved) throw new Error(data.error || 'The view could not be saved. Reload the board and try again.');
      if (action === 'save_personal_properties') {
        properties.close();
        return;
      }

      const url = new URL(data.url, location.href);
      if (action === 'rename' || action === 'default') {
        // Neither action saves the edits currently on the board. Keep working with them.
        const params = filterParams(appliedFilters);
        for (const [key, value] of params) url.searchParams.set(key, value);
        url.searchParams.set('filters', '1');
        url.searchParams.set('properties', enabledProperties());
      }
      location.assign(url);
    } catch (error) {
      if (propertyButton && properties.open) {
        propertyError.textContent = error.message;
        propertyError.hidden = false;
      } else if (editor.open) {
        errorMessage.textContent = error.message;
        errorMessage.hidden = false;
      } else {
        ui.toast({ title: 'Could not change the view', body: error.message, tone: 'error' });
      }
    } finally {
      if (propertyButton) {
        for (const input of propertyInputs) input.disabled = false;
        if (properties.open && !propertyError.hidden) propertyButton.focus();
      }
      pending = false;
      submit.disabled = false;
    }
  }

  function placeMenu(details) {
    const options = details.querySelector('.board-view-options');
    const rect = details.querySelector('summary').getBoundingClientRect();
    options.style.left = `${Math.max(8, Math.min(rect.left, innerWidth - options.offsetWidth - 8))}px`;
    options.style.top = `${Math.max(8, Math.min(rect.bottom + 6, innerHeight - options.offsetHeight - 8))}px`;
  }
  menus.forEach(details => details.addEventListener('toggle', () => {
    if (details.open) placeMenu(details);
  }));
  document.addEventListener('click', event => {
    for (const details of menus) if (details.open && !details.contains(event.target)) details.open = false;
  });
  views.querySelectorAll('.board-view-item > .board-link').forEach(link => link.addEventListener('contextmenu', event => {
    event.preventDefault();
    const details = link.parentElement.querySelector('.board-view-menu');
    details.open = true;
    placeMenu(details);
    details.querySelector('summary').focus();
  }));
  menus.forEach(details => details.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || !details.open) return;
    details.open = false;
    details.querySelector('summary').focus();
  }));

  views.querySelectorAll('[data-preset-properties]').forEach(button => button.addEventListener('click', () => {
    const data = button.closest('[data-preset-menu]') || button;
    propertyTarget = button.dataset.viewId;
    propertyScope = data.dataset.presetScope || 'personal';
    setPropertySelection(button.dataset.properties ?? data.dataset.properties ?? root.dataset.boardProperties);
    propertyError.hidden = true;
    properties.showModal();
    button.closest('details').open = false;
  }));

  views.querySelectorAll('[data-property-save]').forEach(button => {
    if (properties.contains(button)) return;
    button.addEventListener('click', () => {
      const target = button.dataset.viewId;
      const scope = button.dataset.presetScope || 'personal';
      setPropertySelection(button.dataset.properties || root.dataset.boardProperties);
      const fields = new FormData();
      fields.set('properties', enabledProperties());
      button.closest('details').open = false;
      if (button.dataset.propertySave === 'me') {
        save('save_personal_properties', fields, null, target);
      } else if (button.dataset.propertySave === 'all' && scope === 'shared') {
        save('update', fields, null, target);
      } else if (button.dataset.propertySave === 'all') {
        setPropertySelection(button.dataset.properties || root.dataset.boardProperties);
        openViewEditor('create', 'shared', target);
      } else {
        setPropertySelection(button.dataset.properties || root.dataset.boardProperties);
        openViewEditor('create', 'personal', target);
      }
    });
  });

  for (const button of actions) {
    button.addEventListener('click', async () => {
      const action = button.dataset.viewAction;
      button.closest('details').open = false;
      const target = button.dataset.viewId || view;
      if (action === 'create' || action === 'rename') {
        openViewEditor(action, 'personal', target);
        if (action === 'rename') form.elements.name.value = button.dataset.viewName || '';
        return;
      }
      if (action === 'delete' && !await ui.confirm('Delete this saved view?', {
        title: 'Delete view', confirmLabel: 'Delete view',
      })) return;
      const fields = new FormData();
      if (action === 'default') fields.set('enabled', button.dataset.enabled);
      save(action, fields, null, target);
    });
  }
  form.addEventListener('submit', event => {
    event.preventDefault();
    errorMessage.hidden = true;
    save(form.dataset.action, new FormData(form), null, form.dataset.targetView || view);
  });
})();
