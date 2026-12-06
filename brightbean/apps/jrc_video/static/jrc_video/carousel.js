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
  const uploads = window.jrcUploads;
  const target = uploads.target(root, root.dataset.selectedOutput, root.dataset.outputTitle, "content");
  const tiles = new Map();
  let selection;
  let busy = false;
  let pointer = null;
  let ignorePreviewClick = false;

  window.jrcMedia.bindMenus(root);
  const showError = message => window.jrcUI.message(box, window.jrcMedia.errorText(message), "error");
  const matches = job => job.post === target.post && job.output === target.output && job.tab === "content";
  const queued = () => uploads.matching(job => matches(job) && uploads.pending(job));
  const uploading = () => !!queued().length;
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
      refreshUploads();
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

  function addItems(files, {channel, item, version, direct} = {}) {
    if (!files.length || !root.isConnected) return;
    const destination = item || (channel?.startsWith("item:") ? channel.slice(5) : null);
    const link = destination ? uploads.target(root, target.output, target.label, target.tab, destination) : target;
    uploads.enqueue(files, link, file => {
      const image = !channel && (/\.(jpe?g|png|webp)$/i.test(file.name) || /^image\/\w+$/i.test(file.type));
      return {kind: image ? "image" : "video", item, channel: channel || "append:" + target.output, version, direct};
    });
  }

  let refreshing = false;
  async function refreshUploads() {
    if (busy || root.jrcVideoBusy?.() || uploading() || refreshing || !root.isConnected || lifetime.signal.aborted) return;
    if (selection) {
      const url = selection;
      selection = null;
      refreshing = true;
      try {
        await window.jrcMedia.refreshContent(root, url, {beforeSwap: () => !uploading() && !busy});
      } catch (error) {
        showError(error.message);
      } finally {
        refreshing = false;
      }
    }
    if (!lifetime.signal.aborted) root.dispatchEvent(new CustomEvent("jrc:media-idle", {bubbles: true}));
  }

  uploads.watch(() => {
    uploads.paint(uploadList, queued().filter(job => !job.direct), tiles);
  }, lifetime.signal);
  window.addEventListener("jrc:upload-settled", ({detail: job}) => {
    if (!matches(job)) return;
    if (job.error) {
      window.jrcUI.toast({title: job.name, body: window.jrcMedia.errorText(job.labelStatus), tone: "error"});
      const href = new URL(job.href, location.origin);
      selection = href.searchParams.has("version") ? href : window.jrcMedia.contentURL(root);
    } else if (job.url) {
      selection = job.url;
      window.jrcUI.toast({
        title: job.name,
        body: job.kind === "image" ? "Image uploaded." : "Upload finished. The video is being converted.",
        tone: "success",
      });
    }
    root.dispatchEvent(new CustomEvent("jrc-video:refresh"));
    refreshUploads();
  }, {signal: lifetime.signal});

  picker?.addEventListener("change", () => {
    const files = [...picker.files];
    picker.value = "";
    addItems(files);
  });
  root.jrcQueueUploads = addItems;
  root.jrcHasQueuedUploads = uploading;
  root.jrcMediaBusy = () => refreshing || locked();
  root.addEventListener("jrc-video:idle", refreshUploads);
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
    lifetime.abort();
  }, {signal: lifetime.signal});
})();
