(function () {
  "use strict";
  const root = document.querySelector("[data-carousel]");
  if (!root) return;
  const list = root.querySelector(".jrc-media-items");
  const lifetime = new AbortController();
  let dragged = null;
  let busy = false;

  async function save(body) {
    if (busy) return false;
    busy = true;
    const data = new FormData();
    for (const [key, values] of Object.entries(body)) {
      for (const value of Array.isArray(values) ? values : [values]) data.append(key, value);
    }
    try {
      if (window.jrcAutosave && !(await window.jrcAutosave.canLeave())) return false;
      const response = await fetch(root.dataset.action, {
        method: "POST", body: data, credentials: "same-origin",
        headers: {"X-CSRFToken": root.dataset.csrf, Accept: "application/json"}
      });
      if (!response.ok || response.redirected || (body.action === "reorder" && response.status !== 204)) {
        const result = response.headers.get("Content-Type")?.includes("application/json") ? await response.json() : null;
        throw new Error(result?.error || "The items could not be updated. Reload and try again.");
      }
      if (body.action === "trash") {
        const result = await response.json();
        window.jrcUI.flash({title: result.message, tone: "success", trashUndo: result.undo});
      }
      // Stage, publishing and the Trash count can all change with these edits.
      const url = new URL(location.href);
      url.searchParams.set("output", root.dataset.selectedOutput);
      location.replace(url);
      return true;
    } catch (error) {
      window.jrcUI.message(root.querySelector("[data-carousel-error]"), error.message, "error");
      return false;
    } finally {
      busy = false;
    }
  }

  async function move(item, before) {
    if (busy) return;
    const previous = [...list.children];
    list.insertBefore(item, before);
    if (!(await save({action: "reorder", order: [...list.children].map(row => row.dataset.item)}))) {
      previous.forEach(row => list.append(row));
      item.querySelector("a").focus();
    }
  }

  root.addEventListener("click", async event => {
    const target = event.target.closest("button");
    if (!target) return;
    if (target.dataset.openVideo) {
      if (window.jrcAutosave && !(await window.jrcAutosave.canLeave())) return;
      target.closest("details").open = false;
      root.dispatchEvent(new CustomEvent("jrc-video:show", {detail: {key: target.dataset.openVideo}}));
      root.querySelector("[data-video-channel]:not(.hidden) [data-video-upload]")?.focus();
      return;
    }
    if (target.hasAttribute("data-image-version-trash")) {
      event.preventDefault();
      if (await window.jrcUI.confirm("Move this version to Trash?")) target.form.requestSubmit(target);
      return;
    }
    if (target.dataset.itemTrash) {
      if (await window.jrcUI.confirm("Move this item and its versions to Trash?")) {
        save({action: "trash", item: target.dataset.itemTrash});
      }
      return;
    }
    const item = target.closest("[data-item]");
    if (!item) return;
    if (target.hasAttribute("data-item-up") && item.previousElementSibling) move(item, item.previousElementSibling);
    if (target.hasAttribute("data-item-down") && item.nextElementSibling) move(item, item.nextElementSibling.nextElementSibling);
  });

  function closeMenus(except) {
    root.querySelectorAll(".jrc-media-menu[open]").forEach(menu => {
      if (menu !== except) menu.open = false;
    });
  }
  document.addEventListener("click", event => closeMenus(event.target.closest(".jrc-media-menu")), {signal: lifetime.signal});
  root.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      const menu = event.target.closest(".jrc-media-menu[open]");
      closeMenus();
      if (menu) menu.querySelector("summary").focus();
    }
    const item = event.target.closest("[data-item][draggable=true]");
    if (!item || !event.altKey) return;
    if (["ArrowLeft", "ArrowUp"].includes(event.key) && item.previousElementSibling) {
      event.preventDefault();
      move(item, item.previousElementSibling);
    }
    if (["ArrowRight", "ArrowDown"].includes(event.key) && item.nextElementSibling) {
      event.preventDefault();
      move(item, item.nextElementSibling.nextElementSibling);
    }
  });

  if (list) {
    list.addEventListener("dragstart", event => {
      dragged = event.target.closest("[data-item][draggable=true]");
      if (dragged) {
        closeMenus();
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", dragged.dataset.item);
      } else event.preventDefault();
    });
    list.addEventListener("dragover", event => { if (dragged) event.preventDefault(); });
    list.addEventListener("drop", event => {
      if (!dragged) return;
      event.preventDefault();
      const target = event.target.closest("[data-item]");
      if (target && target !== dragged) {
        const forward = !!(dragged.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING);
        move(dragged, forward ? target.nextElementSibling : target);
      }
      dragged = null;
    });
    list.addEventListener("dragend", () => { dragged = null; });
  }

  document.addEventListener("jrc:panel-unload", event => {
    if (!event.detail?.panel || event.detail.panel.contains(root)) lifetime.abort();
  }, {signal: lifetime.signal});
})();
