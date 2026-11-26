"use strict";

// P2-B08: the tab can be opened again without a page load; the document listeners are added once.
if (!window.jrcPublishReady) {
window.jrcPublishReady = true;
document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-copy-caption]");
    if (!button) return;

    const caption = document.getElementById(button.dataset.copyCaption);
    const status = document.querySelector(`[data-copy-status="${button.dataset.copyCaption}"]`);
    if (!caption || !status) return;

    try {
        await navigator.clipboard.writeText(caption.value);
        window.jrcUI.message(status, "Caption copied.");
    } catch {
        caption.focus();
        caption.select();
        window.jrcUI.message(status, "Select and copy the caption.");
    }
});

// Publication confirmations are handled centrally by jrcUI.
}
