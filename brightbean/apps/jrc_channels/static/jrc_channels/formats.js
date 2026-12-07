"use strict";

(function () {
    function openLinkedFormats() {
        const formats = document.getElementById(location.hash.slice(1));
        if (formats?.hasAttribute("data-channel-formats")) {
            formats.open = true;
            formats.scrollIntoView({block: "start"});
        }
    }

    function focusControl(control) {
        const trigger = control?.closest(".jrc-select")?.querySelector(".jrc-select-trigger");
        (trigger || control)?.focus({preventScroll: true});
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

    for (const formats of document.querySelectorAll("[data-channel-formats]")) {
        const status = formats.querySelector("[data-format-status]");
        const reload = formats.querySelector("[data-format-reload]");
        const summary = formats.querySelector("summary");
        let fields = formats.querySelector("[data-format-fields]");

        function showStatus(message, state) {
            status.textContent = message;
            status.dataset.state = state;
        }

        function replaceFields(html, action) {
            const oldCustom = fields.querySelector("[data-format-add-custom]");
            fields.insertAdjacentHTML("beforebegin", html);
            const replacement = fields.previousElementSibling;
            if (action !== "add_custom") {
                const newCustom = replacement.querySelector("[data-format-add-custom]");
                newCustom.open = oldCustom.open;
                for (const name of ["name", "allows_images"]) {
                    newCustom.querySelector('[name="' + name + '"]').value =
                        oldCustom.querySelector('[name="' + name + '"]').value;
                }
            }
            fields.remove();
            fields = replacement;
            window.jrcUI.refresh(fields);
        }

        async function save(form, action, control, restoreFocus = true) {
            if (fields.disabled || !reload.hidden) return;
            const data = new FormData(form);
            data.set("action", action);
            fields.disabled = true;
            fields.setAttribute("aria-busy", "true");
            showStatus("Saving…", "saving");
            try {
                while (true) {
                    const response = await fetch(form.getAttribute("action"), {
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
                        if (!await window.jrcUI.confirm(message, {title, danger: action === "remove"})) return;
                        showStatus("Saving…", "saving");
                        data.set("confirmed_outputs", count);
                        continue;
                    }
                    if (!response.ok || !result?.html) {
                        reload.hidden = !result?.reload;
                        throw new Error(result?.error || "Could not save this format. Try again.");
                    }
                    replaceFields(result.html, action);
                    showStatus("Saved", "saved");
                    break;
                }
            } catch (error) {
                if (control?.matches("[data-format-name]")) {
                    control.setAttribute("aria-invalid", "true");
                    control.dataset.failedValue = control.value;
                }
                const message = error.name === "TypeError" || error.name === "TimeoutError"
                    ? "Could not save this format. Check your connection and try again." : error.message;
                showStatus(message, "error");
            } finally {
                fields.disabled = false;
                fields.removeAttribute("aria-busy");
                if (control?.isConnected && control.matches("select")) {
                    control.value = [...control.options].find(option => option.defaultSelected)?.value ?? "";
                    window.jrcUI.refresh(form);
                }
                if (restoreFocus && (document.activeElement === document.body || !document.activeElement)) {
                    const format = data.get("format");
                    const row = format && fields.querySelector('[data-format-row="' + CSS.escape(format) + '"]');
                    const next = action === "add_custom" ? fields.querySelector('[data-format-focus="custom"]')
                        : (row || fields).querySelector('[data-format-focus="' + action + '"]:not(:disabled)');
                    focusControl(control?.isConnected ? control : next || row?.querySelector("select") || summary);
                }
            }
        }

        function saveName(input, restoreFocus) {
            if (input.hidden || fields.disabled) return;
            if (input.value.trim() === input.defaultValue) {
                closeName(input, restoreFocus);
            } else if (restoreFocus || input.value !== input.dataset.failedValue) {
                save(input.form, "rename_custom", input, restoreFocus);
            }
        }

        reload.addEventListener("click", event => {
            event.preventDefault();
            history.replaceState(history.state, "", reload.href);
            location.reload();
        });
        formats.addEventListener("click", event => {
            const button = event.target.closest("[data-format-rename]");
            if (!button) return;
            const input = button.form.querySelector("[data-format-name]");
            button.hidden = true;
            input.hidden = false;
            input.focus();
            input.select();
        });
        formats.addEventListener("keydown", event => {
            if (!event.target.matches("[data-format-name]") || event.isComposing) return;
            if (event.key === "Escape" || event.key === "Enter") {
                event.preventDefault();
                if (event.key === "Escape") closeName(event.target, true);
                else saveName(event.target, true);
            }
        });
        formats.addEventListener("focusout", event => {
            if (event.target.matches("[data-format-name]")) saveName(event.target, false);
        });
        formats.addEventListener("change", event => {
            const select = event.target;
            if (select.matches("[data-format-add-built-in]")) {
                if (select.value) save(select.form, "add", select);
            } else if (select.matches('[data-format-row] select[name="allows_images"]')) {
                save(select.form, "images", select);
            }
        });
        formats.addEventListener("submit", event => {
            if (!fields.contains(event.target)) return;
            event.preventDefault();
            const button = event.submitter;
            if (button?.name === "action") save(event.target, button.value, button);
        });
    }

    openLinkedFormats();
    window.addEventListener("hashchange", openLinkedFormats);
})();
