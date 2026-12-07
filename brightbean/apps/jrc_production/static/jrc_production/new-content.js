"use strict";

(function () {
    // The initial section buttons and Create content submit the same form.
    // Keep the submitter enabled until native form serialization is complete.
    const initial = document.getElementById("new-content-form");
    if (initial) {
        let submitting = false;
        initial.addEventListener("submit", event => {
            if (submitting) {
                event.preventDefault();
                return;
            }
            submitting = true;
            initial.setAttribute("aria-busy", "true");
        });
        window.addEventListener("pageshow", () => {
            submitting = false;
            initial.removeAttribute("aria-busy");
        });
    }

    const stage = document.querySelector("[data-pending-stage]");
    if (stage?.elements.publish_at) {
        const dateLabel = stage.querySelector("[data-pending-date-label]");
        const updateDate = () => {
            dateLabel.hidden = stage.elements.stage.value !== "ready";
            stage.elements.publish_at.required = !dateLabel.hidden;
        };
        stage.elements.stage.addEventListener("change", updateDate);
        updateDate();
    }

    const actions = document.querySelector("[data-new-actions]");
    if (!actions) return;
    const finish = actions.querySelector("[data-new-finish]");
    const discard = actions.querySelector("[data-new-discard]");
    const error = actions.querySelector("[data-new-error]");
    const tab = finish.querySelector("[data-new-tab]");
    let busy = false;

    document.addEventListener("jrc:panel-ready", event => { if (event.detail?.tab) tab.value = event.detail.tab; });

    function setBusy(value) {
        busy = value;
        actions.setAttribute("aria-busy", String(value));
        actions.querySelectorAll("button[type=submit]").forEach(button => { button.disabled = value; });
    }

    function showError(text) {
        window.jrcUI.message(error, text, "error");
        error.hidden = false;
    }

    async function saveEdits() {
        return !window.jrcAutosave || await window.jrcAutosave.canLeave();
    }

    finish.addEventListener("submit", async event => {
        event.preventDefault();
        if (busy) return;
        setBusy(true);
        error.hidden = true;
        let leaving = false;
        try {
            if (!(await saveEdits())) return;
            HTMLFormElement.prototype.submit.call(finish);
            leaving = true;
        } catch {
            showError("Could not save your edits. Try again.");
        } finally {
            if (!leaving) setBusy(false);
        }
    });

    async function send(trash) {
        const body = new FormData(discard);
        if (trash) body.set("trash", "1");
        const response = await fetch(discard.action, {
            method: "POST", body, credentials: "same-origin",
            headers: {"X-Requested-With": "XMLHttpRequest", Accept: "application/json"},
        });
        return {status: response.status, data: await response.json().catch(() => ({}))};
    }

    async function cancel() {
        if (busy) return;
        setBusy(true);
        error.hidden = true;
        let leaving = false;
        try {
            if (!(await saveEdits())) return;
            let {status, data} = await send(false);
            if (status === 200 && data.confirm) {
                if (!(await window.jrcUI.confirm(data.confirm))) return;
                // Save edits made while the confirmation was visible as well.
                if (!(await saveEdits())) return;
                ({status, data} = await send(true));
            }
            if (status === 200 && data.url) {
                window.location.assign(data.url);
                leaving = true;
                return;
            }
            showError(data.error || "The new content was not removed. Reload the page and try again.");
        } catch {
            showError("The new content was not removed. Check the connection and try again.");
        } finally {
            if (!leaving) setBusy(false);
        }
    }

    discard.addEventListener("submit", event => { event.preventDefault(); cancel(); });
    // Leaving the editor is not consent to cancel a draft.
    document.querySelector("[data-new-leave]")?.addEventListener("click", async event => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        if (busy) return;
        const url = event.currentTarget.href;
        setBusy(true);
        let leaving = false;
        try {
            if (!(await saveEdits())) return;
            window.location.assign(url);
            leaving = true;
        } catch {
            showError("Could not save your edits. Try again.");
        } finally {
            if (!leaving) setBusy(false);
        }
    });
    window.addEventListener("pageshow", () => setBusy(false));
})();
