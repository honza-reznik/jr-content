(function () {
  "use strict";
  const root = document.querySelector("[data-carousel]");
  if (!root) return;
  const list = root.querySelector(".jrc-media-items");
  const picker = root.querySelector("[data-item-files]");
  const addButton = root.querySelector("[data-item-add]");
  const imageFile = root.querySelector("[data-image-file]");
  const box = root.querySelector("[data-carousel-error]");
  const lifetime = new AbortController();
  let busy = false;
  let pointer = null;
  let ignorePreviewClick = false;

  window.jrcMedia.bindMenus(root);
  const showError = message => window.jrcUI.message(box, window.jrcMedia.errorText(message), "error");

  function reload(item, version) {
    const url = new URL(location.href);
    url.searchParams.set("output", root.dataset.selectedOutput);
    if (item) {
      url.searchParams.set("item", item);
      url.searchParams.set("version", version);
    }
    location.replace(url);
  }

  async function save(body) {
    const data = new FormData();
    for (const [key, values] of Object.entries(body)) {
      for (const value of Array.isArray(values) ? values : [values]) data.append(key, value);
    }
    const response = await fetch(root.dataset.action, {
      method: "POST", body: data, credentials: "same-origin",
      headers: {"X-CSRFToken": root.dataset.csrf, Accept: "application/json"}
    });
    if (response.status === 204) return;
    const result = response.headers.get("Content-Type")?.includes("application/json") ? await response.json() : null;
    if (!response.ok || response.redirected || !result) {
      throw new Error(result?.error || "The items could not be updated. Reload and try again.");
    }
    return result;
  }

  async function change(body) {
    if (busy) return false;
    busy = true;
    try {
      if (window.jrcAutosave && !(await window.jrcAutosave.canLeave())) return false;
      const result = await save(body);
      if (body.action === "trash") {
        window.jrcUI.flash({title: result.message, tone: "success", trashUndo: result.undo});
      }
      if (body.action === "rename_version") reload(body.item, body.version);
      else reload(result?.item, result?.version);
      return true;
    } catch (error) {
      showError(error.message);
      return false;
    } finally {
      busy = false;
    }
  }

  async function move(item, before) {
    if (busy) return;
    const previous = [...list.querySelectorAll("[data-item]")];
    list.insertBefore(item, before);
    if (!(await change({action: "reorder", order: [...list.querySelectorAll("[data-item]")].map(row => row.dataset.item)}))) {
      previous.forEach(row => list.insertBefore(row, list.querySelector("[data-upload-item]")));
      item.querySelector("a").focus();
    }
  }

  async function addItems(files) {
    if (!picker || !files.length || busy) return;
    if (window.jrcAutosave && !(await window.jrcAutosave.canLeave())) return;
    if (busy) return;
    busy = true;
    addButton.disabled = true;
    root.setAttribute("data-adding-items", "");
    window.jrcUI.message(box, "", "error");
    const pending = files.map(file => {
      const tile = document.createElement("li");
      tile.className = "jrc-media-item jrc-media-pending";
      tile.setAttribute("data-upload-item", "");
      const name = document.createElement("strong");
      name.textContent = file.name;
      const status = document.createElement("span");
      status.textContent = "Waiting";
      status.setAttribute("role", "status");
      const progress = document.createElement("progress");
      progress.max = 100;
      progress.value = 0;
      progress.setAttribute("aria-label", "Upload progress for " + file.name);
      tile.append(name, status, progress);
      list.append(tile);
      return {file, status, progress};
    });
    pending[0].progress.scrollIntoView({block: "nearest", inline: "nearest"});
    const errors = [];
    let saved;
    let interrupted;
    try {
      for (const {file, status, progress} of pending) {
        const report = (label, percent) => {
          status.textContent = label;
          if (percent == null) progress.removeAttribute("value");
          else progress.value = percent;
        };
        try {
          if (/\.(jpe?g|png|webp)$/i.test(file.name) || /^image\/\w+$/i.test(file.type)) {
            report("Uploading image…");
            saved = await save({action: "image", image: file});
            report("Uploaded", 100);
          } else {
            saved = await root.jrcUploadNewVideo(file, report);
            report("Converting…", 100);
          }
        } catch (error) {
          report("Upload failed", 0);
          interrupted ||= error.upload;
          errors.push(file.name + " · " + error.message.replace(/^Cannot be done: /, ""));
        }
      }
    } finally {
      busy = false;
      addButton.disabled = false;
      root.removeAttribute("data-adding-items");
    }
    const selection = interrupted || saved;
    if (errors.length) {
      // The file name leads each line as written; errorText() would change its first letter.
      const message = "Cannot be done: " + errors.join("\n");
      if (selection) window.jrcUI.flash({title: message, tone: "error"});
      else showError(message);
    }
    // Reopen the persisted item, including its original filename and the normal resume actions.
    if (selection) reload(selection.item, selection.version);
    else list.querySelectorAll("[data-upload-item]").forEach(tile => tile.remove());
  }

  function guard() { return !root.hasAttribute("data-adding-items"); }
  function warnLeave(event) {
    if (!root.hasAttribute("data-adding-items")) return;
    event.preventDefault();
    event.returnValue = "";
  }
  if (window.jrcAutosave) window.jrcAutosave.guards.add(guard);
  window.addEventListener("beforeunload", warnLeave, {signal: lifetime.signal});

  picker?.addEventListener("change", () => {
    const files = [...picker.files];
    picker.value = "";
    addItems(files);
  });
  root.addEventListener("jrc-media:add", event => addItems(event.detail));
  imageFile?.addEventListener("change", () => {
    const file = imageFile.files[0];
    imageFile.value = "";
    const item = root.querySelector("[data-content-item-link][aria-current=page]")?.closest("[data-item]");
    if (file && item) change({action: "image", item: item.dataset.item, image: file});
  });
  root.addEventListener("submit", event => {
    if (root.hasAttribute("data-adding-items")) event.preventDefault();
  });

  root.addEventListener("click", async event => {
    const target = event.target.closest("button");
    if (!target) return;
    if (target === addButton) {
      picker.click();
      return;
    }
    if (busy) return;
    if (target.hasAttribute("data-image-pick")) {
      imageFile.click();
      return;
    }
    if (target.hasAttribute("data-image-version-trash")) {
      event.preventDefault();
      if (await window.jrcUI.confirm("Move this version to Trash?")) target.form.requestSubmit(target);
      return;
    }
    const item = target.closest("[data-item]");
    if (target.hasAttribute("data-item-rename") || target.hasAttribute("data-image-rename")) {
      const name = await window.jrcMedia.rename(root, target.dataset.name, item ? "Rename item" : "Rename version");
      if (name !== null) {
        const image = root.querySelector("[data-content-item-link][aria-current=page]")?.closest("[data-item]");
        change(item ? {action: "rename_item", item: item.dataset.item, name} :
          {action: "rename_version", item: image.dataset.item, version: target.dataset.version, name});
      }
    } else if (target.dataset.itemTrash) {
      if (await window.jrcUI.confirm("Move this item and its versions to Trash?")) {
        change({action: "trash", item: target.dataset.itemTrash});
      }
    } else if (item && target.hasAttribute("data-item-up") && item.previousElementSibling) {
      move(item, item.previousElementSibling);
    } else if (item && target.hasAttribute("data-item-down") && item.nextElementSibling) {
      move(item, item.nextElementSibling.nextElementSibling);
    }
  });

  // On touch the grip handles reorder; swiping elsewhere scrolls the strip.
  list?.addEventListener("pointerdown", event => {
    ignorePreviewClick = false;
    const grip = event.target.closest("[data-item-grip]");
    const handle = grip || (event.pointerType === "mouse" ? event.target.closest(".jrc-media-thumb") : null);
    const item = handle?.closest("[data-item]");
    if (!item?.querySelector("[data-item-grip]") || busy || !event.isPrimary || event.button !== 0) return;
    if (grip) event.preventDefault();
    handle.setPointerCapture(event.pointerId);
    pointer = {item, id: event.pointerId, x: event.clientX, target: null};
  });
  list?.addEventListener("click", event => {
    if (ignorePreviewClick && event.detail) event.preventDefault();
    ignorePreviewClick = false;
  }, {capture: true});
  list?.addEventListener("pointermove", event => {
    if (!pointer || pointer.id !== event.pointerId || (!ignorePreviewClick && Math.abs(pointer.x - event.clientX) < 6)) return;
    ignorePreviewClick = true;
    pointer.item.setAttribute("data-item-dragging", "");
    const bounds = list.getBoundingClientRect();
    if (event.clientX < bounds.left + 30) list.scrollLeft -= 14;
    if (event.clientX > bounds.right - 30) list.scrollLeft += 14;
    pointer.target?.removeAttribute("data-item-drop");
    const target = document.elementFromPoint(event.clientX, event.clientY)?.closest("[data-item]");
    pointer.target = target && target !== pointer.item && list.contains(target) ? target : null;
    if (pointer.target) pointer.target.setAttribute("data-item-drop", "");
  });
  function finishDrag(event) {
    if (!pointer || pointer.id !== event.pointerId) return;
    const {item, target} = pointer;
    pointer = null;
    item.removeAttribute("data-item-dragging");
    target?.removeAttribute("data-item-drop");
    if (event.type === "pointerup" && target) {
      const forward = !!(item.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING);
      move(item, forward ? target.nextElementSibling : target);
    }
  }
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) list?.addEventListener(type, finishDrag);

  document.addEventListener("jrc:panel-unload", event => {
    if (event.detail?.panel && !event.detail.panel.contains(root)) return;
    window.jrcAutosave?.guards.delete(guard);
    lifetime.abort();
  }, {signal: lifetime.signal});
})();
