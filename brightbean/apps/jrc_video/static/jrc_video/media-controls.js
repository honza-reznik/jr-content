(function () {
  "use strict";

  // Same wording as media_error() on the server: "Cannot be done: <reason>", the reason in lower case
  // unless it starts with an abbreviation such as "SRT".
  function errorText(message) {
    if (message.startsWith("Cannot be done:")) return message;
    var reason = /^[A-Z][a-z]/.test(message) ? message[0].toLowerCase() + message.slice(1) : message;
    return "Cannot be done: " + reason;
  }

  function bindDrop(root, handleDrop, {frames = [], enabled = () => true, prepare = () => {}, directTarget} = {}) {
    const overlay = root.querySelector("[data-media-overlay]");
    if (!overlay) return;
    const lifetime = new AbortController();
    const events = {capture: true, signal: lifetime.signal};
    const hasFiles = event => event.dataTransfer?.types.includes("Files");
    let timer;

    function reset() {
      clearTimeout(timer);
      if (overlay.matches(":popover-open")) overlay.hidePopover();
      overlay.querySelector("[data-dragging]")?.removeAttribute("data-dragging");
    }

    function activate(event, zone) {
      if (!hasFiles(event)) return;
      event.preventDefault();
      if (!enabled()) {
        event.dataTransfer.dropEffect = "none";
        return;
      }
      if (!overlay.matches(":popover-open")) {
        prepare();
        overlay.showPopover();
      }
      overlay.querySelector("[data-dragging]")?.removeAttribute("data-dragging");
      if (zone) zone.dataset.dragging = "1";
      event.dataTransfer.dropEffect = zone ? "copy" : "none";
      // Some cancelled system drags deliver no final event.
      clearTimeout(timer);
      timer = setTimeout(reset, 800);
    }

    function drop(event, zone) {
      if (!hasFiles(event)) return;
      event.preventDefault();
      const files = [...event.dataTransfer.files];
      const target = directTarget?.(event, files);
      reset();
      // A drop beside the fields reaches the handler without a kind, so it can say where to drop.
      if (enabled()) handleDrop(target ? target.dataset.mediaDrop : zone?.dataset.mediaDrop, files, target);
    }

    for (const type of ["dragenter", "dragover"]) {
      document.addEventListener(type, event => activate(event, event.target.closest("[data-media-drop]")), events);
    }

    for (const frame of frames) {
      // On a same-origin player the first drag event can arrive inside the frame.
      const bindFrame = () => {
        const frameDocument = frame.contentDocument;
        for (const type of ["dragenter", "dragover"]) {
          frameDocument?.addEventListener(type, event => activate(event), events);
        }
        frameDocument?.addEventListener("drop", event => {
          const rect = frame.getBoundingClientRect();
          const zone = document.elementFromPoint(rect.left + event.clientX, rect.top + event.clientY);
          drop(event, zone?.closest("[data-media-drop]"));
        }, events);
      };
      frame.addEventListener("load", bindFrame, events);
      bindFrame();
    }

    document.addEventListener("drop", event => drop(event, event.target.closest("[data-media-drop]")), events);
    document.addEventListener("dragleave", event => {
      if (!event.relatedTarget && (event.clientX <= 0 || event.clientY <= 0 ||
          event.clientX >= innerWidth || event.clientY >= innerHeight)) reset();
    }, events);
    window.addEventListener("dragend", reset, events);
    document.addEventListener("keydown", event => { if (event.key === "Escape") reset(); }, events);
    document.addEventListener("jrc:panel-unload", event => {
      if (event.detail?.panel && !event.detail.panel.contains(root)) return;
      reset();
      lifetime.abort();
    }, events);
  }

  function bindMenus(root) {
    function position(menu) {
      const rect = menu.previousElementSibling.getBoundingClientRect();
      if (rect.bottom <= 0 || rect.top >= innerHeight || rect.right <= 0 || rect.left >= innerWidth) {
        menu.hidePopover();
        return;
      }
      const left = Math.max(8, Math.min(rect.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 8));
      const top = rect.bottom + menu.offsetHeight <= innerHeight - 8
        ? rect.bottom + 4 : Math.max(8, rect.top - menu.offsetHeight - 4);
      menu.style.left = left + "px";
      menu.style.top = top + "px";
    }

    root.addEventListener("click", event => {
      const trigger = event.target.closest(".jrc-media-menu > summary");
      if (!trigger) return;
      const menu = trigger.nextElementSibling;
      event.preventDefault();
      if (menu.matches(":popover-open")) {
        menu.hidePopover();
        return;
      }
      trigger.parentElement.open = true;
      if (!menu.hasAttribute("popover")) {
        menu.setAttribute("popover", "auto");
        menu.addEventListener("toggle", () => {
          const open = menu.matches(":popover-open");
          trigger.setAttribute("aria-expanded", String(open));
          trigger.parentElement.open = open;
        });
      }
      menu.showPopover({source: trigger});
      trigger.setAttribute("aria-expanded", "true");
      position(menu);
      // Keyboard users land on the first visible action.
      [...menu.querySelectorAll("button, a[href], select, input:not([type=hidden])")]
        .find(control => !control.disabled && control.getClientRects().length)?.focus();
    });

    const openMenu = () => root.querySelector(".jrc-media-menu > :popover-open");
    const reposition = () => {
      const menu = openMenu();
      if (menu) position(menu);
    };
    const lifetime = new AbortController();
    window.addEventListener("resize", reposition, {signal: lifetime.signal});
    document.addEventListener("scroll", reposition, {capture: true, signal: lifetime.signal});
    document.addEventListener("jrc:panel-unload", event => {
      if (!event.detail?.panel || event.detail.panel.contains(root)) {
        openMenu()?.hidePopover();
        lifetime.abort();
      }
    }, {signal: lifetime.signal});
  }

  function rename(root, value, label) {
    const dialog = root.querySelector("[data-media-rename-dialog]");
    const field = dialog.querySelector("input");
    const title = dialog.querySelector("h2");
    const cancel = dialog.querySelector("[data-media-rename-cancel]");
    title.textContent = label;
    field.value = value || "";
    dialog.returnValue = "";
    dialog.showModal();
    field.select();
    return new Promise(resolve => {
      const close = () => dialog.close();
      cancel.addEventListener("click", close);
      dialog.addEventListener("close", () => {
        cancel.removeEventListener("click", close);
        resolve(dialog.returnValue === "save" ? field.value : null);
      }, {once: true});
    });
  }

  function contentURL(root, {item, version, output = root.dataset.selectedOutput} = {}) {
    const url = new URL(location.href);
    url.searchParams.set("tab", "content");
    url.searchParams.set("output", output);
    if (item) url.searchParams.set("item", item);
    else if (item === null || output !== root.dataset.selectedOutput) url.searchParams.delete("item");
    if (version) url.searchParams.set("version", version);
    else if (version === null || item !== undefined || output !== root.dataset.selectedOutput) url.searchParams.delete("version");
    url.hash = "";
    return url;
  }

  function refreshContent(root, url = contentURL(root), {beforeSwap, ...options} = {}) {
    if (!root.isConnected) return false;
    return window.jrcTabs.refresh(url, {
      ...options,
      beforeSwap: () => root.isConnected && (!beforeSwap || beforeSwap()),
    });
  }

  function actionNotice({message, notice, undo} = {}, trashed = false) {
    const page = location.pathname;
    const changedTrash = () => document.body.dispatchEvent(new CustomEvent("jrc:trash-changed", {
      bubbles: true, detail: {type: "media"},
    }));
    if (trashed) changedTrash();
    const actions = undo ? [window.jrcUI.trashUndo(undo, async title => {
      window.jrcUI.toast({title, tone: "success"});
      changedTrash();
      const current = document.querySelector("[data-carousel]");
      if (location.pathname === page && current && !current.jrcHasQueuedUploads?.() && !current.jrcVideoBusy?.()) {
        await refreshContent(current, undefined, {beforeSwap: () => !current.jrcHasQueuedUploads?.()});
      }
    })] : [];
    if (message) window.jrcUI.toast({title: message, tone: "success", actions});
    if (notice) window.jrcUI.toast({title: notice, tone: "info"});
  }

  window.jrcMedia = {bindDrop, bindMenus, rename, errorText, contentURL, refreshContent, actionNotice};
})();
