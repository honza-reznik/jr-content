// JR Content: přidáno 2026-11-14 (blok P2-B08), AGPL-3.0.
// Channels of the content as tags, changed without a page load. The server answers with the redrawn
// tags; tabs that show channels (Video, Caption, Approval, Publish) reload their panel so they match.
// P2-B25 (JRC-11): one field with the tags, like a Notion multi-select. A click into the field opens the
// outputs to add (channel and format), typing filters them, arrows and Enter pick one, Esc closes;
// "×" on a tag removes the output. The list uses the look of the shared select (jrc_ui).
"use strict";

(function () {
    const box = document.querySelector("[data-channel-tags]");
    if (!box) return;
    const trashLabel = document.querySelector("[data-trash-label]");
    const updateTrashCount = (count) => {
        if (trashLabel && Number.isInteger(count)) trashLabel.textContent = `Trash (${count})`;
    };
    const CHANNEL_TABS = new Set(["content", "shotlist", "script", "thumbnails", "caption", "approval", "publish"]);
    const DATE_SAVE_ERROR = "The date could not be saved.";
    let busy = false;

    function enhanceDatePickers() {
        if (typeof HTMLInputElement.prototype.showPicker !== "function") return;
        for (const control of box.querySelectorAll(".format-date-control")) {
            control.querySelector(".format-date-input").tabIndex = -1;
            control.classList.add("is-enhanced");
        }
    }

    async function refreshPublishDate(outputId) {
        const selector = `[data-content-panel] [data-tab="publish"][data-output="${CSS.escape(outputId)}"]`;
        const url = location.href;
        const dateDetails = () => document.querySelector(selector)?.querySelector(`#publication-date-${CSS.escape(outputId)}`);
        if (!window.jrcTabs || !document.querySelector(selector)) return;
        let open = false;
        const refreshed = await window.jrcTabs.refresh(url, {beforeSwap: () => {
            if (location.href !== url || !document.querySelector(selector)) return false;
            open = dateDetails()?.open;
            return true;
        }});
        if (refreshed && open) {
            const details = dateDetails();
            if (details) details.open = true;
        }
    }

    async function saveOutputDate(form) {
        if (form.getAttribute("aria-busy") === "true") return;
        const feedback = form.querySelector("[data-date-feedback]");
        const input = form.querySelector('input[name="scheduled_at"]');
        const action = form.querySelector("[data-date-action]");
        const revision = form.querySelector('input[name="date_revision"]');
        const clear = form.querySelector("[data-clear-date]");
        const row = form.closest("[data-output-tag]");
        const value = input.value;
        if (!value && clear.hidden) {
            input.value = input.defaultValue;
            if (input.value) {
                feedback.textContent = "Only a proposed date can be cleared.";
                feedback.dataset.state = "error";
            }
            return;
        }
        action.value = value ? form.dataset.dateAction : form.dataset.clearAction;
        feedback.textContent = "Saving…";
        feedback.dataset.state = "saving";
        form.setAttribute("aria-busy", "true");
        try {
            const response = await fetch(form.getAttribute("action"), {
                method: "POST", body: new FormData(form), credentials: "same-origin",
                headers: {Accept: "application/json", "X-Requested-With": "XMLHttpRequest"},
            });
            const result = await response.json().catch(() => null);
            if (!response.ok || response.redirected || typeof result?.date_html !== "string") {
                feedback.textContent = result?.error || DATE_SAVE_ERROR;
                feedback.dataset.state = "error";
                input.value = input.defaultValue;
                return;
            }
            form.querySelector(".format-date-state").innerHTML = result.date_html;
            row.dataset.outputState = result.state;
            const moreChanges = input.value !== value;
            if (!moreChanges) input.value = result.value;
            input.defaultValue = result.value;
            form.dataset.dateAction = result.action;
            revision.value = result.revision;
            const clearFocused = document.activeElement === clear;
            clear.hidden = !result.can_clear;
            if (clear.hidden && clearFocused) {
                const trigger = form.querySelector(".is-enhanced [data-open-date]") || input;
                trigger.focus();
            }
            const message = await refreshPublishDate(row.dataset.outputTag).then(
                () => "Saved",
                () => "Saved. The Publish tab could not be updated."
            );
            feedback.textContent = message;
            feedback.dataset.state = "saved";
        } catch {
            feedback.textContent = DATE_SAVE_ERROR;
            feedback.dataset.state = "error";
            input.value = input.defaultValue;
        } finally {
            form.removeAttribute("aria-busy");
        }
        // A picker can emit another change before the last request has finished.
        if (form.isConnected && input.value !== input.defaultValue) saveOutputDate(form);
    }

    enhanceDatePickers();

    function say(text, error) {
        const status = box.querySelector("[data-channel-status], [data-channel-error]");
        if (!status) return;
        window.jrcUI.message(status, text, error ? "error" : "info");
        status.className = error ? "channel-tags-error" : "channel-tags-status";
        status.setAttribute("role", error ? "alert" : "status");
    }

    // The field is redrawn after every change, so its parts are looked up each time.
    const input = () => box.querySelector("[data-channel-input]");
    const list = () => box.querySelector("#channel-options");
    const options = () => [...box.querySelectorAll("#channel-options [role=option]")];
    const shown = () => options().filter((option) => !option.hidden);
    const words = (text) => String(text || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLocaleLowerCase();

    async function change(data, removing) {
        if (busy) return false;
        const panel = document.querySelector("[data-content-panel] [data-tab]");
        data.set("tab", panel ? panel.dataset.tab : "");
        data.set("output", panel?.dataset.output || "");
        busy = true;
        box.setAttribute("aria-busy", "true");
        let response = null, result = null;
        try {
            response = await fetch(box.dataset.url, {
                method: "POST", body: data, credentials: "same-origin",
                headers: {Accept: "application/json", "X-Requested-With": "XMLHttpRequest"},
            });
            result = await response.json().catch(() => null);
        } catch {
            response = null;
        }
        busy = false;
        box.removeAttribute("aria-busy");
        if (!response || response.redirected || !result || result.html === undefined) {
            say(response ? "The channels could not be changed. Reload the page and try again." : "No connection. The channels did not change; try again.", true);
            return false;
        }
        close();
        box.innerHTML = result.html;
        enhanceDatePickers();
        window.htmx?.process(box);
        updateTrashCount(result.trash_count);
        if (result.undo) {
            const ui = window.jrcUI;
            ui.toast({ title: result.message, tone: "success", actions: [ui.trashUndo(result.undo, title => {
                document.body.dispatchEvent(new CustomEvent("jrc:trash-changed", { bubbles: true, detail: { type: "output" } }));
                ui.toast({ title, tone: "success" });
            })] });
        } else if (response.ok && result.message) {
            window.jrcUI.toast({ title: result.message, tone: "success" });
        } else {
            say(result.error || "", !response.ok);
        }
        if (response.ok && panel && CHANNEL_TABS.has(panel.dataset.tab) && window.jrcTabs) window.jrcTabs.reload();
        if (response.ok && removing) box.querySelector("[data-channel-input], .channel-tag-remove button")?.focus();
        if (response.ok && data.get("action") === "rename_output") {
            const outputId = CSS.escape(data.get("platform_post"));
            box.querySelector(`[data-rename-output="${outputId}"]`)?.focus({preventScroll: true});
        }
        return response.ok;
    }

    box.addEventListener("submit", async (event) => {
        const form = event.target.closest("form");
        if (!form || !box.contains(form)) return;
        if (form.matches("[data-output-date-form]")) {
            event.preventDefault();
            if (!busy) saveOutputDate(form);
            return;
        }
        event.preventDefault();
        if (busy) return;
        const data = new FormData(form);
        const removing = data.get("action") === "remove_channel";
        if (removing) {
            // P2-B14: the output's name ("YouTube · Shorts · Ella"), as one channel may carry several outputs.
            const name = form.closest("[data-output-tag]")?.dataset.outputLabel;
            if (!(await window.jrcUI.confirm(`Move ${name || "this output"} to Trash? You can restore its saved work.`))) return;
        }
        change(data, removing);
    });

    box.addEventListener("change", (event) => {
        const input = event.target.closest('[data-output-date-form] input[name="scheduled_at"]');
        if (input) input.form.requestSubmit();
    });

    box.addEventListener("click", (event) => {
        const picker = event.target.closest("[data-open-date]");
        if (picker) {
            const control = picker.closest(".format-date-control");
            const input = control.querySelector(".format-date-input");
            try { input.showPicker(); }
            catch {
                control.classList.remove("is-enhanced");
                input.removeAttribute("tabindex");
                input.focus();
            }
            return;
        }
        const clear = event.target.closest("[data-clear-date]");
        if (!clear) return;
        const form = clear.closest("[data-output-date-form]");
        form.querySelector('input[name="scheduled_at"]').value = "";
        form.requestSubmit();
    });

    box.addEventListener("click", (event) => {
        const link = event.target.closest("[data-open-output-publish]");
        if (!link || !window.jrcTabs || event.defaultPrevented || event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        window.jrcTabs.show(link.href, {
            push: true,
            focus: '[data-output-link][aria-current="page"]',
            navigateOnError: false,
        });
    });

    async function add(option) {
        const field = box.querySelector("[data-channel-field]");
        const data = new FormData();
        data.set("csrfmiddlewaretoken", field.dataset.csrf);
        data.set("action", "add_channel");
        data.set("channel", option.dataset.value);
        await change(data, false);
    }

    function activate(option, scroll = true) {
        for (const item of options()) {
            const on = item === option;
            item.classList.toggle("is-active", on);
            item.setAttribute("aria-selected", String(on));
        }
        const field = input();
        if (option) {
            field.setAttribute("aria-activedescendant", option.id);
            if (scroll) option.scrollIntoView({block: "nearest"});
        } else {
            field.removeAttribute("aria-activedescendant");
        }
    }

    function filter(typed) {
        const field = input(), menu = list();
        if (!field || !menu) return;
        const query = words(field.value).split(/\s+/).filter(Boolean);
        for (const option of options()) {
            const text = words(option.dataset.search);
            option.hidden = !query.every((word) => text.includes(word));
        }
        for (const group of menu.querySelectorAll("[data-channel-group]")) {
            group.hidden = ![...group.querySelectorAll("[role=option]")].some((option) => !option.hidden);
        }
        const none = menu.querySelector("[data-channel-none]");
        none.hidden = shown().length > 0;
        none.querySelector("[data-channel-query]").textContent = field.value.trim();
        const active = menu.querySelector(".is-active");
        if (typed) activate(query.length ? shown()[0] : null);
        else if (active?.hidden) activate(null);
        position();
    }

    function position() {
        const menu = list(), anchor = box.querySelector("[data-channel-field]");
        if (!menu || menu.hidden || !anchor) return;
        const rect = anchor.getBoundingClientRect(), edge = 8;
        const width = Math.min(Math.max(rect.width, 260), innerWidth - edge * 2);
        const below = innerHeight - rect.bottom - edge, above = rect.top - edge;
        const up = below < 200 && above > below;
        menu.style.width = `${width}px`;
        menu.style.left = `${Math.max(edge, Math.min(rect.left, innerWidth - width - edge))}px`;
        menu.style.maxHeight = `${Math.max(120, Math.min(320, up ? above : below))}px`;
        menu.style.top = up ? "auto" : `${rect.bottom + 4}px`;
        menu.style.bottom = up ? `${innerHeight - rect.top + 4}px` : "auto";
    }

    function open(typed = false) {
        const field = input(), menu = list();
        if (!field || !menu) return;
        if (document.activeElement !== field) field.focus({preventScroll: true});
        if (menu.hidden) {
            menu.hidden = false;
            menu.showPopover?.();
            field.setAttribute("aria-expanded", "true");
        }
        filter(typed);
    }

    function close() {
        const field = input(), menu = list();
        if (!menu || menu.hidden) return;
        if (menu.matches(":popover-open")) menu.hidePopover();
        activate(null);
        menu.hidden = true;
        field?.setAttribute("aria-expanded", "false");
    }

    // Choosing from the list keeps the focus in the field (the list closes when the focus leaves it).
    box.addEventListener("mousedown", (event) => { if (event.target.closest("#channel-options")) event.preventDefault(); });
    // A click in the format field opens the list.
    box.addEventListener("click", (event) => {
        const option = event.target.closest("#channel-options [role=option]");
        if (option) { add(option); return; }
        if (event.target.closest("#channel-options, .channel-tag-remove, .channel-tag-rename")) return;
        if (event.target.closest("[data-channel-field].is-editable")) open();
    });
    box.addEventListener("toggle", event => {
        const picker = event.target;
        if (!picker.matches(".channel-tag-rename[open]")) return;
        box.querySelectorAll(".channel-tag-rename[open]").forEach(other => {
            if (other !== picker) other.open = false;
        });
        picker.querySelector("input")?.focus();
    }, true);
    box.addEventListener("keydown", event => {
        const picker = event.target.closest(".channel-tag-rename[open]");
        if (event.key === "Escape" && picker) {
            picker.open = false;
            picker.querySelector("summary").focus();
        }
    });
    document.addEventListener("click", event => {
        box.querySelectorAll(".channel-tag-rename[open]").forEach(picker => {
            if (!picker.contains(event.target)) picker.open = false;
        });
    });
    box.addEventListener("pointerover", event => {
        const option = event.target.closest("#channel-options [role=option]");
        if (option && event.pointerType === "mouse") activate(option, false);
    });
    box.addEventListener("input", (event) => { if (event.target.matches("[data-channel-input]")) open(true); });
    box.addEventListener("keydown", (event) => {
        const field = event.target.closest("[data-channel-input]");
        if (!field) return;
        const menu = list();
        const closed = !menu || menu.hidden;
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            if (closed) open();
            const items = shown();
            if (!items.length) return;
            const index = items.indexOf(menu.querySelector(".is-active"));
            const step = event.key === "ArrowUp" ? -1 : 1;
            activate(items[index < 0 && step < 0 ? items.length - 1 : (index + step + items.length) % items.length]);
        } else if (event.key === "Home" || event.key === "End") {
            if (closed || field.value) return;
            event.preventDefault();
            activate(event.key === "Home" ? shown()[0] : shown().at(-1));
        } else if (event.key === "Enter") {
            event.preventDefault();
            if (closed) { open(); return; }
            const active = menu.querySelector(".is-active");
            if (active && !active.hidden) add(active);
        } else if (event.key === "Escape" && !closed) {
            event.preventDefault();
            event.stopPropagation();
            close();
        } else if (event.key === "Tab") {
            close();
        } else if (event.key === "Backspace" && !field.value) {
            // The last tag's "×" gets the focus; removing still asks first.
            const last = [...box.querySelectorAll("[data-rename-output], .channel-tag > .channel-tag-remove button")].at(-1);
            if (last) { event.preventDefault(); close(); last.focus(); }
        }
    });
    box.addEventListener("focusout", (event) => {
        if (!event.target.matches("[data-channel-input]")) return;
        setTimeout(() => { if (!box.contains(document.activeElement)) close(); }, 0);
    });
    document.addEventListener("pointerdown", (event) => { if (!box.contains(event.target)) close(); });
    document.addEventListener("scroll", position, true);
    window.addEventListener("resize", position);
    window.visualViewport?.addEventListener("resize", position);

    // "Add channel" in a tab that needs a channel first opens the field's list right here.
    document.addEventListener("click", (event) => {
        const link = event.target.closest("[data-open-channels]");
        if (!link || !input()) return;
        event.preventDefault();
        box.scrollIntoView({block: "center", behavior: "smooth"});
        open();
    });

    document.body.addEventListener("htmx:afterSwap", (event) => {
        if (event.detail.target.id === "trash-dialog-body") {
            const dialog = document.getElementById("content-trash-dialog");
            if (dialog && !dialog.open) dialog.showModal();
        }
    });

    document.body.addEventListener("jrc:trash-changed", async (event) => {
        try {
            const response = await fetch(box.dataset.url, {credentials: "same-origin", signal: AbortSignal.timeout(15000)});
            if (!response.ok || response.redirected) return;
            const result = await response.json();
            box.innerHTML = result.html;
            enhanceDatePickers();
            window.htmx?.process(box);
            updateTrashCount(result.trash_count);
            // Version editors and Content refresh their own panel after a Trash action.
            if (!["version", "media"].includes(event.detail?.type)) window.jrcTabs?.reload();
        } catch { say("Reload the detail to see the restored output.", true); }
    });
})();
