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
        window.jrcUI.message(status, "Caption copied.", "success");
    } catch {
        caption.focus();
        caption.select();
        window.jrcUI.message(status, "Select and copy the caption.");
    }
});

// Publication confirmations are handled centrally by jrcUI.
}


// P2-B27: lazy SSO into the same 720p player as Video. Closing/unloading stops sound.
(function () {
    const dialog = document.querySelector("[data-publish-dialog]");
    if (!dialog || dialog.dataset.ready) return;
    dialog.dataset.ready = "1";
    const panel = dialog.closest("[role=tabpanel]");
    const frame = dialog.querySelector("[data-publish-frame]");
    const form = dialog.querySelector("[data-publish-sso]");
    let opener;
    let observer;
    let expiry;
    function stopWatching() {
        if (observer) observer.disconnect();
        clearTimeout(expiry);
    }
    frame.addEventListener("load", () => {
        stopWatching();
        if (!dialog.open) return;
        const doc = frame.contentDocument;
        if (!doc) return;
        function play() {
            const video = doc.querySelector("video");
            if (!video) return;
            stopWatching();
            // The parent click grants playback to this same-origin iframe.
            video.autoplay = true;
            video.play().catch(() => { /* The player's Play button remains available. */ });
        }
        observer = new MutationObserver(play);
        observer.observe(doc, {childList:true, subtree:true});
        expiry = setTimeout(stopWatching, 30000);
        play();
    });
    panel.addEventListener("click", event => {
        const button = event.target.closest("[data-publish-preview]");
        if (!button) return;
        opener = button;
        dialog.querySelector("h2").textContent = button.dataset.previewLabel;
        form.querySelector('[name="next"]').value = button.dataset.publishPreview;
        dialog.showModal();
        form.submit();
    });
    dialog.querySelector("[data-publish-close]").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => {
        stopWatching();
        frame.src = "about:blank";
        if (opener && opener.isConnected) opener.focus();
    });
    document.addEventListener("jrc:panel-unload", function unload(event) {
        if (event.detail && event.detail.panel && !event.detail.panel.contains(dialog)) return;
        document.removeEventListener("jrc:panel-unload", unload);
        if (dialog.open) dialog.close();
        frame.src = "about:blank";
    });
})();
