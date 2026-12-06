(function () {
  "use strict";
  const panel = document.querySelector("[data-jrc-uploads]");
  if (!panel) return;

  const {user, workspace} = panel.dataset;
  const accessible = new Set(panel.dataset.workspaces.split(" "));
  if (workspace) accessible.add(workspace);
  const supported = window.indexedDB && navigator.locks && window.BroadcastChannel;
  const channel = supported && new BroadcastChannel("jrc-content-uploads:" + user);
  const jobs = new Map(), listeners = new Set();
  const maxAge = 2 * 24 * 60 * 60 * 1000;
  let database, lifetime = new AbortController(), active, working = false, wakeRequested = false, retryTimer;
  let staging = Promise.resolve(), stagingCount = 0, allowNavigationUntil = 0;

  function openDatabase() {
    return database ??= new Promise((resolve, reject) => {
      const request = indexedDB.open("jrc-content-uploads", 1);
      request.onupgradeneeded = () => {
        request.result.createObjectStore("jobs", {keyPath: "id"}).createIndex("user", "user");
        request.result.createObjectStore("files");
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  }

  async function storage(stores, mode, action) {
    const db = await openDatabase();
    const tx = db.transaction(stores, mode, {durability: "strict"});
    return new Promise((resolve, reject) => {
      let result;
      tx.oncomplete = () => resolve(result);
      tx.onabort = () => reject(tx.error);
      action(tx, value => { result = value; });
    });
  }

  function read(store, method, key) {
    return storage([store], "readonly", (tx, result) => {
      const source = tx.objectStore(store);
      const request = method === "getAll" ? source.index("user").getAll(key) : source.get(key);
      request.onsuccess = () => result(request.result);
    });
  }

  // Read before changing a job so a page reporting progress cannot overwrite a cancellation.
  function update(id, change) {
    return storage(["jobs", "files"], "readwrite", (tx, result) => {
      const store = tx.objectStore("jobs");
      const request = store.get(id);
      request.onsuccess = () => {
        const job = request.result;
        if (!job) return;
        const next = change(job);
        if (next) store.put(next);
        if (next?.doneAt) tx.objectStore("files").delete(id);
        result(next);
      };
    });
  }

  function remove(id) {
    return storage(["jobs", "files"], "readwrite", tx => {
      tx.objectStore("jobs").delete(id);
      tx.objectStore("files").delete(id);
    });
  }

  const pending = job => !job.doneAt;
  const unexpired = job => Date.now() - job.created < maxAge;
  const visible = job => accessible.has(job.workspace) && unexpired(job);
  const cancelable = job => pending(job) && !job.cancelRequested;
  const ordered = values => [...values].sort((a, b) => a.created - b.created || (a.position ?? 0) - (b.position ?? 0));
  const matching = predicate => ordered(jobs.values()).filter(job => visible(job) && predicate(job));
  const formatKey = job => job.post + ":" + job.output;

  function nextJob(queue, now) {
    // Finish an explicitly resumed server version before starting new files for its format.
    const resuming = new Set(queue.filter(job => job.version).map(formatKey));
    const blocked = new Set();
    return queue.find(job => {
      const key = formatKey(job);
      if (blocked.has(key) || (resuming.has(key) && !job.version)) return false;
      if (job.retryAt > now) { blocked.add(key); return false; }
      return true;
    });
  }

  function change(job, id = job.id) {
    const previous = jobs.get(id);
    if (job) jobs.set(id, job);
    else jobs.delete(id);
    if (job?.doneAt && previous && !previous.doneAt && visible(job)) {
      if (job.url && job.post === document.querySelector("[data-content-uploads]")?.dataset.uploadPost) {
        window.jrcTabs?.invalidate();
      }
      window.dispatchEvent(new CustomEvent("jrc:upload-settled", {detail: job}));
    }
    for (const listener of listeners) listener();
  }

  function publish(job, id = job.id) {
    change(job, id);
    channel.postMessage({job, id});
  }

  function watch(listener, signal) {
    listeners.add(listener);
    listener();
    signal?.addEventListener("abort", () => listeners.delete(listener), {once: true});
  }

  function target(root, output, label, tab, item) {
    const context = root.closest("[data-content-uploads]").dataset;
    const url = new URL(location.pathname, location.origin);
    url.searchParams.set("tab", tab);
    url.searchParams.set("output", output);
    if (item) url.searchParams.set("item", item);
    return {
      post: context.uploadPost, workspace: context.uploadWorkspace, endpoint: context.uploadEndpoint,
      content: context.uploadTitle, output, label, tab, href: url.pathname + url.search,
    };
  }

  function enqueue(files, target, fields) {
    if (!supported) {
      window.jrcUI.toast({title: "Background uploads are unavailable in this browser.", tone: "error"});
      return;
    }
    const created = performance.timeOrigin + performance.now();
    const entries = Array.from(files, (file, position) => ({
      ...target, ...fields(file), name: file.name, size: file.size, type: file.type,
      id: crypto.randomUUID(), user, created, position, labelStatus: "Waiting", percent: 0,
    }));
    stagingCount += 1;
    staging = staging.then(async () => {
      await storage(["jobs", "files"], "readwrite", tx => {
        for (const [index, job] of entries.entries()) {
          tx.objectStore("jobs").put(job);
          tx.objectStore("files").put(files[index], job.id);
        }
      });
      for (const job of entries) publish(job);
      wake();
    }).catch(() => {
      window.jrcUI.toast({
        title: "The files could not be saved for upload.",
        body: "Check the available storage in this browser and choose the files again.", tone: "error",
      });
    }).finally(() => { stagingCount -= 1; });
    return entries.map(job => job.id);
  }

  async function cancel(id) {
    const next = await update(id, job => {
      if (!cancelable(job)) return null;
      const state = {cancelRequested: true, retryAt: 0, labelStatus: "Cancelling…"};
      if (!job.started) Object.assign(state, {doneAt: Date.now(), labelStatus: "Cancelled"});
      return {...job, ...state};
    });
    if (!next) return;
    if (active?.id === id) active.controller.abort();
    publish(next);
    wake();
  }

  function requestError(status, data) {
    const error = new Error(data?.error || (status === 404 || status === 403 ?
      "You no longer have access to this upload." : "The upload could not be saved."));
    error.status = status;
    error.code = data?.code;
    return error;
  }

  function headers() {
    return {"X-CSRFToken": panel.dataset.csrf, "X-JRC-Upload-User": user, Accept: "application/json"};
  }

  async function request(url, data, signal) {
    const response = await fetch(url, {
      method: "POST", credentials: "same-origin", signal,
      headers: {...headers(), "Content-Type": "application/json"}, body: JSON.stringify(data),
    });
    const result = await response.json().catch(() => null);
    if (response.redirected) throw requestError(403);
    if (!response.ok || !result) throw requestError(response.ok ? 503 : response.status, result);
    return result;
  }

  function operation(job, name) {
    return job.endpoint.replace("00000000-0000-0000-0000-000000000000", job.id).replace(/operation\/$/, name + "/");
  }

  function sendImage(job, file, signal, report) {
    return new Promise((resolve, reject) => {
      signal.throwIfAborted();
      const xhr = new XMLHttpRequest();
      xhr.open("POST", operation(job, job.kind));
      for (const [key, value] of Object.entries(headers())) xhr.setRequestHeader(key, value);
      xhr.responseType = "json";
      xhr.upload.onprogress = event => report("Uploading…", event.lengthComputable ? 100 * event.loaded / event.total : null);
      xhr.upload.onload = () => report("Saving…", 100);
      xhr.onload = () => {
        if (xhr.status === 200 && xhr.response?.url) resolve(xhr.response);
        else reject(requestError(xhr.status, xhr.response));
      };
      xhr.onerror = () => reject(new Error("Connection interrupted."));
      xhr.onabort = () => reject(signal.reason);
      const abort = () => xhr.abort();
      xhr.onloadend = () => signal.removeEventListener("abort", abort);
      signal.addEventListener("abort", abort, {once: true});
      const data = new FormData();
      data.set("image", file);
      data.set("output", job.output);
      if (job.item) data.set("item", job.item);
      report("Uploading…", 0);
      xhr.send(data);
    });
  }

  async function settle(job, state) {
    const next = await update(job.id, current => ({...current, ...state, doneAt: Date.now()}));
    if (next) publish(next);
  }

  async function run(job, signal) {
    const controller = new AbortController();
    active = {id: job.id, controller};
    const transferSignal = AbortSignal.any([signal, controller.signal]);
    let lastReport = -Infinity;
    function report(labelStatus, percent) {
      if (signal.aborted || controller.signal.aborted) return;
      const current = jobs.get(job.id);
      if (current?.cancelRequested) return;
      const now = performance.now();
      if (now - lastReport < 120 && labelStatus === current?.labelStatus && percent !== 100) return;
      lastReport = now;
      publish({...job, labelStatus, percent});
    }
    const send = (name, data, requestSignal = signal) => request(operation(job, name), data, requestSignal);
    try {
      let result;
      if (job.cancelRequested) {
        // This also resolves a save that won the race with a cancellation after a page load.
        result = await send("cancel", {kind: job.kind});
      } else {
        const sending = await update(job.id, current => current.cancelRequested ? null : {...current, started: true});
        if (!sending) return;
        job = sending;
        const file = job.committing ? null : await read("files", "get", job.id);
        if (!file && !job.committing) throw requestError(410, {error: "Choose the file again to continue uploading."});
        if (job.kind !== "video") {
          result = await sendImage(job, file, transferSignal, report);
        } else {
          if (!job.committing) {
            report("Preparing…", 0);
            const info = await send("prepare", {
              channel: job.channel, version: job.version, filename: job.name, size: job.size, type: job.type,
            }, transferSignal);
            const location = new URL(job.href, window.location.origin);
            if (info.item) location.searchParams.set("item", info.item);
            location.searchParams.set("version", info.version);
            job.href = location.pathname + location.search;
            const updated = await update(job.id, current => ({...current, href: job.href}));
            if (!updated || updated.cancelRequested) return;
            publish({...updated, labelStatus: "Preparing…", percent: 0});
            if (info.state !== "assembled") {
              await window.jrcTransferVideo(file, info, transferSignal, report, request);
            }
            transferSignal.throwIfAborted();
            const checking = await update(job.id, current => current.cancelRequested ? null : {
              ...current, committing: true, labelStatus: "Checking the video…", percent: 100,
            });
            if (!checking) return;
            job = checking;
            publish(job);
          }
          result = await send("complete", {}, transferSignal);
        }
      }
      if (result?.url) {
        await settle(job, {labelStatus: "Success!", percent: 100, url: result.url, href: result.url});
      } else if (result?.error) {
        await settle(job, {labelStatus: result.error, error: true});
      } else if (job.cancelRequested && result?.discarded === true) {
        await settle(job, {
          labelStatus: job.cancelReason || "Cancelled", error: !!job.cancelReason,
        });
      } else {
        throw requestError(503);
      }
    } catch (error) {
      if (signal.aborted || controller.signal.aborted) return;
      const missingParts = error.code === "parts_incomplete";
      const busy = error.code === "channel_busy";
      if (job.cancelRequested || missingParts || busy || error.status === 429 || error.status >= 500 || !error.status) {
        let labelStatus = "Connection interrupted. Retrying…";
        if (job.cancelRequested) labelStatus = "Could not cancel yet. Retrying…";
        else if (missingParts) labelStatus = "Some parts are missing. Retrying…";
        else if (busy) labelStatus = "Waiting for the previous video…";
        const next = await update(job.id, current => current.cancelRequested && !job.cancelRequested ? null : {
          ...current, retryAt: Date.now() + 5000, committing: current.committing && !missingParts, labelStatus,
        });
        if (next) publish(next);
      } else if (job.kind === "video" && error.status !== 422) {
        // Release this format only after the server confirms what happened to the upload.
        const next = await update(job.id, current => current.cancelRequested ? null : {
          ...current, cancelRequested: true, cancelReason: error.message, retryAt: 0, labelStatus: "Cancelling…",
        });
        if (next) publish(next);
      } else {
        await settle(job, {labelStatus: error.message, error: true});
      }
    } finally {
      active = null;
    }
  }

  async function drain(signal) {
    while (!signal.aborted) {
      const all = ordered(await read("jobs", "getAll", user));
      const now = Date.now();
      for (const job of all) {
        if (now - job.created >= maxAge || (job.doneAt && now - job.doneAt >= (job.error ? 15000 : 5500))) {
          await remove(job.id);
          publish(null, job.id);
        }
      }
      // The current organization's sidebar only controls display. The upload
      // endpoint checks membership in the job's own workspace on every request.
      const queue = all.filter(job => unexpired(job) && pending(job));
      const job = nextJob(queue, now);
      if (!job) {
        const next = Math.min(...all.flatMap(entry => entry.doneAt
          ? [entry.doneAt + (entry.error ? 15000 : 5500)]
          : unexpired(entry) && entry.retryAt ? [entry.retryAt] : []).filter(time => time > now));
        if (Number.isFinite(next)) retryTimer = setTimeout(wake, next - now);
        return;
      }
      await run(job, signal);
    }
  }

  function wake() {
    if (!supported || lifetime.signal.aborted) return;
    if (working) { wakeRequested = true; return; }
    clearTimeout(retryTimer);
    working = true;
    const {signal} = lifetime;
    navigator.locks.request("jrc-content-upload:" + user, {signal}, () => drain(signal))
      .catch(error => { if (!signal.aborted) console.error("Upload queue unavailable", error); })
      .finally(() => {
        working = false;
        if (wakeRequested || (signal.aborted && !lifetime.signal.aborted)) {
          wakeRequested = false;
          wake();
        }
      });
  }

  async function restore() {
    try {
      for (const job of await read("jobs", "getAll", user)) {
        if (!jobs.has(job.id)) change(job);
      }
      wake();
    } catch (error) {
      console.error("Upload queue unavailable", error);
    }
  }

  function paint(list, shown, rows, links = false) {
    for (const [id, row] of rows) {
      if (shown.some(job => job.id === id)) continue;
      row.element.remove();
      rows.delete(id);
    }
    for (const job of shown) {
      let row = rows.get(job.id);
      if (!row) {
        const element = document.createElement("li");
        if (links) element.className = "jrc-uploads-row";
        else {
          element.className = "jrc-media-item jrc-media-pending";
          element.setAttribute("data-upload-item", "");
        }
        const name = document.createElement(links ? "a" : "strong");
        name.textContent = job.name;
        const detail = document.createElement("small");
        detail.textContent = links ? job.content + " · " + job.label : "";
        detail.hidden = !links;
        const status = document.createElement("span");
        status.setAttribute("role", "status");
        const progress = document.createElement("progress");
        progress.className = "jrc-upload-progress";
        progress.max = 100;
        progress.setAttribute("aria-label", "Upload progress for " + job.name);
        const button = document.createElement("button");
        button.type = "button";
        button.className = "jrc-upload-cancel";
        button.textContent = "Cancel";
        button.setAttribute("aria-label", "Cancel upload of " + job.name);
        button.addEventListener("click", () => cancel(job.id));
        element.append(name, detail, status, progress, button);
        list.append(element);
        row = {element, name, status, progress, button};
        rows.set(job.id, row);
      }
      if (links) row.name.href = job.href;
      if (row.status.textContent !== job.labelStatus) row.status.textContent = job.labelStatus;
      if (job.percent == null) row.progress.removeAttribute("value");
      else row.progress.value = job.percent;
      row.progress.hidden = !!job.doneAt;
      row.button.hidden = !!job.doneAt;
      row.button.disabled = !cancelable(job);
    }
  }

  const list = panel.querySelector("ol"), rows = new Map();
  watch(() => {
    const shown = matching(job => !workspace || workspace === job.workspace);
    panel.hidden = !shown.length;
    panel.querySelector("[data-upload-count]").textContent = shown.length ? " (" + shown.length + ")" : "";
    paint(list, shown, rows, true);
  });
  window.jrcUploads = {target, enqueue, matching, pending, cancelable, cancel, paint, watch};

  if (!supported) return;
  channel.onmessage = ({data: {job, id}}) => {
    change(job, id);
    if (job?.cancelRequested && active?.id === id) active.controller.abort();
    if (job?.labelStatus === "Waiting" || job?.cancelRequested) wake();
  };
  window.addEventListener("online", wake);
  window.addEventListener("pagehide", () => lifetime.abort());
  window.addEventListener("pageshow", event => {
    if (event.persisted) {
      lifetime = new AbortController();
      jobs.clear();
      restore();
    }
  });

  // App links hand the durable queue to the next page. Keep the existing browser warning
  // for closing/reloading the tab or leaving the app, and while a file is being copied.
  function internal(url) {
    const target = new URL(url, location.href);
    const app = panel.dataset.boardPath.replace(/board\/$/, "");
    return target.origin === location.origin && target.pathname.startsWith(app);
  }
  window.navigation?.addEventListener("navigate", event => {
    if (event.destination.sameDocument) return;
    allowNavigationUntil = event.navigationType !== "reload" && internal(event.destination.url) ? Date.now() + 1000 : 0;
  });
  document.addEventListener("click", event => {
    const link = event.target.closest("a[href]");
    if (!link || event.defaultPrevented || event.button || event.metaKey || event.ctrlKey ||
        event.altKey || event.shiftKey || link.target || link.hasAttribute("download") || !internal(link.href)) return;
    if (panel.contains(link) && window.jrcTabs && link.pathname === location.pathname) {
      event.preventDefault();
      window.jrcTabs.show(link.href, {push: true, focus: true});
      return;
    }
    if (stagingCount) {
      event.preventDefault();
      staging.then(() => location.assign(link.href));
    }
    allowNavigationUntil = Date.now() + 1000;
  });
  window.addEventListener("beforeunload", event => {
    const hasUploads = [...jobs.values()].some(job => unexpired(job) && pending(job));
    if (!stagingCount && (Date.now() < allowNavigationUntil || !hasUploads)) return;
    event.preventDefault();
    event.returnValue = "";
  });
  restore();
})();
