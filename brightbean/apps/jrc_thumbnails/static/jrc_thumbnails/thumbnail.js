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

// P2-B29: local drop target and progressive output picker. The server revalidates every file.
document.querySelectorAll("[data-thumbnail-drop]").forEach((form) => {
    const input = form.querySelector("[data-thumbnail-input]");
    const status = form.querySelector("[data-thumbnail-status]");
    ["dragenter", "dragover"].forEach((type) => form.addEventListener(type, (event) => {
        if (!event.dataTransfer?.types.includes("Files")) return;
        event.preventDefault();
        form.classList.add("is-dragging");
    }));
    form.addEventListener("dragleave", (event) => {
        if (!form.contains(event.relatedTarget)) form.classList.remove("is-dragging");
    });
    form.addEventListener("drop", (event) => {
        event.preventDefault();
        form.classList.remove("is-dragging");
        if (event.dataTransfer.files.length !== 1) {
            window.jrcUI.message(status, "Drop exactly one JPG, PNG or WebP image.", "error");
            return;
        }
        input.files = event.dataTransfer.files;
        input.dispatchEvent(new Event("change", {bubbles: true}));
    });
});
document.querySelectorAll("[data-thumbnail-output]").forEach((select) => {
    select.form.querySelector("[data-thumbnail-output-submit]").hidden = true;
    select.addEventListener("change", () => select.form.requestSubmit());
});
document.querySelectorAll("[data-thumbnail-trash]").forEach((form) => {
    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (await window.jrcUI.confirm("Move this thumbnail version to Trash? You can restore it later.")) form.submit();
    });
});
