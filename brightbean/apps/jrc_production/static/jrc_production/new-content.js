"use strict";

// P2-B51 (JRC-66): new content started by opening a section of the New content page. "Create content"
// keeps it (open edits are saved first, as on a tab switch); "Cancel" and "← Content board" remove it:
// deleted when nothing was saved, otherwise moved to Trash after a confirmation.
(function () {
    const actions = document.querySelector("[data-new-actions]");
    if (!actions) return;
    const finish = actions.querySelector("[data-new-finish]");
    const discard = actions.querySelector("[data-new-discard]");
    const error = actions.querySelector("[data-new-error]");
    const tab = finish.querySelector("[data-new-tab]");
    let busy = false;

    document.addEventListener("jrc:panel-ready", event => { if (event.detail?.tab) tab.value = event.detail.tab; });

    function showError(text) {
        window.jrcUI.message(error, text, "error");
        error.hidden = false;
    }

    finish.addEventListener("submit", async event => {
        event.preventDefault();
        if (busy) return;
        busy = true;
        try {
            if (window.jrcAutosave && !(await window.jrcAutosave.canLeave())) return;
            HTMLFormElement.prototype.submit.call(finish);
        } finally { busy = false; }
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
        busy = true;
        error.hidden = true;
        try {
            let {status, data} = await send(false);
            if (status === 200 && data.confirm) {
                if (!(await window.jrcUI.confirm(data.confirm))) return;
                ({status, data} = await send(true));
            }
            if (status === 200 && data.url) {
                window.location.assign(data.url);
                return;
            }
            showError(data.error || "The new content was not removed. Reload the page and try again.");
        } catch {
            showError("The new content was not removed. Check the connection and try again.");
        } finally { busy = false; }
    }

    discard.addEventListener("submit", event => { event.preventDefault(); cancel(); });
    document.querySelector("[data-new-leave]")?.addEventListener("click", event => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        cancel();
    });
})();
