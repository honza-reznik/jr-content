(() => {
    const form = document.getElementById("user-roles");
    if (!form) return;

    const saveUrl = form.getAttribute("action");
    // The role fields are associated with the form from both member tables.
    const fields = [...form.elements].filter(field => field.hasAttribute("data-role-revision"));
    const originalRoles = new Map(fields.map(field => [field, field.value]));
    const saveButton = document.querySelector('button[form="user-roles"]');
    const error = document.getElementById("user-roles-error");
    const dialog = document.getElementById("user-roles-leave");
    let destination;
    let saving = false;

    const changedFields = () => fields.filter(field => field.value !== originalRoles.get(field));
    const warnBeforeUnload = event => {
        event.preventDefault();
        event.returnValue = "";
    };

    function syncControls() {
        const dirty = changedFields().length > 0;
        saveButton.disabled = saving || !dirty;
        saveButton.textContent = saving ? "Saving…" : "Save";
        if (dirty) window.addEventListener("beforeunload", warnBeforeUnload);
        else window.removeEventListener("beforeunload", warnBeforeUnload);
    }

    async function saveRoles(continueWith) {
        if (saving || !changedFields().length) return;
        saving = true;
        syncControls();
        error.hidden = true;
        const data = new FormData(form);
        data.delete("role");
        data.delete("org_role");
        data.set("changes", JSON.stringify(changedFields().map(field => ({
            member: field.dataset.member,
            role: field.value,
            revision: field.dataset.roleRevision,
            org_only: field.hasAttribute("data-org-only"),
        }))));
        for (const field of fields) field.disabled = true;
        try {
            const response = await fetch(saveUrl, {
                method: "POST",
                headers: {Accept: "application/json"},
                body: data,
            });
            const result = response.headers.get("Content-Type")?.includes("application/json")
                ? await response.json() : {};
            if (!response.ok || !result.saved) {
                throw new Error(result.error || "Could not save your role changes. Check your access and try again.");
            }
            for (const field of fields) originalRoles.set(field, field.value);
            syncControls();
            continueWith();
        } catch (failure) {
            error.textContent = failure.message;
            error.hidden = false;
            error.scrollIntoView({block: "nearest"});
        } finally {
            saving = false;
            for (const field of fields) field.disabled = false;
            syncControls();
        }
    }

    function confirmLeaving(continueWith) {
        destination = continueWith;
        if (!dialog.open) dialog.showModal();
    }

    for (const field of fields) field.addEventListener("change", syncControls);
    form.addEventListener("submit", event => {
        event.preventDefault();
        saveRoles(() => window.location.assign(saveUrl));
    });

    document.addEventListener("click", event => {
        if (event.defaultPrevented || event.button || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) {
            return;
        }
        const link = event.target.closest("a[href]");
        if (!link || link.hasAttribute("download") || (link.target && link.target !== "_self")) return;
        const url = new URL(link.href, location.href);
        if (url.origin !== location.origin) return;
        if (url.href.split("#")[0] === location.href.split("#")[0] && url.hash) return;
        if (!saving && !changedFields().length) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        if (!saving) confirmLeaving(() => window.location.assign(url.href));
    }, true);

    document.addEventListener("submit", event => {
        // In-place forms cancel native submission in their own handlers.
        if (event.defaultPrevented || event.target === form || (!saving && !changedFields().length)) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        if (!saving) confirmLeaving(() => event.target.requestSubmit(event.submitter));
    });

    dialog.addEventListener("click", event => {
        const choice = event.target.closest("[data-leave-choice]")?.dataset.leaveChoice;
        if (!choice) return;
        const continueWith = destination;
        dialog.close();
        if (choice === "save") saveRoles(continueWith);
        if (choice === "discard") {
            for (const [field, value] of originalRoles) field.value = value;
            syncControls();
            continueWith();
        }
    });

    syncControls();
})();
