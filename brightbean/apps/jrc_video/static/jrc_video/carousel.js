(function () {
  "use strict";
  const roots = document.querySelectorAll("[data-carousel]");
  for (const root of roots) {
    let dragged = null, busy = false;
    const list = root.querySelector("ol");
    const error = root.querySelector("[data-carousel-error]");
    async function save(body) {
      if (busy) return false;
      busy = true;
      error.textContent = "";
      const data = new FormData();
      Object.entries(body).forEach(([key, values]) => (Array.isArray(values) ? values : [values]).forEach(value => data.append(key, value)));
      try {
        if (window.jrcAutosave && !(await window.jrcAutosave.canLeave())) return false;
        const headers = {"X-CSRFToken": root.dataset.csrf};
        headers.Accept = "application/json";
        const response = await fetch(root.dataset.action, {method: "POST", body: data, credentials: "same-origin", headers});
        if (!response.ok || (body.action === "reorder" && response.status !== 204)) {
          const details = response.headers.get("Content-Type")?.includes("application/json") ? await response.json() : null;
          throw new Error(details?.error || "The items could not be updated. Reload and try again.");
        }
        if (body.action === "trash") {
          const result = await response.json();
          window.jrcUI.flash({ title: result.message, tone: "success", trashUndo: result.undo });
        }
        // Rebuild item labels, players, upload targets and the detail's stage together.
        location.reload();
        return true;
      } catch (failure) { window.jrcUI.message(error, failure.message, "error"); return false; }
      finally { busy = false; }
    }
    async function move(item, before) {
      if (busy) return;
      const previous = [...list.children];
      list.insertBefore(item, before);
      if (!(await save({action: "reorder", order: [...list.querySelectorAll("[data-item]")].map(el => el.dataset.item)}))) previous.forEach(el => list.append(el));
      item.focus();
    }
    root.addEventListener("click", async event => {
      const target = event.target.closest("button");
      if (!target) return;
      if (target.dataset.openVideo) {
        document.getElementById("jrc-video").dispatchEvent(new CustomEvent("jrc-video:show", {detail: {key: target.dataset.openVideo}}));
        document.getElementById("jrc-video").scrollIntoView({block: "start", behavior: "smooth"});
      }
      const item = target.closest("[data-item]");
      if (!item) return;
      if (target.hasAttribute("data-item-up") && item.previousElementSibling) move(item, item.previousElementSibling);
      if (target.hasAttribute("data-item-down") && item.nextElementSibling) move(item, item.nextElementSibling.nextElementSibling);
      if (target.hasAttribute("data-item-trash") && await window.jrcUI.confirm("Move this item and its versions to Trash?")) save({action: "trash", item: item.dataset.item});
    });
    root.addEventListener("keydown", event => {
      const item = event.target.closest("[draggable=true]");
      if (!item || !event.altKey || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
      event.preventDefault();
      if (["ArrowLeft", "ArrowUp"].includes(event.key) && item.previousElementSibling) move(item, item.previousElementSibling);
      if (["ArrowRight", "ArrowDown"].includes(event.key) && item.nextElementSibling) move(item, item.nextElementSibling.nextElementSibling);
    });
    root.addEventListener("dragstart", event => { dragged = event.target.closest("[draggable=true]"); if (dragged) {event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", dragged.dataset.item);} });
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
    root.addEventListener("dragend", () => { dragged = null; });
  }
})();
