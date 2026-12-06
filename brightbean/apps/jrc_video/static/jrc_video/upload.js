// Karta Video: nahrání verze videa po částech přímo do úložiště (F5-B05).
// Statický soubor kvůli vynucené CSP. Prohlížeč nikdy nedostane token FreeFrame:
// serverové adresy vrací Brightbean a podepsané adresy částí jsou krátké (<= 15 min).
(function () {
  "use strict";
  var root = document.getElementById("jrc-video");
  if (!root) return;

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
  var pendingDiscard = null;

  function show(el, on) { el.classList.toggle("hidden", !on); }
  function sleep(ms, signal) {
    return new Promise(function (resolve, reject) {
      signal?.throwIfAborted();
      const timer = setTimeout(() => {
        signal?.removeEventListener("abort", cancel);
        resolve();
      }, ms);
      function cancel() {
        clearTimeout(timer);
        reject(signal.reason);
      }
      signal?.addEventListener("abort", cancel, {once: true});
    });
  }

  function setNotice(text) {
    window.jrcUI.message(notice, text, "success");
    notice.className = "mb-4 rounded-lg px-3 py-2 text-sm bg-emerald-50 text-emerald-800" + (text ? "" : " hidden");
  }

  function api(method, url, body, signal) {
    var options = { method: method, credentials: "same-origin", headers: { "X-CSRFToken": csrf } };
    if (signal) options.signal = signal;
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
    return lastChannels.some(function (c) {
      return c.output_key === root.dataset.selectedOutput && c.versions.some(function (v) { return v.status === "processing"; });
    }) || !!root.querySelector('[data-status="processing"], [data-status="uploading"]:not([data-mine="1"])') ||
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
    var box = errorBox(card); window.jrcUI.message(box, window.jrcMedia.errorText(message), "error"); show(box, true);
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
    card.querySelector("[data-video-bar]").value = pct;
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
      if (state.aborted || state.halted) throw new DOMException("Upload stopped", "AbortError");
      try {
        // A fresh signed address for every attempt: they are short-lived.
        var signed = await api("POST", versionUrl(info.version, "part"),
          { part: number, s3_key: info.s3_key, upload_id: info.upload_id }, state.signal);
        if (state.aborted || state.halted) throw new DOMException("Upload stopped", "AbortError");
        await putPart(signed.url, blob, onBytes, state);
        return;
      } catch (error) {
        lastError = error;
        onBytes(0);
        // Storage trouble (including an expired address) is retried with a new address; a refusal
        // from the application (permission, wrong upload) will not heal by retrying.
        if (!error.storage && error.status && error.status !== 502 && error.status !== 503) throw error;
        if (state.aborted || state.halted || error.name === "AbortError" || error.message === "aborted") throw error;
        await sleep(Math.min(8000, 800 * Math.pow(2, attempt)), state.signal);
      }
    }
    throw lastError;
  }

  async function transfer(file, info, state, report) {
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
      if (!state.aborted && !state.halted) {
        report((held.size ? "Continuing " : "Uploading ") + file.name + " · " + Math.round(fraction * 100) + "%", fraction);
      }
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
    var failure;
    for (var i = 0; i < Math.min(PARALLEL, pending.length); i++) {
      workers.push(worker().catch(error => {
        if (failure) return;
        failure = error;
        state.halted = true;
        state.xhr.forEach(xhr => xhr.abort());
      }));
    }
    await Promise.all(workers);
    if (failure) throw failure;
  }

  async function finish(info) {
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
    var url = window.jrcMedia.contentURL(root, {output: channel.output_key, item: channel.key.slice(5), version});
    return window.jrcMedia.refreshContent(root, url, {push: true, beforeSwap: () => !root.jrcHasQueuedUploads?.()});
  }

  async function run(card, file, info) {
    if (active) { fail(card, "Another upload is running in this tab."); return; }
    var controller = new AbortController();
    var state = active = {
      channel: card.dataset.videoChannel, version: info.version, aborted: false, xhr: new Set(),
      controller, signal: controller.signal,
    };
    window.addEventListener("beforeunload", warnLeave);
    try {
      await refresh(); // shows the new version; its own row has no buttons while this tab uploads it
      await transfer(file, info, state, (label, fraction) => setProgress(card, label, fraction, true));
      if (state.aborted) return;
      setProgress(card, "Checking the video…", 1, false);
      await finish(info);
      hideProgress(card);
      setNotice("Upload finished. The video is being converted.");
      if (!root.jrcHasQueuedUploads?.() && !(card.dataset.uploadKey || "").startsWith("item:")) {
        window.removeEventListener("beforeunload", warnLeave);
        await refresh();
        await openVersion(info.version);
      }
      return {item: info.item, version: info.version};
    } catch (error) {
      if (state.aborted) {
        if (!state.discard) hideProgress(card);
      }
      else if (error.status === 422) {
        // The content was checked after the upload and refused; nothing to continue (P1-B26).
        hideProgress(card);
        fail(card, error.message);
      } else {
        hideProgress(card);
        var message = (error.status ? error.message : "The connection was interrupted.") +
          " Your progress is saved: choose “Continue upload” to send only what is missing.";
        fail(card, message);
      }
    } finally {
      if (state.discard) {
        try {
          await discardVersion(info);
          hideProgress(card);
        } catch (error) {
          pendingDiscard = info;
          fail(card, error.message);
          setProgress(card, "Try discarding the upload again.", 0, true);
        }
      }
      active = null;
      window.removeEventListener("beforeunload", warnLeave);
      await refresh();
      schedulePoll();
    }
  }

  function warnLeave(event) { event.preventDefault(); event.returnValue = ""; }

  function validate(card, file, reject = message => fail(card, message)) {
    var extension = (file.name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
    var allowed = card.querySelector("[data-video-file]").accept.split(",");
    if (allowed.indexOf(extension) === -1) { reject("Unsupported file type. Use " + allowed.join(", ") + "."); return false; }
    if (!file.size) { reject("The file is empty."); return false; }
    if (maxBytes && file.size > maxBytes) { reject("The file is larger than " + Math.floor(maxBytes / 1073741824) + " GB."); return false; }
    return true;
  }

  function startRequest(file, channel) {
    return api("POST", root.dataset.startUrl, {channel, filename: file.name, size: file.size, type: file.type});
  }

  function readyForNextUpload() {
    preparing = false;
    root.dispatchEvent(new CustomEvent("jrc-video:idle"));
  }

  async function startNew(card, file) {
    clearError(card); setNotice("");
    if (active || preparing) { fail(card, "Another upload is running in this tab."); return; }
    if (!validate(card, file)) return;
    preparing = true;
    try {
      setProgress(card, "Preparing…", 0, false);
      var info = await startRequest(file, card.dataset.uploadKey || card.dataset.videoChannel);
      if (!stopped) return await run(card, file, info);
    } catch (error) {
      hideProgress(card);
      await refresh();
      fail(card, error.message);
    } finally {
      readyForNextUpload();
    }
  }

  async function resumeExisting(card, versionId, file) {
    if (preparing || active) return;
    clearError(card); setNotice("");
    var row = card.querySelector('[data-video-versions] > [data-version="' + CSS.escape(versionId) + '"]');
    if (!validate(card, file)) return;
    if (row && (row.dataset.name !== file.name || row.dataset.size !== String(file.size))) {
      fail(card, "Choose the same file as before: " + row.dataset.name + ".");
      return;
    }
    preparing = true;
    try {
      setProgress(card, "Checking what is already uploaded…", 0, false);
      var info = await api("GET", versionUrl(versionId, "resume"));
      if (stopped) return;
      if (info.size !== file.size) { hideProgress(card); fail(card, "Choose the same file as before."); return; }
      if (info.state === "assembled") {
        active = { channel: card.dataset.videoChannel, version: info.version, aborted: false, xhr: new Set() };
        try {
          setProgress(card, "Checking the video…", 1, false);
          await finish(info); hideProgress(card); setNotice("Upload finished. The video is being converted.");
          if (!root.jrcHasQueuedUploads?.() && !(card.dataset.uploadKey || "").startsWith("item:")) {
            await refresh();
            await openVersion(info.version);
          }
        }
        finally { active = null; await refresh(); schedulePoll(); }
        return;
      }
      await run(card, file, info);
    } catch (error) {
      hideProgress(card); fail(card, error.message); await refresh();
    } finally {
      readyForNextUpload();
    }
  }

  async function discardVersion(info) {
    var result;
    try {
      result = await api("POST", versionUrl(info.version, "abort"), { s3_key: info.s3_key, upload_id: info.upload_id });
    } catch (error) {
      if (error.status !== 404 && error.status !== 409) throw error;
      // The response to a previous discard may have been lost, or completion may have won the race.
      var data = await refresh();
      if (!data) throw error;
      var version = data.channels.flatMap(channel => channel.versions).find(row => row.id === info.version);
      result = {discarded: !version, status: version?.status};
    }
    if (result.discarded) setNotice("Upload discarded.");
    else if (result.status && result.status !== "uploading") setNotice("The video upload already finished.");
    else throw new Error("The video is still waiting for upload. Try discarding it again.");
    return result;
  }

  async function discard(card, versionId, retry) {
    if (active || preparing) return;
    preparing = true;
    clearError(card);
    try {
      var info = retry || await api("GET", versionUrl(versionId, "resume"));
      var result = await discardVersion(info);
      if (retry) {
        pendingDiscard = null;
        hideProgress(card);
      }
      var data = await refresh();
      if (result.discarded && card.dataset.videoChannel.startsWith("item:") &&
          data && !data.channels.some(channel => channel.key === card.dataset.videoChannel) &&
          !root.jrcHasQueuedUploads?.()) {
        // Discarding the first upload removed the item itself.
        window.jrcUI.toast({title: "Upload discarded.", tone: "success"});
        await window.jrcMedia.refreshContent(root, window.jrcMedia.contentURL(root, {item: null}), {
          beforeSwap: () => !root.jrcHasQueuedUploads?.(),
        });
      }
    } catch (error) {
      fail(card, error.message);
      await refresh();
    } finally {
      readyForNextUpload();
    }
  }

  // ----- P2-B15: use a version for another output -----

  var reuseDialog = root.querySelector("[data-video-reuse-dialog]");
  var reuseSource = null; // { card, version }

  function reuseError(text) {
    var box = reuseDialog.querySelector("[data-reuse-error]");
    box.textContent = text ? window.jrcMedia.errorText(text) : "";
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
    reuseDialog.querySelector("[data-reuse-source]").textContent = (version.name || "v" + version.number) + " · " + source.label;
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
      var message = "v" + source.version.number + " is now v" + result.number + " of " + result.target_label + "." +
        (copied === null || copied === undefined ? "" : copied === 1 ? " 1 comment copied." : " " + copied + " comments copied.") +
        (result.review_notice ? " " + result.review_notice : "");
      await refresh();
      window.jrcUI.toast({title: message, tone: "success"});
      await openVersion(result.version);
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
    if (root.jrcHasQueuedUploads?.() && !target.hasAttribute("data-video-upload") &&
        !target.hasAttribute("data-video-discard")) return;
    if (target.hasAttribute("data-video-upload")) {
      resumeTarget = null; card.querySelector("[data-video-file]").click();
    } else if (target.hasAttribute("data-video-resume")) {
      if (pendingDiscard) return;
      resumeTarget = target.closest("[data-version]").dataset.version;
      card.querySelector("[data-video-file]").click();
    } else if (target.hasAttribute("data-video-reuse")) {
      openReuse(card, target.closest("[data-version]").dataset.version);
    } else if (target.hasAttribute("data-video-discard-row")) {
      var versionId = target.closest("[data-version]").dataset.version;
      discard(card, versionId, pendingDiscard?.version === versionId ? pendingDiscard : undefined);
    } else if (target.hasAttribute("data-video-discard") && !target.classList.contains("hidden")) {
      if (active?.controller) {
        active.discard = active.aborted = true;
        setProgress(card, "Cancelling…", 0, false);
        active.controller.abort();
        active.xhr.forEach(function (xhr) { xhr.abort(); });
      } else if (pendingDiscard) {
        discard(card, pendingDiscard.version, pendingDiscard);
      }
    }
  });

  function newVideoCard() {
    return root.querySelector('[data-video-channel="' + CSS.escape(root.dataset.addVideo) + '"]');
  }

  function currentCard() {
    return root.querySelector('[data-video-channel]:not(.hidden)') || newVideoCard();
  }

  root.jrcVideoBusy = () => preparing || !!active;
  root.jrcVideoCanDrain = () => pendingDiscard === null;
  root.jrcUploadQueuedVideo = async function (job) {
    var card = job.channel ? currentCard() : newVideoCard();
    if (!card) throw new Error("Video upload is unavailable for this format.");
    var {file, channel, controller} = job;
    var signal = controller.signal;
    var state = {aborted: false, xhr: new Set(), signal};
    var info;
    var cancel = () => {
      state.aborted = true;
      state.xhr.forEach(xhr => xhr.abort());
    };
    validate(card, file, message => { throw new Error(message); });
    signal.addEventListener("abort", cancel, {once: true});
    try {
      signal.throwIfAborted();
      job.report("Preparing…", 0);
      info = await startRequest(file, channel || "append:" + root.dataset.selectedOutput);
      signal.throwIfAborted();
      await transfer(file, info, state, (label, fraction) => job.report(label, fraction * 100));
      signal.throwIfAborted();
      job.commit("Checking the video…");
      await finish(info);
      return {item: info.item, version: info.version};
    } catch (error) {
      if (!info || error.status === 422) throw error;
      var selection = {item: info.item, version: info.version};
      if (state.aborted) {
        try {
          var result = await api("POST", versionUrl(info.version, "abort"), {s3_key: info.s3_key, upload_id: info.upload_id});
          if (result.discarded) return;
          if (result.status !== "uploading") return {...selection, message: "The video upload already finished."};
          throw new Error("The video is still waiting for upload.");
        } catch (discardError) {
          error = new Error("Could not discard the video upload. " + discardError.message);
        }
      } else {
        error = new Error((error.status ? error.message : "The connection was interrupted.") +
          " Your progress is saved: choose “Continue upload” to send only what is missing.");
      }
      error.upload = selection;
      throw error;
    } finally {
      signal.removeEventListener("abort", cancel);
    }
  };

  function dropVideo(kind, files, target) {
    if (!kind) {
      var missed = currentCard();
      if (missed) fail(missed, root.querySelector('[data-media-drop="new"]')
        ? "Drop the file into the New item, Video or SRT field." : "Drop the file into the Video or SRT field.");
      return;
    }
    if (kind === "new") {
      root.jrcQueueUploads(files);
      return;
    }
    var card = currentCard();
    if (!card) return;
    resumeTarget = null;
    var file = files[0], srt = /\.srt$/i.test(file.name);
    if (kind === "srt") {
      if (files.length !== 1) { fail(card, "Drop one file at a time in this field."); return; }
      var section = target || card.querySelector('[data-transcript]:not(.hidden)');
      if (!srt) { fail(card, "This field accepts .srt subtitles."); return; }
      if (!section) { fail(card, "Open a video version before adding its SRT subtitles."); return; }
      clearError(card);
      root.dispatchEvent(new CustomEvent("jrc-video:srt", {detail: {target: section, file: file}}));
      return;
    }
    if (files.some(file => /\.srt$/i.test(file.name))) { fail(card, "Drop subtitles into the SRT field."); return; }
    if (card.dataset.canUpload !== "1") { fail(card, "Video upload is unavailable for this format."); return; }
    root.jrcQueueUploads(files, {channel: card.dataset.uploadKey || card.dataset.videoChannel});
  }

  window.jrcMedia.bindDrop(root, dropVideo, {
    frames: root.querySelectorAll("[data-video-frame]"),
    enabled: () => !root.closest("[inert]"),
    directTarget: function (event, files) {
      if (event.target.ownerDocument !== document || !files.some(file => /\.srt$/i.test(file.name))) return null;
      // The popover covers the SRT section, but it is still a drop target at these coordinates.
      var section = currentCard()?.querySelector('[data-transcript][data-media-drop]:not(.hidden)');
      if (section && document.elementsFromPoint(event.clientX, event.clientY).includes(section)) return section;
      return null;
    },
    prepare: function () {
      var card = currentCard();
      var data = lastChannels.find(function (entry) { return entry.key === card?.dataset.videoChannel; });
      root.querySelector("[data-video-drop-label]").textContent =
        data?.versions.length ? "Video · Upload version" : "Video";
      root.querySelector("[data-srt-drop-label]").textContent = card?.dataset.selectedNumber
        ? "SRT · Subtitles for v" + card.dataset.selectedNumber : "SRT";
    }
  });

  root.addEventListener("change", function (event) {
    var input = event.target;
    if (!input.hasAttribute || !input.hasAttribute("data-video-file")) return;
    var file = input.files && input.files[0];
    var card = cardOf(input);
    var resumeId = resumeTarget; resumeTarget = null;
    input.value = "";
    if (!file) return;
    if (resumeId) {
      if (!root.jrcHasQueuedUploads?.()) resumeExisting(card, resumeId, file);
    } else if (active || preparing || pendingDiscard || root.jrcHasQueuedUploads?.()) {
      root.jrcQueueUploads([file], {channel: card.dataset.uploadKey || card.dataset.videoChannel});
    } else {
      startNew(card, file);
    }
  });

  // video-tab.js asks for a fresh feed after marking a final version.
  root.addEventListener("jrc-video:refresh", function () { refresh().then(schedulePoll); });

  // P2-B08: the detail switches tabs without a page load. Leaving the Video tab stops this panel's
  // polling; a running upload is only left after the person confirms (it can be continued later).
  var guard = async function () {
    return root.jrcHasQueuedUploads?.() || !root.jrcVideoBusy() ||
      await window.jrcUI.confirm("A video is uploading. Leave this tab and stop the upload? You can continue it later.",
        {confirmLabel: "Continue"});
  };
  if (window.jrcAutosave) window.jrcAutosave.guards.add(guard);
  document.addEventListener("jrc:panel-unload", function stop(event) {
    if (event.detail && event.detail.panel && !event.detail.panel.contains(root)) return;
    document.removeEventListener("jrc:panel-unload", stop);
    stopped = true;
    clearTimeout(pollTimer);
    if (active) {
      active.aborted = true;
      active.controller?.abort();
      active.xhr.forEach(function (request) { request.abort(); });
    }
    if (window.jrcAutosave) window.jrcAutosave.guards.delete(guard);
  });
  refresh().then(schedulePoll);
  schedulePoll();
})();
