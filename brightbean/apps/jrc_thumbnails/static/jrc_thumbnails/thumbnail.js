// JR Content: přidáno 2026-11-04 (blok P1-B10), AGPL-3.0.
// Choosing an image uploads it right away (one tap on a phone); the server checks it again.
"use strict";

(function () {
function bindThumbnailUploads(form, input, status, tab) {
    const uploads = window.jrcUploads;
    const target = uploads.target(form, form.dataset.output, form.dataset.outputTitle, "thumbnails");
    const lifetime = new AbortController();
    const matches = job => job.kind === "thumbnail" && job.post === target.post && job.output === target.output;
    const maxBytes = Number(form.dataset.maxBytes || 20 * 1024 * 1024);
    let nextURL;

    function select(files) {
        const accepted = [];
        const errors = [];
        for (const file of files) {
            if (file.size > maxBytes) errors.push(file.name + " is larger than 20 MB.");
            else if (!/\.(jpe?g|png|webp)$/i.test(file.name) ||
                     (file.type && !["image/jpeg", "image/png", "image/webp"].includes(file.type))) {
                errors.push(file.name + " is not a JPG, PNG or WebP image.");
            } else accepted.push(file);
        }
        if (errors.length) {
            window.jrcUI.message(status, errors.join(" "), "error");
            input.setAttribute("aria-invalid", "true");
        } else input.removeAttribute("aria-invalid");
        if (accepted.length) uploads.enqueue(accepted, target, () => ({kind: "thumbnail"}));
    }

    uploads.watch(() => {
        const waiting = uploads.matching(job => matches(job) && uploads.pending(job));
        if (waiting.length) status.textContent = waiting[0].labelStatus + " " + waiting[0].name;
    }, lifetime.signal);
    window.addEventListener("jrc:upload-settled", async ({detail: job}) => {
        if (!matches(job)) return;
        if (job.error) window.jrcUI.message(status, job.labelStatus, "error");
        else if (job.url) {
            nextURL = tab === "publish" ? location.href : job.url;
            status.textContent = "Thumbnail uploaded.";
        } else status.textContent = "Upload cancelled.";
        const hasPending = () => uploads.matching(entry => matches(entry) && uploads.pending(entry)).length;
        if (!nextURL || hasPending() || !form.isConnected) return;
        if (window.jrcAutosave && !(await window.jrcAutosave.canLeave())) return;
        const url = nextURL;
        nextURL = null;
        try {
            await window.jrcTabs.refresh(url, {beforeSwap: () => form.isConnected && !hasPending()});
        } catch (error) {
            window.jrcUI.message(status, error.message, "error");
        }
    }, {signal: lifetime.signal});
    document.addEventListener("jrc:panel-unload", event => {
        if (!event.detail?.panel || event.detail.panel.contains(form)) lifetime.abort();
    }, {signal: lifetime.signal});
    input.addEventListener("change", () => {
        const files = [...input.files];
        input.value = "";
        select(files);
    });
    return select;
}

document.querySelectorAll("[data-thumbnail-form]").forEach(form => {
    const input = form.querySelector("[data-thumbnail-input]");
    const status = form.querySelector("[data-thumbnail-status]");
    if (!input || !status) return;
    form.querySelector("[data-thumbnail-submit]").hidden = true;
    bindThumbnailUploads(form, input, status, "publish");
});

document.querySelectorAll("[data-thumbnail-trash]").forEach((form) => {
    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (await window.jrcUI.confirm("Move this thumbnail version to Trash? You can restore it later.")) form.submit();
    });
});

(function () {
    const root = document.querySelector("[data-thumbnail-tab]");
    if (!root) return;
    window.jrcMedia.bindMenus(root);
    const dialog = root.querySelector("[data-thumbnail-lightbox]");
    const copyDialog = root.querySelector("[data-thumbnail-copy-dialog]");
    const copyForm = copyDialog?.querySelector("[data-thumbnail-copy-form]");
    const previewStatus = dialog?.querySelector("[data-thumbnail-preview-status]");
    let stopPreviewRetry;

    function loadPreview(image, url, status, fallback) {
        const request = new AbortController();
        let timer;
        let objectUrl;
        image.removeAttribute("src");
        if (fallback) image.src = fallback;
        const stop = () => {
            request.abort();
            clearTimeout(timer);
            if (objectUrl) URL.revokeObjectURL(objectUrl);
        };
        function say(message) {
            if (status) status.textContent = message;
        }
        async function load() {
            try {
                const response = await fetch(url, {signal: request.signal});
                const retryAfter = response.headers.get("Retry-After");
                if (response.status === 503 && retryAfter) {
                    say("Preparing preview…");
                    timer = setTimeout(load, Math.max(1, Number(retryAfter) || 5) * 1000);
                    return;
                }
                if (!response.ok || !response.headers.get("Content-Type")?.startsWith("image/")) {
                    throw new Error("Preview unavailable");
                }
                const preview = await response.blob();
                if (request.signal.aborted) return;
                objectUrl = URL.createObjectURL(preview);
                image.src = objectUrl;
                say("");
            } catch {
                if (!request.signal.aborted) say("Preview unavailable.");
            }
        }
        load();
        return stop;
    }

    const smallImage = root.querySelector("[data-thumbnail-image][data-preview-src]");
    const stopSmallPreview = smallImage && loadPreview(smallImage, smallImage.dataset.previewSrc);
    function cleanupPreviews(event) {
        if (event.detail?.panel && !event.detail.panel.contains(root)) return;
        stopSmallPreview?.();
        stopPreviewRetry?.();
        document.removeEventListener("jrc:panel-unload", cleanupPreviews);
    }
    document.addEventListener("jrc:panel-unload", cleanupPreviews);
    dialog?.addEventListener("close", () => stopPreviewRetry?.());
    root.addEventListener("click", event => {
        const opener = event.target.closest("[data-thumbnail-copy-open]");
        if (opener && copyDialog && copyForm) {
            event.preventDefault();
            opener.closest(":popover-open")?.hidePopover();
            copyForm.action = opener.dataset.thumbnailCopyOpen;
            copyDialog.showModal();
            return;
        }
        if (event.target.closest("[data-thumbnail-copy-cancel]")) copyDialog?.close();
    });
    root.addEventListener("click", event => {
        const trigger = event.target.closest("[data-thumbnail-preview]");
        // Without the dialog (no active version) a link still opens the preview on its own.
        if (!trigger || !dialog) return;
        event.preventDefault();
        const menu = trigger.closest(":popover-open");
        if (menu) menu.hidePopover();
        const image = dialog.querySelector("img");
        stopPreviewRetry?.();
        previewStatus.textContent = "";
        stopPreviewRetry = loadPreview(image, trigger.dataset.src, previewStatus, trigger.dataset.fallback);
        image.alt = trigger.dataset.alt || trigger.querySelector("img")?.alt || "";
        dialog.showModal();
    });

    const form = root.querySelector("[data-thumbnail-add-form]");
    if (!form) return;
    const picker = form.querySelector("[data-thumbnail-add-input]");
    const add = form.querySelector("[data-thumbnail-add]");
    const status = form.querySelector("[data-thumbnail-add-status]");
    const upload = bindThumbnailUploads(form, picker, status, "thumbnails");
    add.addEventListener("click", () => picker.click());
    window.jrcMedia.bindDrop(root, (kind, files) => {
        if (kind) upload(files);
        else window.jrcUI.message(status, window.jrcMedia.errorText("Drop the image into the Thumbnail field."), "error");
    });
})();
})();
