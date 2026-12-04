// JR Content: přidáno 2026-11-04 (blok P1-B10), AGPL-3.0.
// Choosing an image uploads it right away (one tap on a phone); the server checks it again.
"use strict";

document.querySelectorAll("[data-thumbnail-form]").forEach((form) => {
    const input = form.querySelector("[data-thumbnail-input]");
    const submit = form.querySelector("[data-thumbnail-submit]");
    const status = form.querySelector("[data-thumbnail-status]");
    const maxBytes = Number(form.dataset.maxBytes || 0);
    if (!input || !status) return;
    if (submit) submit.hidden = true;
    const reject = (message) => {
        window.jrcUI.message(status, `${message} JPG, PNG or WebP, up to 20 MB.`, "error");
        status.classList.add("text-red-700");
        input.setAttribute("aria-invalid", "true");
        input.value = "";
    };

    input.addEventListener("change", async () => {
        const file = input.files && input.files[0];
        if (!file) return;
        // Uploading navigates back to this tab. Captions save automatically (P2-B08): let them reach
        // the server first, and never discard one that could not be saved.
        const unsaved = () => Array.from(document.querySelectorAll("[data-caption-counter]"))
            .some((field) => field.value !== field.defaultValue);
        if (unsaved() && window.jrcAutosave) {
            status.textContent = "Saving the caption first…";
            await window.jrcAutosave.flushAll();
        }
        if (unsaved()) {
            reject("The caption changes are not saved yet. Wait until they are saved, then choose the image again.");
            return;
        }
        if (maxBytes && file.size > maxBytes) {
            reject("The file is larger than 20 MB.");
            return;
        }
        if (!/\.(jpe?g|png|webp)$/i.test(file.name)
            || (file.type && !["image/jpeg", "image/png", "image/webp"].includes(file.type))) {
            reject("This file type is not supported.");
            return;
        }
        status.classList.remove("text-red-700");
        input.removeAttribute("aria-invalid");
        status.textContent = "Uploading…";
        form.classList.add("is-uploading");
        form.submit();
    });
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
    const lifetime = new AbortController();
    let uploading = false;
    const guard = () => !uploading;
    window.jrcAutosave?.guards.add(guard);
    window.addEventListener("beforeunload", event => {
        if (!uploading) return;
        event.preventDefault();
        event.returnValue = "";
    }, {signal: lifetime.signal});
    document.addEventListener("jrc:panel-unload", event => {
        if (event.detail?.panel && !event.detail.panel.contains(root)) return;
        window.jrcAutosave?.guards.delete(guard);
        lifetime.abort();
    }, {signal: lifetime.signal});

    async function upload(files) {
        if (!files.length || uploading || (window.jrcAutosave && !(await window.jrcAutosave.canLeave()))) return;
        if (uploading) return;
        uploading = add.disabled = true;
        const errors = [];
        let count = 0;
        try {
            for (const [index, file] of files.entries()) {
                status.textContent = `Uploading ${index + 1} of ${files.length} · ${file.name}`;
                const body = new FormData(form);
                body.set("image", file);
                try {
                    const response = await fetch(form.action, {
                        method: "POST", body, credentials: "same-origin",
                        headers: {Accept: "application/json"},
                    });
                    if (!response.ok || response.redirected) {
                        const data = response.headers.get("Content-Type")?.includes("application/json") ? await response.json() : null;
                        throw new Error(data?.error || "The thumbnail could not be uploaded.");
                    }
                    count += 1;
                } catch (error) {
                    errors.push("Cannot be done: " + file.name + " · " + error.message.replace(/^Cannot be done: /, ""));
                }
            }
        } finally {
            uploading = add.disabled = false;
        }
        if (count) {
            if (errors.length) window.jrcUI.flash({title: errors.join("\n"), tone: "error"});
            const url = new URL(location.href);
            url.searchParams.delete("thumbnail_version");
            location.replace(url);
        } else if (errors.length) {
            window.jrcUI.message(status, errors.join("\n"), "error");
        }
    }

    add.addEventListener("click", () => picker.click());
    picker.addEventListener("change", () => {
        const files = [...picker.files];
        picker.value = "";
        upload(files);
    });
    window.jrcMedia.bindDrop(root, (kind, files) => {
        if (kind) upload(files);
        else window.jrcUI.message(status, window.jrcMedia.errorText("Drop the image into the Thumbnail field."), "error");
    }, {enabled: () => !uploading});
})();
