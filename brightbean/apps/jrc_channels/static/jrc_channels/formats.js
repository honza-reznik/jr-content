"use strict";

(function () {
    function openLinkedFormats() {
        const formats = document.getElementById(location.hash.slice(1));
        if (formats?.matches(".channel-formats")) {
            formats.scrollIntoView({block: "start"});
        }
    }

    function focusControl(control, reveal = false) {
        const trigger = control?.closest(".jrc-select")?.querySelector(".jrc-select-trigger");
        const target = trigger || control;
        target?.focus({preventScroll: true});
        if (reveal) target?.scrollIntoView({block: "nearest"});
    }

    function closeName(input, restoreFocus = false) {
        const button = input.form.querySelector("[data-format-rename]");
        input.hidden = true;
        input.value = input.defaultValue;
        input.removeAttribute("aria-invalid");
        delete input.dataset.failedValue;
        button.hidden = false;
        if (restoreFocus) focusControl(button);
    }

    const panels = [];

    function needsSave() {
        return panels.some(panel => panel.needsSave());
    }

    async function saveBeforeLeaving() {
        const results = await Promise.all(panels.filter(panel => panel.needsSave()).map(panel => panel.finish()));
        return results.every(Boolean) && !needsSave();
    }

    for (const formats of document.querySelectorAll("[data-channel-formats]")) {
        const status = formats.querySelector("[data-format-status]");
        const reload = formats.querySelector("[data-format-reload]");
        const draftTemplate = formats.querySelector("[data-format-draft-template]");
        let fields = formats.querySelector("[data-format-fields]");
        let pending = null;
        let pendingName = null;

        function openName() {
            return fields.querySelector("[data-format-name]:not([hidden])");
        }

        function showStatus(message, state) {
            status.textContent = message;
            status.dataset.state = state;
            formats.classList.toggle("has-format-feedback", Boolean(message));
        }

        function replaceFields(replacement, action) {
            const draft = fields.querySelector("[data-format-draft]");
            if (draft && action !== "add_custom") {
                draft.elements.revision.value = replacement.querySelector('[name="revision"]').value;
                replacement.querySelector("[data-format-list]").append(draft);
            }
            fields.replaceWith(replacement);
            fields = replacement;
            window.jrcUI.refresh(fields);
        }

        function openDraft() {
            let draft = fields.querySelector("[data-format-draft]");
            if (!draft) {
                draft = draftTemplate.content.firstElementChild.cloneNode(true);
                draft.elements.revision.value = fields.querySelector('[name="revision"]').value;
                fields.querySelector("[data-format-list]").append(draft);
                window.jrcUI.refresh(draft);
            }
            // The dropdown restores focus to its trigger after dispatching change.
            queueMicrotask(() => draft.elements.name.focus());
        }

        function updateName(replacement, input) {
            // Keep the live controls so a click following blur can still be handled.
            const row = input.form;
            const updatedRow = replacement.querySelector('[data-format-row="' + CSS.escape(row.dataset.formatRow) + '"]');
            const revision = updatedRow.querySelector('[name="revision"]').value;
            fields.querySelectorAll('[name="revision"]').forEach(field => { field.value = revision; });
            for (const control of row.querySelectorAll("[data-format-focus]")) {
                const updated = updatedRow.querySelector('[data-format-focus="' + control.dataset.formatFocus + '"]');
                control.setAttribute("aria-label", updated.getAttribute("aria-label"));
                if (control.matches("[data-format-rename]")) {
                    control.title = updated.title;
                    control.replaceChildren(...updated.childNodes);
                }
            }
            input.defaultValue = updatedRow.querySelector("[data-format-name]").value;
            closeName(input);
            const select = row.querySelector("select");
            const trigger = row.querySelector(".jrc-select-trigger");
            if (trigger) {
                const label = select.getAttribute("aria-label");
                trigger.setAttribute("aria-label", `${label}: ${select.selectedOptions[0].label}`);
                document.getElementById(trigger.getAttribute("aria-controls"))?.setAttribute("aria-label", label);
            }
        }

        function resetSelect(control) {
            if (control?.isConnected && control.matches("select")) {
                control.value = [...control.options].find(option => option.defaultSelected)?.value ?? "";
                window.jrcUI.refresh(control.form);
            }
        }

        async function save(url, data, control, restoreFocus) {
            const action = data.get("action");
            const renaming = action === "rename_custom";
            if (renaming) control.readOnly = true;
            else fields.disabled = true;
            fields.setAttribute("aria-busy", "true");
            showStatus("Saving…", "saving");
            try {
                while (true) {
                    const response = await fetch(url, {
                        method: "POST",
                        credentials: "same-origin",
                        headers: {Accept: "application/json"},
                        body: data,
                        signal: AbortSignal.timeout(15000),
                    });
                    const result = await response.json().catch(() => null);
                    if (result?.confirmation) {
                        const {title, message, count} = result.confirmation;
                        showStatus("", "");
                        if (!await window.jrcUI.confirm(message, {title, danger: action === "remove"})) return false;
                        showStatus("Saving…", "saving");
                        data.set("confirmed_outputs", count);
                        continue;
                    }
                    if (!response.ok || !result?.html) {
                        reload.hidden = !result?.reload;
                        throw new Error(result?.error || "Could not save this format. Try again.");
                    }
                    const template = document.createElement("template");
                    template.innerHTML = result.html;
                    if (renaming) updateName(template.content.firstElementChild, control);
                    else replaceFields(template.content.firstElementChild, action);
                    showStatus("Saved", "saved");
                    return true;
                }
            } catch (error) {
                if (renaming) {
                    control.setAttribute("aria-invalid", "true");
                    control.dataset.failedValue = control.value;
                }
                const message = error.name === "TypeError" || error.name === "TimeoutError"
                    ? "Could not save this format. Check your connection and try again." : error.message;
                showStatus(message, "error");
                return false;
            } finally {
                if (renaming) control.readOnly = false;
                fields.disabled = false;
                fields.removeAttribute("aria-busy");
                resetSelect(control);
                if (restoreFocus && (document.activeElement === document.body || !document.activeElement)) {
                    const format = data.get("format");
                    const row = format && fields.querySelector('[data-format-row="' + CSS.escape(format) + '"]');
                    const next = (row || fields).querySelector('[data-format-focus="' + action + '"]:not(:disabled)');
                    const target = control?.isConnected && !control.hidden ? control
                        : next || row?.querySelector("select") || fields.querySelector('[data-format-focus="add"]');
                    focusControl(target, action === "add_custom");
                }
            }
        }

        function enqueue(form, action, control, restoreFocus = true) {
            const data = new FormData(form);
            data.set("action", action);
            const url = form.getAttribute("action");
            const previous = pending;
            const task = (async () => {
                if (previous && !await previous) {
                    resetSelect(control);
                    return false;
                }
                data.set("revision", fields.querySelector('[name="revision"]').value);
                return save(url, data, control, restoreFocus);
            })();
            pending = task;
            task.then(() => {
                if (pending === task) pending = null;
                if (pendingName === task) pendingName = null;
            });
            return task;
        }

        function saveName(input, restoreFocus) {
            if (pendingName) return pendingName;
            if (input.value.trim() === input.defaultValue) {
                closeName(input, restoreFocus);
                return true;
            }
            if (!reload.hidden || (!restoreFocus && input.value === input.dataset.failedValue)) return false;
            pendingName = enqueue(input.form, "rename_custom", input, restoreFocus);
            return pendingName;
        }

        function saveAction(form, action, control) {
            if (fields.disabled || !reload.hidden) return;
            const input = openName();
            if (input && saveName(input, false) === false) {
                resetSelect(control);
                focusControl(input);
                return;
            }
            enqueue(form, action, control);
        }

        panels.push({
            needsSave() {
                const input = openName();
                return pending !== null || (input && input.value.trim() !== input.defaultValue);
            },
            async finish() {
                const input = openName();
                const rename = input ? saveName(input, false) : true;
                const saved = await (pending || rename);
                const unsaved = openName();
                if (!saved && unsaved) focusControl(unsaved);
                return saved;
            },
        });

        reload.addEventListener("click", async event => {
            event.preventDefault();
            const input = openName();
            if (input) closeName(input);
            if (!await saveBeforeLeaving()) return;
            history.replaceState(history.state, "", reload.href);
            location.reload();
        });
        formats.addEventListener("click", async event => {
            const cancel = event.target.closest("[data-format-cancel]");
            if (cancel) {
                cancel.form.remove();
                focusControl(fields.querySelector('[data-format-focus="add"]'));
                return;
            }
            const button = event.target.closest("[data-format-rename]");
            if (!button || fields.disabled || !reload.hidden) return;
            const previous = openName();
            if (previous && !await saveName(previous, false)) {
                focusControl(previous);
                return;
            }
            if (!fields.contains(button) || fields.disabled || openName()) return;
            const input = button.form.querySelector("[data-format-name]");
            button.hidden = true;
            input.hidden = false;
            input.focus();
            input.select();
        });
        formats.addEventListener("keydown", event => {
            if (!event.target.matches("[data-format-name]") || event.isComposing || event.target.readOnly) return;
            if (event.key === "Escape" || event.key === "Enter") {
                event.preventDefault();
                if (event.key === "Escape") closeName(event.target, true);
                else saveName(event.target, true);
            }
        });
        formats.addEventListener("focusout", event => {
            if (event.target.matches("[data-format-name]:not([hidden])")) saveName(event.target, false);
        });
        formats.addEventListener("change", event => {
            const select = event.target;
            if (select.matches("[data-format-add-built-in]")) {
                if (select.value === "__custom__") {
                    resetSelect(select);
                    if (!fields.disabled && reload.hidden) openDraft();
                } else if (select.value) saveAction(select.form, "add", select);
            } else if (select.matches('[data-format-row] select[name="allows_images"]')) {
                saveAction(select.form, "images", select);
            }
        });
        formats.addEventListener("submit", event => {
            if (!fields.contains(event.target)) return;
            event.preventDefault();
            const button = event.submitter;
            if (button?.name === "action") saveAction(event.target, button.value, button);
        });
    }

    let leaving = false;
    document.addEventListener("click", async event => {
        if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey
            || event.altKey || !needsSave()) return;
        const link = event.target.closest("a[href]:not([download])");
        if (!link || (link.target && link.target !== "_self")) return;
        const url = new URL(link.href);
        if (url.protocol !== "http:" && url.protocol !== "https:") return;
        if (url.hash && url.origin + url.pathname + url.search === location.origin + location.pathname + location.search) return;
        event.preventDefault();
        if (leaving) return;
        leaving = true;
        try {
            if (await saveBeforeLeaving()) location.assign(url.href);
        } finally {
            leaving = false;
        }
    });
    window.addEventListener("beforeunload", event => {
        if (needsSave()) {
            event.preventDefault();
            event.returnValue = true;
        }
    });

    openLinkedFormats();
    window.addEventListener("hashchange", openLinkedFormats);
})();
