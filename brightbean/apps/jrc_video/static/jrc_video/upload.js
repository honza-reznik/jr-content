// Karta Video: nahrání verze videa po částech přímo do úložiště (F5-B05).
// Statický soubor kvůli vynucené CSP. Prohlížeč nikdy nedostane token FreeFrame:
// serverové adresy vrací Brightbean a podepsané adresy částí jsou krátké (<= 15 min).
(function () {
  "use strict";
  var root = document.getElementById("jrc-video");
  if (!root) return;

  var POLL_MS = 4000;
  var csrf = root.dataset.csrf;
  var maxBytes = Number(root.dataset.maxBytes) || 0;
  var notice = root.querySelector("[data-video-notice]");
  var pollTimer = null;
  var stopped = false; // P2-B08: the panel was replaced by another tab
  var preparing = false;
  var uploads = window.jrcUploads;
  var uploadScope = root.closest("[data-content-uploads]").dataset.uploadPost;
  var lifetime = new AbortController();

  function show(el, on) { el.classList.toggle("hidden", !on); }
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
      !!root.jrcHasQueuedUploads?.();
  }

  // P1-B31: only the newest request may draw the list. A slower, older answer (for example a poll
  // sent before a refused version was removed) would otherwise bring the removed row back.
  var refreshSeq = 0;
  function refresh() {
    var mine = ++refreshSeq;
    return api("GET", root.dataset.statusUrl).then(function (data) {
      if (mine === refreshSeq && !stopped) render(data.channels);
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

  function openVersion(version) {
    var channel = lastChannels.find(function (entry) {
      return entry.versions.some(function (row) { return row.id === version; });
    });
    if (!channel || !channel.key.startsWith("item:")) return;
    var url = window.jrcMedia.contentURL(root, {output: channel.output_key, item: channel.key.slice(5), version});
    return window.jrcMedia.refreshContent(root, url, {push: true, beforeSwap: () => !root.jrcHasQueuedUploads?.()});
  }

  function validate(card, file, reject = message => fail(card, message)) {
    var extension = (file.name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
    var allowed = card.querySelector("[data-video-file]").accept.split(",");
    if (allowed.indexOf(extension) === -1) { reject("Unsupported file type. Use " + allowed.join(", ") + "."); return false; }
    if (!file.size) { reject("The file is empty."); return false; }
    if (maxBytes && file.size > maxBytes) { reject("The file is larger than " + Math.floor(maxBytes / 1073741824) + " GB."); return false; }
    return true;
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

  async function discard(card, versionId) {
    if (preparing || queuedVersion(versionId)) return;
    preparing = true;
    clearError(card);
    try {
      var info = await api("GET", versionUrl(versionId, "resume"));
      var result = await discardVersion(info);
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
      preparing = false;
      root.dispatchEvent(new CustomEvent("jrc-video:idle"));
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
  function queuedVersion(versionId) {
    return uploads.matching(job => job.post === uploadScope && uploads.pending(job) &&
      (job.version === versionId || new URL(job.href, window.location.origin).searchParams.get("version") === versionId)
    ).length > 0;
  }

  root.addEventListener("click", function (event) {
    var target = event.target.closest("button");
    if (!target || !root.contains(target)) return;
    var card = cardOf(target);
    if (target.hasAttribute("data-video-upload")) {
      resumeTarget = null; card.querySelector("[data-video-file]").click();
    } else if (target.hasAttribute("data-video-resume")) {
      const versionId = target.closest("[data-version]").dataset.version;
      if (preparing || queuedVersion(versionId)) return;
      resumeTarget = versionId;
      card.querySelector("[data-video-file]").click();
    } else if (target.hasAttribute("data-video-reuse")) {
      if (!root.jrcHasQueuedUploads?.()) openReuse(card, target.closest("[data-version]").dataset.version);
    } else if (target.hasAttribute("data-video-discard-row")) {
      discard(card, target.closest("[data-version]").dataset.version);
    } else if (target.hasAttribute("data-video-discard")) {
      const job = directUploads().find(entry => entry.channel === card.dataset.uploadKey);
      if (job) uploads.cancel(job.id);
    }
  });

  function newVideoCard() {
    return root.querySelector('[data-video-channel="' + CSS.escape(root.dataset.addVideo) + '"]');
  }

  function currentCard() {
    return root.querySelector('[data-video-channel]:not(.hidden)') || newVideoCard();
  }

  root.jrcVideoBusy = () => preparing;
  function directUploads() {
    return uploads.matching(job => job.post === uploadScope && job.output === root.dataset.selectedOutput &&
      job.direct && uploads.pending(job));
  }
  uploads.watch(() => {
    const jobs = directUploads();
    for (const card of root.querySelectorAll("[data-video-channel]")) {
      if (!card.dataset.canUpload || card.dataset.canUpload === "0") continue;
      const job = jobs.find(entry => entry.channel === card.dataset.uploadKey);
      if (job) setProgress(card, job.labelStatus, (job.percent || 0) / 100, uploads.cancelable(job));
      else hideProgress(card);
    }
  }, lifetime.signal);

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
    root.jrcQueueUploads(files.filter(file => validate(card, file)), {channel: card.dataset.uploadKey || card.dataset.videoChannel});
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
    if (!file || !validate(card, file)) return;
    if (resumeId) {
      if (queuedVersion(resumeId)) return;
      var versionId = resumeId;
      var row = card.querySelector('[data-video-versions] > [data-version="' + CSS.escape(versionId) + '"]');
      if (row && (row.dataset.name !== file.name || row.dataset.size !== String(file.size))) {
        fail(card, "Choose the same file as before: " + row.dataset.name + ".");
        return;
      }
    }
    clearError(card);
    root.jrcQueueUploads([file], {channel: card.dataset.uploadKey || card.dataset.videoChannel, version: resumeId, direct: true});
  });

  // Polling belongs to the mounted panel. Transfers belong to the application queue.
  root.addEventListener("jrc-video:refresh", function () { refresh().then(schedulePoll); });
  document.addEventListener("jrc:panel-unload", function stop(event) {
    if (event.detail?.panel && !event.detail.panel.contains(root)) return;
    stopped = true;
    clearTimeout(pollTimer);
    lifetime.abort();
  }, {signal: lifetime.signal});
  refresh().then(schedulePoll);
  schedulePoll();
})();
