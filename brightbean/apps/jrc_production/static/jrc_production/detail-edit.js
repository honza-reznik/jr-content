"use strict";

// Shared by the rich editors, captions and shotlist. The fallback also works on plain HTTP/mobile.
window.jrcCopyText = async function (text, button) {
    const focused = document.activeElement;
    try {
        let copied = false;
        if (navigator.clipboard && window.isSecureContext) {
            try { await navigator.clipboard.writeText(text); copied = true; } catch { /* permission denied: use the local fallback */ }
        }
        if (!copied) {
            const area = document.createElement("textarea");
            area.value = text;
            area.style.cssText = "position:fixed;left:0;top:0;opacity:0";
            document.body.append(area);
            area.focus(); area.select(); area.setSelectionRange(0, area.value.length);
            try { copied = document.execCommand("copy"); } finally { area.remove(); focused?.focus(); }
            if (!copied) throw new Error("Copy failed");
        }
        button.textContent = "Copied";
    } catch { button.textContent = "Copy failed — try again"; }
    button.setAttribute("aria-live", "polite");
    clearTimeout(button.copyTimer);
    button.copyTimer = setTimeout(() => { button.textContent = "Copy"; }, 2500);
};

async function submit(form) {
    const response = await fetch(form.action, { method: "POST", body: new FormData(form),
        headers: { Accept: "application/json" }, credentials: "same-origin" });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || response.redirected) throw new Error(data.error || "Could not save. Check your access and try again.");
    return data;
}
const statusLine = document.querySelector("[data-detail-status]");
// A tab change clears save confirmations. Errors stay visible until dismissed.
function setStatus(text, error = false) {
    window.jrcUI.message(statusLine, text, error ? "error" : "success");
}
document.addEventListener("jrc:panel-unload", () => setStatus(""));
const rename = document.querySelector("[data-inline-rename]");
if (rename) {
    const start = document.querySelector("[data-rename-start]");
    const heading = document.querySelector("[data-content-heading]");
    const input = rename.elements.title;
    let saved = input.value, pending = false, cancelled = false;
    function close() { rename.hidden = true; heading.hidden = false; }
    start.addEventListener("click", () => {
        input.value = saved; cancelled = false;
        heading.hidden = true; rename.hidden = false; input.focus(); input.select();
    });
    async function save() {
        if (pending || cancelled || rename.hidden) return;
        if (input.value.trim() === saved) { close(); return; }
        if (!input.reportValidity()) return;
        pending = true; input.readOnly = true;
        try {
            const data = await submit(rename);
            saved = data.title; start.textContent = saved; close(); setStatus(data.message);
            document.title = `${saved} · ${rename.dataset.workspaceName}`;
        } catch (error) { setStatus(error.message, true); }
        finally { pending = false; input.readOnly = false; }
    }
    rename.addEventListener("submit", event => { event.preventDefault(); save(); });
    input.addEventListener("blur", save);
    input.addEventListener("keydown", event => {
        if (event.key === "Escape" && !pending) { event.preventDefault(); cancelled = true; input.value = saved; close(); start.focus(); }
    });
}
// P2-B25 (JRC-48): Stage moves the content exactly like a drag on the board: the same mover, window
// (approval comment, publication date), server rules and refusal reasons (stage-move.js, board_move).
const STAGE_NOTICE = "jrc-detail-stage-notice";
const stageField = document.querySelector("[data-stage-field]");
const stageSelect = stageField && stageField.querySelector("select");
if (stageField && window.jrcStageMove) {
    const ui = window.jrcUI;
    const item = {
        id: stageField.dataset.post, stage: stageField.dataset.stage, canApprove: stageField.dataset.canApprove === "1",
        moves: stageField.dataset.moves.split(" ").filter(Boolean), title: stageField.dataset.title,
    };
    const revert = () => { if (stageSelect) { stageSelect.value = item.stage; window.jrcUI.refresh(stageField); } };
    const mover = window.jrcStageMove.create({
        url: stageField.dataset.url,
        onBusy: on => { if (stageSelect) stageSelect.disabled = on; },
        onCancel: revert,
        // A move shows the page again: first the same check as a tab switch (save open edits, ask before
        // losing unsaved text or stopping a running upload). Declined = the Stage stays as it was.
        beforeSend: async () => (window.jrcAutosave ? window.jrcAutosave.canLeave() : true),
        async onSubmit(items, action, fields) {
            const rows = await mover.withAlternatives(items, action, fields);
            if (rows) showResult(rows[0]);
        },
    });
    function reloadDetail(row) {
        try { sessionStorage.setItem(STAGE_NOTICE, JSON.stringify(row)); } catch { /* Storage can be disabled. */ }
        const url = new URL(location.href);
        const panel = document.querySelector("[data-content-panel] [data-tab]");
        if (panel?.dataset.tab) url.searchParams.set("tab", panel.dataset.tab);
        url.hash = "";
        location.replace(url.href);
    }
    function showResult(row) {
        if (row.ok && row.changed !== false) { reloadDetail(row); return; }
        revert();
        if (!row.dismissed) ui.toast({ title: row.message, tone: row.ok ? "info" : "error" });
    }
    try {
        const stored = sessionStorage.getItem(STAGE_NOTICE);
        sessionStorage.removeItem(STAGE_NOTICE);
        if (stored) {
            const row = JSON.parse(stored);
            ui.toast({ title: row.message, tone: "success", actions: row.undo ? [{
                label: "Undo",
                async run() {
                    const rows = await mover.send([{ ...item, token: row.undo }], "undo_move");
                    if (!rows?.length) return false;
                    showResult(rows[0]);
                },
            }] : [] });
        }
    } catch { /* Storage can be disabled. */ }
    stageSelect?.addEventListener("change", () => {
        if (stageSelect.value !== item.stage) mover.move([item], stageSelect.value);
    });
}
function updateTargetDateLayout(editor) {
    document.querySelector("[data-content-outputs]")?.classList.toggle("content-outputs-wide", editor.hidden);
    const start = document.querySelector("[data-set-target-date]");
    if (start) start.hidden = !editor.hidden;
}

document.addEventListener("jrc:target-date", event => {
    const editor = document.querySelector("[data-target-date]");
    if (editor && event.detail) {
        editor.outerHTML = event.detail;
        updateTargetDateLayout(document.querySelector("[data-target-date]"));
    }
});

document.addEventListener("click", event => {
    const editor = document.querySelector("[data-target-date]");
    if (event.target.closest("[data-set-target-date]") && editor) {
        editor.hidden = false;
        updateTargetDateLayout(editor);
        editor.querySelector("input[type=datetime-local]")?.focus();
    }
    const button = event.target.closest("[data-clear-proposal]");
    if (button) {
        button.form.elements.proposed_publish_at.value = "";
        button.form.requestSubmit();
    }
});

document.addEventListener("submit", async event => {
    const proposal = event.target.closest("[data-proposal-form]");
    if (!proposal) return;
    event.preventDefault();
    if (proposal.dataset.saving) return;
    proposal.dataset.saving = "true";
    const request = submit(proposal);
    const controls = proposal.querySelectorAll("input, button");
    controls.forEach(control => { control.disabled = true; });
    try {
        const data = await request;
        document.dispatchEvent(new CustomEvent("jrc:target-date", { detail: data.target_date_html }));
        const next = document.querySelector("[data-target-date]:not([hidden]) input[type=datetime-local], [data-set-target-date]:not([hidden])");
        next?.focus();
        setStatus(data.proposed_publish_at ? "Target date saved." : "Target date cleared.");
    } catch (error) { setStatus(error.message, true); }
    finally {
        delete proposal.dataset.saving;
        controls.forEach(control => { control.disabled = false; });
    }
});
document.addEventListener("click", event => {
    const button = event.target.closest("[data-copy-target], [data-copy-shotlist]");
    if (!button) return;
    const text = button.hasAttribute("data-copy-shotlist")
        ? [...document.querySelectorAll(".shotlist-row")].map(row => {
            // P2-B08: editors see the text in fields (edited in place), readers as plain text.
            const read = element => (element ? ("value" in element ? element.value : element.textContent) : "");
            const text = read(row.querySelector("[data-shotlist-copy-text]"));
            const note = read(row.querySelector(".shotlist-note")).trim();
            return text + (note ? " — " + note : "");
        }).join("\n")
        : document.getElementById(button.dataset.copyTarget).value;
    window.jrcCopyText(text, button);
});
document.addEventListener("submit", async event => {
    const form = event.target.closest("[data-version-name]");
    if (!form || form.dataset.richName !== undefined) return;
    event.preventDefault();
    const button = form.querySelector("button"), message = form.querySelector("[role=status]");
    if (button.disabled) return;
    button.disabled = true;
    try {
        const data = await submit(form);
        form.elements.name.value = data.name;
        document.querySelectorAll("[data-version-label]").forEach(label => {
            if (label.dataset.versionLabel === form.dataset.version) label.textContent = `V${data.number}${data.name ? ' – ' + data.name : ''}`;
        });
        window.jrcUI.message(message, "Name saved.", "success");
    } catch (error) { window.jrcUI.message(message, error.message, "error"); }
    finally { button.disabled = false; }
});
