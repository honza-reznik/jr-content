// Karta Video: nahrání verze videa po částech přímo do úložiště (F5-B05).
// Statický soubor kvůli vynucené CSP. Prohlížeč nikdy nedostane token FreeFrame:
// serverové adresy vrací Brightbean a podepsané adresy částí jsou krátké (<= 15 min).
(function () {
  "use strict";
  var root = document.getElementById("jrc-video");
  if (!root) return;
  var dragRoot = root.closest("[data-content-drop-root]") || root;

  var PARALLEL = 3;
  var ATTEMPTS = 5;
  var POLL_MS = 4000;
  var csrf = root.dataset.csrf;
  var maxBytes = Number(root.dataset.maxBytes) || 0;
  var notice = root.querySelector("[data-video-notice]");
  var active = null; // upload in progress in this tab: { channel, version, aborted }
  var pollTimer = null;
  var stopped = false; // P2-B08: the panel was replaced by another tab
  var preparing = false;

  function show(el, on) { el.classList.toggle("hidden", !on); }
  function sleep(ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); }

  function setNotice(text) {
    window.jrcUI.message(notice, text, "success");
    notice.className = "mb-4 rounded-lg px-3 py-2 text-sm bg-emerald-50 text-emerald-800" + (text ? "" : " hidden");
  }

  function api(method, url, body) {
    var options = { method: method, credentials: "same-origin", headers: { "X-CSRFToken": csrf } };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    return fetch(url, options).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok || response.redirected) {
          var error = new Error(data.error || "The request failed.");
          error.status = response.status;
          throw error;
        }
        return data;
      });
    });
  }

  function versionUrl(id, action) {
    return root.dataset.statusUrl.replace(/status\/$/, "versions/") + id + "/" + action + "/";
  }

  // ----- rendering of the version list from the server feed -----

  // Last status seen per version, to tell the person when a conversion ends (P1-B26).
  var seenStatus = null;

  function announce(card, data) {
    data.versions.forEach(function (v) {
      var before = seenStatus && seenStatus[v.id];
      if (before !== "processing" && before !== "uploading") return;
      if (v.status === "ready") setNotice("v" + v.number + " is converted and ready to play.");
      else if (v.status === "failed") fail(card, "Conversion of v" + v.number + " failed. Please upload the video again.");
    });
  }

  var lastChannels = (function () {
    var el = document.getElementById("jrc-video-data");
    try { return el ? JSON.parse(el.textContent) : []; } catch (e) { return []; }
  })();

  function render(channels) {
    lastChannels = channels;
    var nextSeen = {};
    channels.forEach(function (data) {
      var card = root.querySelector('[data-video-channel="' + CSS.escape(data.key) + '"]');
      data.versions.forEach(function (v) { nextSeen[v.id] = v.status; });
      if (!card) return;
      announce(card, data);

    });
    seenStatus = nextSeen;
    // The player toolbar (video-tab.js) follows the same feed.
    root.dispatchEvent(new CustomEvent("jrc-video:channels", { detail: channels }));
  }

  function needsPolling() {
    return !!root.querySelector('[data-status="processing"], [data-status="uploading"]:not([data-mine="1"])') ||
      !!active;
  }

  // P1-B31: only the newest request may draw the list. A slower, older answer (for example a poll
  // sent before a refused version was removed) would otherwise bring the removed row back.
  var refreshSeq = 0;
  function refresh() {
    var mine = ++refreshSeq;
    return api("GET", root.dataset.statusUrl).then(function (data) {
      if (mine === refreshSeq) render(data.channels);
      return data;
    }).catch(function () { /* keep the last known state */ });
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    if (stopped) return;
    if (!needsPolling()) return;
    pollTimer = setTimeout(function () { refresh().then(schedulePoll); }, POLL_MS);
  }

  // ----- upload -----

  function cardOf(el) { return el.closest("[data-video-channel]"); }
  function errorBox(card) { return card.querySelector("[data-video-error]"); }

  function fail(card, message) {
    var box = errorBox(card); window.jrcUI.message(box, message, "error"); show(box, true);
  }

  function clearError(card) { show(errorBox(card), false); }

  // P1-B31: the whole state of the progress panel (visibility, label, bar, Discard) is set here
  // and nowhere else. Hiding it also clears the label, so no stale step such as "Checking the
  // video…" stays in the page (or in what a screen reader or a text extraction reads) after a
  // refusal or an interruption.
  function setProgress(card, label, fraction, discardable) {
    var panel = card.querySelector("[data-video-progress]");
    var visible = label !== null;
    var pct = visible ? Math.max(0, Math.min(100, Math.round(fraction * 100))) : 0;
    show(panel, visible);
    card.querySelector("[data-video-progress-label]").textContent = visible ? label : "";
    card.querySelector("[data-video-bar]").style.width = pct + "%";
    card.querySelector('[role="progressbar"]').setAttribute("aria-valuenow", String(pct));
    show(card.querySelector("[data-video-discard]"), visible && !!discardable);
  }

  function hideProgress(card) { setProgress(card, null, 0, false); }

  function putPart(url, blob, onBytes, state) {
    return new Promise(function (resolve, reject) {
      var xhr = new XMLHttpRequest();
      state.xhr.add(xhr);
      xhr.open("PUT", url);
      xhr.upload.onprogress = function (event) { onBytes(event.loaded); };
      xhr.onload = function () {
        state.xhr.delete(xhr);
        if (xhr.status >= 200 && xhr.status < 300) return resolve();
        var error = new Error("Storage answered " + xhr.status); error.storage = true; reject(error);
      };
      xhr.onerror = function () { state.xhr.delete(xhr); var e = new Error("Connection problem."); e.storage = true; reject(e); };
      xhr.onabort = function () { state.xhr.delete(xhr); reject(new Error("aborted")); };
      xhr.send(blob);
    });
  }

  async function sendPart(file, info, number, state, onBytes) {
    var start = (number - 1) * info.chunk_size;
    var blob = file.slice(start, Math.min(start + info.chunk_size, file.size));
    var lastError;
    for (var attempt = 0; attempt < ATTEMPTS; attempt++) {
      if (state.aborted) throw new Error("aborted");
      try {
        // A fresh signed address for every attempt: they are short-lived.
        var signed = await api("POST", versionUrl(info.version, "part"),
          { part: number, s3_key: info.s3_key, upload_id: info.upload_id });
        await putPart(signed.url, blob, onBytes, state);
        return;
      } catch (error) {
        lastError = error;
        onBytes(0);
        // Storage trouble (including an expired address) is retried with a new address; a refusal
        // from the application (permission, wrong upload) will not heal by retrying.
        if (!error.storage && error.status && error.status !== 502 && error.status !== 503) throw error;
        if (error.message === "aborted") throw error;
        await sleep(Math.min(8000, 800 * Math.pow(2, attempt)));
      }
    }
    throw lastError;
  }

  async function transfer(card, file, info) {
    var state = active;
    var total = Math.ceil(file.size / info.chunk_size);
    var held = new Set(info.held_parts);
    var pending = [];
    for (var n = 1; n <= total; n++) if (!held.has(n)) pending.push(n);
    var inFlight = {};
    var done = 0;
    function sizeOf(number) {
      return Math.min(info.chunk_size, file.size - (number - 1) * info.chunk_size);
    }
    var heldBytes = 0;
    held.forEach(function (number) { if (number >= 1 && number <= total) heldBytes += sizeOf(number); });
    function update() {
      var sent = heldBytes + done;
      Object.keys(inFlight).forEach(function (k) { sent += inFlight[k]; });
      var fraction = file.size ? sent / file.size : 1;
      setProgress(card, (held.size ? "Continuing " : "Uploading ") + file.name + " · " + Math.round(fraction * 100) + "%", fraction, true);
    }
    update();
    var cursor = 0;
    async function worker() {
      while (cursor < pending.length) {
        var number = pending[cursor++];
        await sendPart(file, info, number, state, function (loaded) { inFlight[number] = loaded; update(); });
        delete inFlight[number];
        done += sizeOf(number);
        update();
      }
    }
    var workers = [];
    for (var i = 0; i < Math.min(PARALLEL, pending.length); i++) workers.push(worker());
    await Promise.all(workers);
  }

  async function finish(card, info) {
    setProgress(card, "Checking the video…", 1, false);
    var lastError;
    for (var attempt = 0; attempt < 4; attempt++) {
      try {
        await api("POST", versionUrl(info.version, "complete"), { s3_key: info.s3_key, upload_id: info.upload_id });
        return;
      } catch (error) {
        lastError = error;
        if (error.status && error.status !== 503) throw error;
        await sleep(2000 * (attempt + 1));
      }
    }
    throw lastError;
  }

  function openVersion(version) {
    var channel = lastChannels.find(function (entry) {
      return entry.versions.some(function (row) { return row.id === version; });
    });
    if (!channel || !channel.key.startsWith("item:")) return;
    var url = new URL(location.href);
    url.searchParams.set("tab", "content");
    url.searchParams.set("output", channel.output_key);
    url.searchParams.set("item", channel.key.slice(5));
    url.searchParams.set("version", version);
    url.hash = "";
    location.assign(url);
  }

  async function run(card, file, info) {
    if (active) { fail(card, "Another upload is running in this tab."); return; }
    active = { channel: card.dataset.videoChannel, version: info.version, aborted: false, xhr: new Set(), info: info };
    window.addEventListener("beforeunload", warnLeave);
    try {
      await refresh(); // shows the new version; its own row has no buttons while this tab uploads it
      await transfer(card, file, info);
      await finish(card, info);
      hideProgress(card);
      setNotice("Upload finished. The video is being converted.");
      if (!(card.dataset.uploadKey || "").startsWith("item:")) {
        window.removeEventListener("beforeunload", warnLeave);
        await refresh();
        openVersion(info.version);
      }
    } catch (error) {
      if (active.aborted) { hideProgress(card); }
      else if (error.status === 422) {
        // The content was checked after the upload and refused; nothing to continue (P1-B26).
        hideProgress(card);
        fail(card, error.message);
      } else {
        hideProgress(card);
        fail(card, (error.status ? error.message : "The connection was interrupted.") +
          " Your progress is saved: choose “Continue upload” to send only what is missing.");
      }
    } finally {
      active = null;
      window.removeEventListener("beforeunload", warnLeave);
      await refresh();
      schedulePoll();
    }
  }

  function warnLeave(event) { event.preventDefault(); event.returnValue = ""; }

  function validate(card, file) {
    var extension = (file.name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
    var allowed = card.querySelector("[data-video-file]").accept.split(",");
    if (allowed.indexOf(extension) === -1) { fail(card, "Unsupported file type. Use " + allowed.join(", ") + "."); return false; }
    if (!file.size) { fail(card, "The file is empty."); return false; }
    if (maxBytes && file.size > maxBytes) { fail(card, "The file is larger than " + Math.floor(maxBytes / 1073741824) + " GB."); return false; }
    return true;
  }

  async function startNew(card, file) {
    clearError(card); setNotice("");
    if (active || preparing) { fail(card, "Another upload is running in this tab."); return; }
    if (!validate(card, file)) return;
    preparing = true;
    try {
      setProgress(card, "Preparing…", 0, false);
      var info = await api("POST", root.dataset.startUrl,
        { channel: card.dataset.uploadKey || card.dataset.videoChannel, filename: file.name, size: file.size, type: file.type });
      await run(card, file, info);
    } catch (error) {
      hideProgress(card); fail(card, error.message);
      await refresh();
    } finally {
      preparing = false;
    }
  }

  async function resumeExisting(card, versionId, file) {
    clearError(card); setNotice("");
    var row = card.querySelector('[data-version="' + CSS.escape(versionId) + '"]');
    if (!validate(card, file)) return;
    if (row && (row.dataset.name !== file.name || row.dataset.size !== String(file.size))) {
      fail(card, "Choose the same file as before: " + row.dataset.name + ".");
      return;
    }
    try {
      setProgress(card, "Checking what is already uploaded…", 0, false);
      var info = await api("GET", versionUrl(versionId, "resume"));
      if (info.size !== file.size) { hideProgress(card); fail(card, "Choose the same file as before."); return; }
      if (info.state === "assembled") {
        active = { channel: card.dataset.videoChannel, version: info.version, aborted: false, xhr: new Set(), info: info };
        try {
          await finish(card, info); hideProgress(card); setNotice("Upload finished. The video is being converted.");
          if (!(card.dataset.uploadKey || "").startsWith("item:")) {
            await refresh();
            openVersion(info.version);
          }
        }
        finally { active = null; await refresh(); schedulePoll(); }
        return;
      }
      await run(card, file, info);
    } catch (error) {
      hideProgress(card); fail(card, error.message); await refresh();
    }
  }

  async function discard(card, versionId) {
    clearError(card);
    try {
      var info = await api("GET", versionUrl(versionId, "resume"));
      await api("POST", versionUrl(versionId, "abort"), { s3_key: info.s3_key, upload_id: info.upload_id });
      setNotice("Upload discarded.");
    } catch (error) {
      fail(card, error.message);
    }
    await refresh();
  }

  // ----- P2-B15: use a version for another output -----

  var reuseDialog = root.querySelector("[data-video-reuse-dialog]");
  var reuseSource = null; // { card, version }

  function reuseError(text) {
    var box = reuseDialog.querySelector("[data-reuse-error]");
    box.textContent = text || "";
    box.hidden = !text;
  }

  function targetOption(c) {
    var label = document.createElement("label"); label.className = "reuse-option";
    var input = document.createElement("input"); input.type = "radio"; input.name = "target"; input.value = c.output_key || c.key;
    var text = document.createElement("span");
    var name = document.createElement("strong"); name.textContent = c.label;
    var hint = document.createElement("small");
    var numbers = c.versions.map(function (v) { return v.number; });
    hint.textContent = numbers.length
      ? "Has video up to v" + Math.max.apply(null, numbers) + " · gets it as a new version"
      : "No video yet · gets it as its first version";
    text.appendChild(name); text.appendChild(hint);
    label.appendChild(input); label.appendChild(text);
    return label;
  }

  function openReuse(card, versionId) {
    if (!reuseDialog) return;
    var source = lastChannels.filter(function (c) { return c.key === card.dataset.videoChannel; })[0];
    var version = source && source.versions.filter(function (v) { return v.id === versionId; })[0];
    if (!version) return;
    reuseSource = { card: card, version: version };
    reuseDialog.querySelector("[data-reuse-source]").textContent = "v" + version.number + " · " + source.label;
    var list = reuseDialog.querySelector("[data-reuse-targets]");
    list.textContent = "";
    var outputKeys = new Set();
    var targets = lastChannels.filter(function (c) {
      var key = c.output_key || c.key;
      if (key === (source.output_key || source.key) || outputKeys.has(key)) return false;
      outputKeys.add(key); return true;
    });
    targets.forEach(function (c) { list.appendChild(targetOption(c)); });
    if (targets.length === 1) list.querySelector("input").checked = true;
    reuseDialog.querySelectorAll('input[name="keep_comments"]').forEach(function (input) { input.checked = false; });
    reuseError("");
    var submit = reuseDialog.querySelector("[data-reuse-submit]");
    submit.disabled = false; submit.textContent = "Use video";
    reuseDialog.showModal();
  }

  function closeReuse() {
    if (reuseDialog && reuseDialog.open) reuseDialog.close();
    reuseSource = null;
  }

  async function submitReuse() {
    var form = reuseDialog.querySelector("[data-video-reuse-form]");
    var target = form.querySelector('input[name="target"]:checked');
    var keep = form.querySelector('input[name="keep_comments"]:checked');
    if (!target) { reuseError("Choose an output."); return; }
    if (!keep) { reuseError("Choose whether to keep the comments."); return; }
    var source = reuseSource;
    var submit = form.querySelector("[data-reuse-submit]");
    submit.disabled = true; submit.textContent = "Adding…"; reuseError("");
    try {
      var result = await api("POST", versionUrl(source.version.id, "duplicate"),
        { target: target.value, keep_comments: keep.value === "yes" });
      closeReuse();
      var copied = result.comments_copied;
      setNotice("v" + source.version.number + " is now v" + result.number + " of " + result.target_label + "." +
        (copied === null || copied === undefined ? "" : copied === 1 ? " 1 comment copied." : " " + copied + " comments copied.") +
        (result.review_notice ? " " + result.review_notice : ""));
      await refresh();
      window.jrcUI.flash({title: "Video added to " + result.target_label + ".", tone: "success"});
      openVersion(result.version);
    } catch (error) {
      reuseError(error.message);
      submit.disabled = false; submit.textContent = "Use video";
    }
  }

  if (reuseDialog) {
    reuseDialog.querySelector("[data-video-reuse-form]").addEventListener("submit", function (event) {
      event.preventDefault();
      submitReuse();
    });
    reuseDialog.addEventListener("click", function (event) {
      if (event.target === reuseDialog || (event.target.closest && event.target.closest("[data-reuse-cancel]"))) closeReuse();
    });
    reuseDialog.addEventListener("close", function () { reuseSource = null; });
  }

  // ----- events -----

  var resumeTarget = null;
  root.addEventListener("click", function (event) {
    var target = event.target.closest("button");
    if (!target || !root.contains(target)) return;
    var card = cardOf(target);
    if (target.hasAttribute("data-video-upload")) {
      resumeTarget = null; card.querySelector("[data-video-file]").click();
    } else if (target.hasAttribute("data-video-resume")) {
      resumeTarget = target.closest("[data-version]").dataset.version;
      card.querySelector("[data-video-file]").click();
    } else if (target.hasAttribute("data-video-reuse")) {
      openReuse(card, target.closest("[data-version]").dataset.version);
    } else if (target.hasAttribute("data-video-discard-row")) {
      discard(card, target.closest("[data-version]").dataset.version);
    } else if (target.hasAttribute("data-video-discard") && active) {
      var state = active, info = state.info;
      state.aborted = true;
      state.xhr.forEach(function (xhr) { xhr.abort(); });
      // The abort call waits for the running requests to stop, then removes the version.
      sleep(300).then(function () { return api("POST", versionUrl(info.version, "abort"), { s3_key: info.s3_key, upload_id: info.upload_id }); })
        .then(function () { setNotice("Upload discarded."); })
        .catch(function (error) { fail(card, error.message); })
        .then(refresh);
    }
  });

  // The tab owns the drag lifecycle; only the two explicit destinations accept
  // files. SRT can also be dropped directly into any expanded version's SRT box.
  var overlay = root.querySelector("[data-video-overlay]");
  var dragLifetime = new AbortController();
  var dragOptions = {capture: true, signal: dragLifetime.signal};
  var dragTimer;
  function fileDrag(event) {
    return event.dataTransfer && Array.from(event.dataTransfer.types).includes("Files");
  }
  function currentCard() {
    return root.querySelector('[data-video-channel]:not(.hidden)') ||
      root.querySelector('[data-video-channel="' + CSS.escape(root.dataset.addVideo) + '"]');
  }
  function resetDrag() {
    clearTimeout(dragTimer);
    dragRoot.classList.remove("jrc-media-dragging");
    if (overlay) overlay.hidden = true;
    root.querySelectorAll('[data-dragging="1"]').forEach(function (el) { delete el.dataset.dragging; });
  }
  function srtTarget(event) { return event.target.closest("[data-transcript]"); }
  function destination(event) { return srtTarget(event) || event.target.closest("[data-video-drop-kind], [data-video-drop]"); }
  function keepDragActive() {
    dragRoot.classList.add("jrc-media-dragging");
    // A file drag cancelled outside the window may deliver no final event.
    clearTimeout(dragTimer);
    dragTimer = setTimeout(resetDrag, 300);
  }
  function showOverlay(card) {
    var data = lastChannels.find(function (entry) { return entry.key === card.dataset.videoChannel; });
    if (!data) return;
    overlay.querySelector("[data-video-drop-label]").textContent =
      data.versions.length ? "Video → upload version" : "Video → add item";
    overlay.querySelector("[data-srt-drop-label]").textContent = card.dataset.selectedNumber
      ? "SRT → subtitles for v" + card.dataset.selectedNumber : "SRT → open a video version first";
    keepDragActive();
    overlay.hidden = false;
  }
  function handleDocumentDrag(event) {
    if (!fileDrag(event)) return;
    if (!dragRoot.contains(event.target)) { resetDrag(); return; }
    var card = currentCard();
    if (!card || card.dataset.canUpload !== "1") return;
    event.preventDefault();
    var target = destination(event);
    if (srtTarget(event) || target?.hasAttribute("data-video-drop")) {
      overlay.hidden = true;
      keepDragActive();
    } else showOverlay(card);
    root.querySelectorAll('[data-dragging="1"]').forEach(function (el) { delete el.dataset.dragging; });
    if (target) target.dataset.dragging = "1";
    event.dataTransfer.dropEffect = active || preparing || !target ? "none" : "copy";
  }
  if (overlay) {
    document.addEventListener("dragenter", handleDocumentDrag, dragOptions);
    document.addEventListener("dragover", handleDocumentDrag, dragOptions);
    document.addEventListener("dragleave", function (event) {
      // A null relatedTarget also occurs when crossing the iframe boundary.
      if (!event.relatedTarget && (event.clientX <= 0 || event.clientY <= 0 ||
          event.clientX >= innerWidth || event.clientY >= innerHeight)) resetDrag();
    }, dragOptions);

    // An OS drag can start directly on the FreeFrame viewport, before the parent
    // sees any dragenter. FreeFrame shares the public origin, so hand that first
    // event to the parent and let the overlay receive subsequent events.
    root.querySelectorAll("[data-video-frame]").forEach(function (frame) {
      frame.addEventListener("load", function () {
        var frameDocument = frame.contentDocument;
        if (!frameDocument) return;
        function startOverPlayer(event) {
          var card = currentCard();
          if (!fileDrag(event) || !card || card.dataset.canUpload !== "1") return;
          event.preventDefault();
          showOverlay(card);
        }
        frameDocument.addEventListener("dragenter", startOverPlayer, dragOptions);
        frameDocument.addEventListener("dragover", startOverPlayer, dragOptions);
      }, {signal: dragLifetime.signal});
    });
  }
  dragRoot.addEventListener("drop", function (event) {
    if (!fileDrag(event)) return;
    event.preventDefault();
    var card = currentCard(), target = destination(event);
    var files = event.dataTransfer && event.dataTransfer.files;
    resetDrag(); resumeTarget = null;
    if (!card || card.dataset.canUpload !== "1" || !files || !files.length) return;
    if (!target) { fail(card, "Drop the file into the Video or SRT field."); return; }
    if (files.length !== 1) { fail(card, "Drop one file at a time."); return; }
    var file = files[0], srt = /\.srt$/i.test(file.name);
    var kind = target.hasAttribute("data-transcript") ? "srt" : target.dataset.videoDropKind || "video";
    if (kind === "video" && srt) { fail(card, "This is an SRT file. Drop it into SRT to add subtitles; no video was uploaded."); return; }
    if (kind === "srt") {
      if (!srt) { fail(card, "This field accepts .srt subtitles. Drop videos into Video to upload a new version."); return; }
      var section = target.hasAttribute("data-transcript") ? target
        : card.querySelector('[data-version="' + CSS.escape(card.dataset.selectedVersion || "") + '"] [data-transcript]');
      if (!section) { fail(card, "Open a video version before adding its SRT subtitles."); return; }
      clearError(card);
      root.dispatchEvent(new CustomEvent("jrc-video:srt", { detail: { target: section, file: file } }));
    } else {
      if (card.classList.contains("hidden")) {
        root.dispatchEvent(new CustomEvent("jrc-video:show", {detail: {key: card.dataset.videoChannel}}));
      }
      startNew(card, file);
    }
  });
  document.addEventListener("keydown", function (event) { if (event.key === "Escape") resetDrag(); }, dragOptions);
  window.addEventListener("dragend", resetDrag);
  window.addEventListener("drop", resetDrag);

  root.addEventListener("change", function (event) {
    var input = event.target;
    if (!input.hasAttribute || !input.hasAttribute("data-video-file")) return;
    var file = input.files && input.files[0];
    var card = cardOf(input);
    var resumeId = resumeTarget; resumeTarget = null;
    input.value = "";
    if (!file) return;
    if (resumeId) resumeExisting(card, resumeId, file); else startNew(card, file);
  });

  // video-tab.js asks for a fresh feed after marking a final version.
  root.addEventListener("jrc-video:refresh", function () { refresh().then(schedulePoll); });

  // P2-B08: the detail switches tabs without a page load. Leaving the Video tab stops this panel's
  // polling; a running upload is only left after the person confirms (it can be continued later).
  var guard = async function () {
    return !active || await window.jrcUI.confirm("A video is uploading. Leave this tab and stop the upload? You can continue it later.");
  };
  if (window.jrcAutosave) window.jrcAutosave.guards.add(guard);
  document.addEventListener("jrc:panel-unload", function stop(event) {
    if (event.detail && event.detail.panel && !event.detail.panel.contains(root)) return;
    document.removeEventListener("jrc:panel-unload", stop);
    stopped = true;
    dragLifetime.abort();
    resetDrag();
    window.removeEventListener("dragend", resetDrag);
    window.removeEventListener("drop", resetDrag);
    clearTimeout(pollTimer);
    if (active) {
      active.aborted = true;
      active.xhr.forEach(function (request) { request.abort(); });
    }
    if (window.jrcAutosave) window.jrcAutosave.guards.delete(guard);
  });
  refresh().then(schedulePoll);
  schedulePoll();
})();
