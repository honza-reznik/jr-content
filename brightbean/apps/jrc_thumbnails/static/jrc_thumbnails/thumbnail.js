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
