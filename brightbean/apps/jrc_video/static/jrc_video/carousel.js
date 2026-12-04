(function () {
  "use strict";
  const root = document.querySelector("[data-carousel]");
  if (!root) return;
  const list = root.querySelector(".jrc-media-items");
  const uploadList = list || root.querySelector("[data-upload-list]");
  const picker = root.querySelector("[data-item-files]");
  const addButton = root.querySelector("[data-item-add]");
  const imageFile = root.querySelector("[data-image-file]");
  const box = root.querySelector("[data-carousel-error]");
  const lifetime = new AbortController();
  const waiting = [];
  let running = null;
  let draining = false;
  let selection;
  let busy = false;
  let pointer = null;
  let ignorePreviewClick = false;

  window.jrcMedia.bindMenus(root);
  const showError = message => window.jrcUI.message(box, window.jrcMedia.errorText(message), "error");
  const uploading = () => waiting.length > 0 || running !== null;
  const locked = () => busy || uploading() || root.jrcVideoBusy?.();

  async function save(url, data) {
    const response = await fetch(url, {
      method: "POST", body: data, credentials: "same-origin",
      headers: {"X-CSRFToken": root.dataset.csrf, Accept: "application/json"}
    });
    if (response.status === 204) return {};
    const result = response.headers.get("Content-Type")?.includes("application/json") ? await response.json() : null;
    if (!response.ok || response.redirected || !result) {
      throw new Error(result?.error || "The items could not be updated. Try again.");
    }
    return result;
  }

  async function change(url, data, selection, focus) {
    if (locked()) return false;
    busy = true;
    try {
      if (window.jrcAutosave && !(await window.jrcAutosave.canLeave())) return false;
      const result = await save(url, data);
      try {
        await window.jrcMedia.refreshContent(root, selection || result.url, {
          focus, push: data.get("action") === "copy_image", beforeSwap: () => !uploading(),
        });
      } catch (error) {
        showError(error.message);
      }
      window.jrcMedia.actionNotice(result, ["trash", "trash_version"].includes(data.get("action")));
      return true;
    } catch (error) {
      showError(error.message);
      return false;
    } finally {
      busy = false;
      drain();
    }
  }

  function itemAction(action, fields, selection, focus) {
    const data = new FormData();
    data.set("action", action);
    for (const [key, value] of Object.entries(fields)) {
      for (const entry of Array.isArray(value) ? value : [value]) data.append(key, entry);
    }
    return change(root.dataset.action, data, selection, focus);
  }

  async function move(item, before) {
    if (locked() || before === item || before === item.nextElementSibling) return;
    const previous = [...list.querySelectorAll("[data-item]")];
    list.insertBefore(item, before);
    const order = [...list.querySelectorAll("[data-item]")].map(row => row.dataset.item);
    const focus = '[data-item="' + CSS.escape(item.dataset.item) + '"] > a';
    if (!(await itemAction("reorder", {order}, window.jrcMedia.contentURL(root), focus))) {
      previous.forEach(row => list.insertBefore(row, list.querySelector("[data-upload-item]")));
      item.querySelector("a").focus();
    }
  }

  function uploadImage(job) {
    return new Promise((resolve, reject) => {
      const data = new FormData();
      data.set("action", "image");
      data.set("image", job.file);
      if (job.item) data.set("item", job.item);
      const xhr = new XMLHttpRequest();
      const signal = job.controller.signal;
      const cancel = () => xhr.abort();
      xhr.open("POST", root.dataset.action);
      xhr.setRequestHeader("X-CSRFToken", root.dataset.csrf);
      xhr.setRequestHeader("Accept", "application/json");
      xhr.responseType = "json";
      xhr.upload.onprogress = event => job.report("Uploading image…", event.lengthComputable ? 100 * event.loaded / event.total : null);
      xhr.upload.onload = () => job.commit("Saving image…");
      xhr.onload = () => {
        if (xhr.status === 201 && xhr.response?.item) {
          window.jrcTabs.invalidate();
          resolve(xhr.response);
        } else {
          reject(new Error(xhr.response?.error || "The image could not be uploaded."));
        }
      };
      xhr.onerror = () => reject(new Error("The connection was interrupted."));
      xhr.onabort = () => reject(signal.reason);
      xhr.onloadend = () => signal.removeEventListener("abort", cancel);
      signal.addEventListener("abort", cancel, {once: true});
      job.report("Uploading image…", 0);
      xhr.send(data);
    });
  }

  function addItems(files, {channel, item} = {}) {
    if (!files.length || !root.isConnected) return;
    for (const file of files) {
      const tile = document.createElement("li");
      tile.className = "jrc-media-item jrc-media-pending";
      tile.setAttribute("data-upload-item", "");
      const name = document.createElement("strong");
      name.textContent = file.name;
      const status = document.createElement("span");
      status.setAttribute("role", "status");
      const progress = document.createElement("progress");
      progress.className = "jrc-upload-progress";
      progress.max = 100;
      progress.setAttribute("aria-label", "Upload progress for " + file.name);
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "jrc-media-button";
      cancel.textContent = "Cancel";
      cancel.setAttribute("aria-label", "Cancel upload of " + file.name);
      const controller = new AbortController();
      const job = {
        file, channel, item, controller, tile,
        report(label, percent) {
          status.textContent = label;
          if (percent == null) progress.removeAttribute("value");
          else progress.value = percent;
        },
        commit(label) {
          cancel.disabled = true;
          job.committing = true;
          job.report(label, 100);
        }
      };
      cancel.addEventListener("click", () => {
        if (job === running) {
          cancel.disabled = true;
          job.report("Cancelling…", null);
          controller.abort();
        } else {
          waiting.splice(waiting.indexOf(job), 1);
          tile.remove();
          drain();
        }
      });
      job.report("Waiting", 0);
      tile.append(name, status, progress, cancel);
      uploadList.append(tile);
      waiting.push(job);
    }
    waiting[0]?.tile.scrollIntoView({block: "nearest", inline: "nearest"});
    drain();
  }

  async function drain() {
    if (draining || busy || root.jrcVideoBusy?.() || !root.isConnected || lifetime.signal.aborted) return;
    if (waiting.length && root.jrcVideoCanDrain?.() === false) return;
    draining = true;
    try {
      while (waiting.length && !lifetime.signal.aborted) {
        const job = waiting.shift();
        let settled;
        job.finished = new Promise(resolve => { settled = resolve; });
        running = job;
        try {
          const image = !job.channel && (/\.(jpe?g|png|webp)$/i.test(job.file.name) || /^image\/\w+$/i.test(job.file.type));
          const saved = image ? await uploadImage(job) : await root.jrcUploadQueuedVideo(job);
          if (saved) {
            selection = saved;
            if (root.isConnected) window.jrcUI.toast({
              title: job.file.name,
              body: saved.message || (image ? "Image uploaded." : "Upload finished. The video is being converted."),
              tone: "success",
            });
          }
        } catch (error) {
          if (error.upload) selection = error.upload;
          if (error.name !== "AbortError" && root.isConnected) {
            window.jrcUI.toast({title: job.file.name, body: window.jrcMedia.errorText(error.message), tone: "error"});
          }
        } finally {
          running = null;
          job.tile.remove();
          settled();
        }
      }
      if (selection && root.isConnected && !lifetime.signal.aborted) {
        const url = window.jrcMedia.contentURL(root, selection);
        if (await window.jrcMedia.refreshContent(root, url, {beforeSwap: () => !uploading()})) selection = null;
      }
    } catch (error) {
      showError(error.message);
      selection = null;
    } finally {
      draining = false;
      if (waiting.length) drain();
      else if (root.isConnected && !lifetime.signal.aborted) {
        root.dispatchEvent(new CustomEvent("jrc:media-idle", {bubbles: true}));
      }
    }
  }

  function cancelUploads() {
    waiting.splice(0).forEach(job => job.tile.remove());
    if (running && !running.committing) {
      running.controller.abort();
      return running.finished;
    }
  }

  async function guard() {
    if (!uploading()) return true;
    if (!(await window.jrcUI.confirm("Uploads are in progress. Leave this tab and stop the uploads?", {
      confirmLabel: "Continue",
    }))) return false;
    // Let the abort remove the server-side unfinished video before another tab can reopen this output.
    await cancelUploads();
    return true;
  }
  function warnLeave(event) {
    if (!uploading()) return;
    event.preventDefault();
    event.returnValue = "";
  }
  window.jrcAutosave?.guards.add(guard);
  window.addEventListener("beforeunload", warnLeave, {signal: lifetime.signal});

  picker?.addEventListener("change", () => {
    const files = [...picker.files];
    picker.value = "";
    addItems(files);
  });
  root.jrcQueueUploads = addItems;
  root.jrcHasQueuedUploads = uploading;
  root.jrcMediaBusy = () => draining || locked();
  root.addEventListener("jrc-video:idle", drain);
  imageFile?.addEventListener("change", () => {
    const file = imageFile.files[0];
    imageFile.value = "";
    if (file) addItems([file], {item: imageFile.dataset.contentItem});
  });
  root.addEventListener("submit", event => {
    const form = event.target;
    if (!form.matches("[data-content-action]")) return;
    event.preventDefault();
    const data = new FormData(form, event.submitter);
    const url = form.getAttribute("action");
    change(url, data, url === root.dataset.action ? undefined : window.jrcMedia.contentURL(root));
  });

  root.addEventListener("click", async event => {
    const target = event.target.closest("button");
    if (!target) return;
    if (target === addButton) {
      picker.click();
      return;
    }
    if (target.hasAttribute("data-image-pick")) {
      imageFile.click();
      return;
    }
    if (target.hasAttribute("data-image-version-trash")) {
      event.preventDefault();
      if (!locked() && await window.jrcUI.confirm("Move this version to Trash?")) target.form.requestSubmit(target);
      return;
    }
    if (locked()) return;
    const item = target.closest("[data-item]");
    if (target.hasAttribute("data-item-rename") || target.hasAttribute("data-image-rename")) {
      const name = await window.jrcMedia.rename(root, target.dataset.name, item ? "Rename item" : "Rename version");
      if (name !== null) {
        if (item) itemAction("rename_item", {item: item.dataset.item, name});
        else itemAction("rename_version", {version: target.dataset.version, name},
          window.jrcMedia.contentURL(root, {item: target.dataset.contentItem, version: target.dataset.version}));
      }
    } else if (target.dataset.itemTrash) {
      if (await window.jrcUI.confirm("Move this item and its versions to Trash?")) {
        itemAction("trash", {item: target.dataset.itemTrash});
      }
    } else if (item && target.hasAttribute("data-item-up") && item.previousElementSibling) {
      move(item, item.previousElementSibling);
    } else if (item && target.hasAttribute("data-item-down") && item.nextElementSibling?.matches("[data-item]")) {
      move(item, item.nextElementSibling.nextElementSibling);
    }
  });

  list?.addEventListener("pointerdown", event => {
    ignorePreviewClick = false;
    const item = event.target.closest("[data-item-sortable]");
    if (!item || locked() || !event.isPrimary || event.button !== 0 ||
        event.target.closest("summary, button, [popover]")) return;
    event.target.setPointerCapture(event.pointerId);
    pointer = {item, id: event.pointerId, x: event.clientX, marker: null, before: null};
  });
  list?.addEventListener("click", event => {
    if (ignorePreviewClick && event.detail) event.preventDefault();
    ignorePreviewClick = false;
  }, {capture: true});
  list?.addEventListener("pointermove", event => {
    if (!pointer || pointer.id !== event.pointerId || (!ignorePreviewClick && Math.abs(pointer.x - event.clientX) < 6)) return;
    ignorePreviewClick = true;
    pointer.item.setAttribute("data-item-dragging", "");
    pointer.marker?.removeAttribute("data-item-drop");
    pointer.marker = null;
    const bounds = list.getBoundingClientRect();
    if (event.clientY < bounds.top - 24 || event.clientY > bounds.bottom + 24) return;
    if (event.clientX < bounds.left + 30) list.scrollLeft -= 14;
    if (event.clientX > bounds.right - 30) list.scrollLeft += 14;
    const cards = [...list.querySelectorAll("[data-item]")];
    pointer.before = cards.find(card => {
      const rect = card.getBoundingClientRect();
      return event.clientX < rect.left + rect.width / 2;
    }) || null;
    if (pointer.before === pointer.item || pointer.before === pointer.item.nextElementSibling) return;
    pointer.marker = pointer.before || cards.at(-1);
    pointer.marker.setAttribute("data-item-drop", pointer.before ? "before" : "after");
  });
  function finishDrag(event) {
    if (!pointer || pointer.id !== event.pointerId) return;
    const {item, marker, before} = pointer;
    pointer = null;
    item.removeAttribute("data-item-dragging");
    marker?.removeAttribute("data-item-drop");
    if (event.type === "pointerup" && marker) move(item, before);
  }
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) list?.addEventListener(type, finishDrag);

  document.addEventListener("jrc:panel-unload", event => {
    if (event.detail?.panel && !event.detail.panel.contains(root)) return;
    cancelUploads();
    window.jrcAutosave?.guards.delete(guard);
    lifetime.abort();
  }, {signal: lifetime.signal});
})();
