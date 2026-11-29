"use strict";
// P2-B49 (JRC-89): Approval shows what goes out with the chosen output. The first content item opens on
// load: a video plays in the same FreeFrame player as Content (comments included), signed in through a
// hidden POST into the iframe, so Brightbean never hands the FreeFrame token to the browser; an image
// shows its latest version. Static file because of the enforced CSP; runs again after a tab switch.
(function () {
    const panel = document.querySelector("[data-approval-output]");
    if (!panel || panel.dataset.ready) return;
    panel.dataset.ready = "1";
    const stage = panel.querySelector("[data-approval-stage]");
    const items = Array.from(panel.querySelectorAll("[data-approval-item]"));
    const dialog = panel.parentElement.querySelector("[data-approval-preview-dialog]");

    if (stage && items.length) {
        const frame = stage.querySelector("[data-approval-frame]");
        const form = stage.querySelector("[data-approval-sso]");
        const figure = stage.querySelector("[data-approval-image]");
        const image = stage.querySelector("[data-approval-image-img]");
        const missing = stage.querySelector("[data-approval-no-player]");
        const label = stage.querySelector("[data-approval-stage-label]");
        let loaded = "";

        function stopVideo() {
            if (loaded) frame.src = "about:blank";
            loaded = "";
            frame.hidden = true;
        }

        function open(item) {
            items.forEach(other => { if (other !== item) other.removeAttribute("aria-current"); });
            item.setAttribute("aria-current", "true");
            label.textContent = item.dataset.label || "";
            const player = item.dataset.player || "";
            const picture = item.dataset.image || "";
            missing.hidden = true;
            if (item.dataset.kind === "video") {
                figure.hidden = true;
                image.removeAttribute("src");
                if (!player) {
                    stopVideo();
                    missing.hidden = false;
                    return;
                }
                frame.hidden = false;
                if (loaded === player) return;
                loaded = player;
                form.querySelector('input[name="next"]').value = player;
                form.submit();
                return;
            }
            stopVideo();
            if (picture) {
                image.src = picture;
                image.alt = item.dataset.label || "";
                figure.hidden = false;
            } else {
                figure.hidden = true;
            }
        }

        items.forEach(item => item.addEventListener("click", () => open(item)));
        open(items[0]);
        document.addEventListener("jrc:panel-unload", function unload(event) {
            if (event.detail && event.detail.panel && !event.detail.panel.contains(panel)) return;
            document.removeEventListener("jrc:panel-unload", unload);
            stopVideo();
        });
    }

    // The thumbnail opens on the page in a window, not in a new tab (as in Thumbnails).
    if (dialog) {
        const picture = dialog.querySelector("[data-approval-preview-img]");
        let opener;
        panel.addEventListener("click", event => {
            const link = event.target.closest("a[data-approval-preview]");
            if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) return;
            event.preventDefault();
            opener = link;
            picture.src = link.href;
            picture.alt = link.querySelector("img")?.alt || "";
            dialog.showModal();
        });
        dialog.querySelector("[data-approval-preview-close]").addEventListener("click", () => dialog.close());
        dialog.addEventListener("click", event => { if (event.target === dialog) dialog.close(); });
        dialog.addEventListener("close", () => { if (opener && opener.isConnected) opener.focus(); });
    }
})();
