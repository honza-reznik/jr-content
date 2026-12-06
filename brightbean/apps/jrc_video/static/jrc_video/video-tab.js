// Záložka Video: přepínač kanálu, vložený přehrávač FreeFrame, výběr verze a "Final for publishing" (F5-B08).
// Statický soubor kvůli vynucené CSP. Přehrávač je iframe stejného původu (/video/...?embed=1);
// přihlášení vstupenkou jde skrytým formulářem POST do iframe, takže člověk nic neklepe a
// Brightbean nikdy nedá prohlížeči token FreeFrame.
(function () {
  "use strict";
  var root = document.getElementById("jrc-video");
  var dataEl = document.getElementById("jrc-video-data");
  if (!root || !dataEl) return;

  var csrf = root.dataset.csrf;
  var playerReady = root.dataset.playerReady === "1";
  var channels = JSON.parse(dataEl.textContent);
  var panels = Array.from(root.querySelectorAll("[data-video-channel]"));
  var activeKey = root.dataset.openOutput || null;
  var chosen = {};
  var loaded = {};
  var newest = {};
  if (activeKey) {
    var initial = card(activeKey);
    newest[activeKey] = initial?.versions[0]?.id;
    chosen[activeKey] = byId(initial, root.dataset.openVersion)?.id || newest[activeKey];
  }

  function show(el, on, display) {
    el.classList.toggle("hidden", !on);
    if (display) el.classList.toggle(display, on);
  }
  function card(key) { return channels.filter(function (c) { return c.key === key; })[0]; }
  function panelOf(key) { return root.querySelector('[data-video-channel="' + CSS.escape(key) + '"]'); }
  function byId(c, id) { return c.versions.filter(function (v) { return v.id === id; })[0]; }

  function finalUrl(versionId) {
    return root.dataset.statusUrl.replace(/status\/$/, "versions/") + versionId + "/final/";
  }

  function selectedVersion(c) {
    if (newest[c.key] !== (c.versions[0] && c.versions[0].id)) {
      newest[c.key] = c.versions[0] && c.versions[0].id;
      chosen[c.key] = newest[c.key];
    }
    return byId(c, chosen[c.key]);
  }

  function loadFrame(c, version) {
    var panel = panelOf(c.key);
    var frame = panel.querySelector("[data-video-frame]");
    var form = panel.querySelector("[data-video-sso]");
    if (!playerReady || !c.player_path || !version || version.status !== "ready") return;
    if (loaded[c.key] === version.id) return;
    loaded[c.key] = version.id;
    form.querySelector('input[name="next"]').value =
      c.player_path + "?embed=1&version=" + encodeURIComponent(version.ff_version_id);
    show(frame, true);
    form.submit();
  }

  function unloadFrame(key) {
    var panel = panelOf(key);
    if (!panel) return;
    var frame = panel.querySelector("[data-video-frame]");
    // Leaving the channel stops its sound; coming back signs in and loads it again.
    if (loaded[key]) frame.src = "about:blank";
    delete loaded[key];
    show(frame, false);
  }

  function element(tag, text, classes, attr) {
    var el = document.createElement(tag);
    if (text) el.textContent = text;
    el.className = classes || "";
    if (attr) el.setAttribute(attr, "");
    if (tag === "button") el.type = "button";
    return el;
  }
  var actionClasses = "rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-700 hover:bg-stone-50 focus:ring-2 focus:ring-accent-300";

  function transcriptUrl(id) {
    return root.dataset.statusUrl.replace(/status\/$/, "versions/") + id + "/transcript/";
  }

  function renderRows(c, panel, selected) {
    var list = panel.querySelector("[data-video-versions]");
    var transcripts = panel.querySelector("[data-video-transcripts]");
    Array.from(transcripts.children).forEach(function (section) {
      if (!byId(c, section.dataset.transcriptVersion)) section.remove();
    });
    Array.from(list.children).forEach(function (row) {
      if (!byId(c, row.dataset.version)) row.remove();
    });
    c.versions.forEach(function (v, index) {
      var row = list.querySelector('[data-version="' + CSS.escape(v.id) + '"]');
      if (!row) {
        row = element("li", "", "jrc-version-tile");
        row.dataset.version = v.id;
        var read = element("button", "", "jrc-media-version-read", "data-video-read");
        read.appendChild(element("strong", "", "", "data-version-title"));
        read.appendChild(element("span", "", "", "data-version-meta"));
        read.appendChild(element("span", "", "", "data-video-status"));
        read.appendChild(element("span", "", "", "data-video-final-mark"));
        row.appendChild(read);
        var menu = element("details", "", "jrc-media-menu", "data-video-menu");
        var trigger = element("summary", "⋯");
        trigger.setAttribute("aria-label", "Actions for video version " + v.number);
        menu.appendChild(trigger);
        var entries = element("div");
        entries.appendChild(element("button", "Rename", "", "data-video-rename"));
        entries.appendChild(element("a", "Download", "", "data-video-download"));
        entries.appendChild(element("button", "Make latest", "", "data-video-latest"));
        entries.appendChild(element("button", "Add to other format", "", "data-video-reuse"));
        entries.appendChild(element("button", "Move to Trash", "", "data-video-trash"));
        menu.appendChild(entries);
        row.appendChild(menu);
        var body = element("div", "", "space-y-3 border-t border-stone-200 p-3", "data-version-detail");
        body.appendChild(element("p", "", "text-sm text-stone-600", "data-video-hint"));
        body.appendChild(element("p", "", "text-sm text-stone-600", "data-video-copied"));
        var resume = element("div", "", "flex flex-wrap gap-2", "data-version-resume");
        resume.appendChild(element("button", "Continue upload", actionClasses, "data-video-resume"));
        resume.appendChild(element("button", "Discard", actionClasses, "data-video-discard-row"));
        body.appendChild(resume);
        var srt = element("section", "", "space-y-3 rounded-lg border border-stone-200 bg-white p-3", "data-transcript");
        // Its own attribute: a row lookup by [data-version] must never find the SRT section first.
        srt.dataset.transcriptVersion = v.id;
        srt.appendChild(element("h4", "SRT transcript", "text-sm font-semibold text-stone-900"));
        srt.appendChild(element("p", "", "break-words text-sm text-stone-600", "data-transcript-name"));
        var actions = element("div", "", "flex flex-wrap items-center gap-2");
        var download = element("a", "Download SRT", actionClasses, "data-transcript-download");
        download.href = transcriptUrl(v.id);
        actions.appendChild(download);
        actions.appendChild(element("button", "Preview text", actionClasses, "data-transcript-preview"));
        if (c.can_upload) {
          srt.dataset.mediaDrop = "srt";
          var label = element("label", "Upload, replace or drop SRT (max 1 MB)", "block w-full text-sm text-stone-700");
          var input = element("input", "", "sr-only", "data-transcript-file");
          input.type = "file"; input.accept = ".srt";
          input.setAttribute("aria-label", "Choose SRT file for v" + v.number);
          var pick = element("button", "Upload SRT", actionClasses, "data-transcript-pick");
          label.appendChild(input); actions.appendChild(label); actions.appendChild(pick);
          actions.appendChild(element("button", "Delete SRT", actionClasses, "data-transcript-delete"));
        }
        srt.appendChild(actions);
        var error = element("p", "", "hidden text-sm text-red-800", "data-transcript-error");
        error.setAttribute("role", "alert"); srt.appendChild(error);
        var preview = element("pre", "", "hidden max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-stone-50 p-3 text-sm", "data-transcript-text");
        preview.style.overflowWrap = "anywhere"; srt.appendChild(preview);
        transcripts.appendChild(srt);
        row.appendChild(body);
      }
      row.dataset.status = v.status; row.dataset.mine = v.mine ? "1" : "0";
      row.dataset.actionUrl = v.action_url;
      row.dataset.versionName = v.name || "";
      row.dataset.name = v.filename; row.dataset.size = String(v.size_bytes);
      row.querySelector("[data-version-title]").textContent = (v.name || "v" + v.number) + (index === 0 ? " · Latest" : "");
      row.querySelector("[data-version-meta]").textContent = [v.filename, v.uploaded_by, v.uploaded_at, v.duration, v.resolution].filter(Boolean).join(" · ");
      var copied = row.querySelector("[data-video-copied]");
      copied.textContent = v.copied_from
        ? "Same file as " + v.copied_from + (v.comments_copied !== null && v.comments_copied !== undefined ? " \u00b7 comments kept" : "") : "";
      show(copied, !!v.copied_from);
      var download = row.querySelector("[data-video-download]");
      if (v.download_url) download.href = v.download_url;
      else download.removeAttribute("href");
      download.hidden = !v.download_url;
      var makeLatest = c.can_upload && index > 0 && v.status === "ready";
      row.querySelector("[data-video-rename]").hidden = !c.can_upload;
      row.querySelector("[data-video-latest]").hidden = !makeLatest;
      row.querySelector("[data-video-trash]").hidden = !v.can_trash;
      row.querySelector("[data-video-reuse]").hidden = !v.can_reuse;
      var menu = row.querySelector("[data-video-menu]");
      menu.hidden = !(c.can_upload || v.download_url || v.can_trash || v.can_reuse);
      if (menu.hidden) menu.querySelector(":popover-open")?.hidePopover();
      var status = row.querySelector("[data-video-status]");
      status.textContent = v.status === "ready" ? "" : v.status_label;
      show(status, v.status !== "ready");
      var mark = row.querySelector("[data-video-final-mark]");
      mark.textContent = v.is_final ? "Final for publishing" : ""; show(mark, v.is_final);
      var canResume = v.mine && v.status === "uploading" && c.can_upload;
      show(row.querySelector("[data-version-resume]"), canResume);
      var hint = row.querySelector("[data-video-hint]");
      hint.textContent = v.status === "processing" ? "Conversion runs on the server and can take several minutes. You can leave this page; the player updates when ready." : "";
      show(hint, v.status === "processing");
      var srt = transcripts.querySelector('[data-transcript-version="' + CSS.escape(v.id) + '"]');
      show(srt, selected?.id === v.id && (c.can_upload || !!v.transcript_filename));
      if (srt.dataset.filename !== (v.transcript_filename || "")) setPreview(srt, false);
      srt.dataset.filename = v.transcript_filename || "";
      srt.querySelector("[data-transcript-name]").textContent = v.transcript_filename || "No transcript yet.";
      var transcriptDownload = srt.querySelector("[data-transcript-download]");
      if (v.download_url && v.transcript_filename) transcriptDownload.href = transcriptUrl(v.id);
      else {
        transcriptDownload.removeAttribute("href");
        setPreview(srt, false);
      }
      ["download", "preview", "delete"].forEach(function (action) {
        var el = srt.querySelector("[data-transcript-" + action + "]");
        if (el) show(el, !!v.transcript_filename && (action === "delete" || !!v.download_url));
      });
      var read = row.querySelector("[data-video-read]");
      var isSelected = selected?.id === v.id;
      if (isSelected) read.setAttribute("aria-current", "true");
      else read.removeAttribute("aria-current");
      show(row.querySelector("[data-version-detail]"), isSelected && !!(v.copied_from || hint.textContent || canResume));
      if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
    });
  }

  function render(c) {
    updatePoster(c);
    var panel = panelOf(c.key);
    if (!panel) return;
    var toolbar = panel.querySelector("[data-video-toolbar]");
    var badge = panel.querySelector("[data-video-final-badge]");
    var toggle = panel.querySelector("[data-video-final-toggle]");
    var info = panel.querySelector("[data-video-final-info]");
    var note = panel.querySelector("[data-video-player-note]");
    var version = selectedVersion(c);

    renderRows(c, panel, version);
    var drop = panel.querySelector("[data-video-drop]");
    if (drop) drop.hidden = c.versions.length > 0;
    panel.querySelector("[data-video-versions-title]").hidden = !c.versions.length;
    panel.querySelector("[data-video-no-upload]").hidden = !!c.versions.length || c.can_upload;
    var upload = panel.querySelector("[data-video-upload]");
    if (upload) {
      upload.hidden = !c.versions.length && !c.key.startsWith("item:") && !!root.querySelector("[data-item-add]");
      upload.textContent = c.versions.length ? "Upload version" : "Upload video";
    }
    panel.dataset.selectedVersion = version ? version.id : "";
    panel.dataset.selectedNumber = version ? String(version.number) : "";
    var player = panel.querySelector("[data-video-player]");
    show(player, !!version);
    show(toolbar, !!(version && version.status === "ready"), "flex");
    show(badge, !!(version && version.is_final), "inline-flex");
    if (c.can_mark_final && version) {
      toggle.textContent = version.is_final ? "Remove final mark" : "Mark as final for publishing";
      toggle.dataset.finalVersion = version.id;
      toggle.dataset.mark = version.is_final ? "0" : "1";
      show(toggle, true);
    } else {
      show(toggle, false);
    }
    if (c.final) {
      info.textContent = "Final for publishing: v" + c.final.number +
        (c.final.by ? " · marked by " + c.final.by : "") + (c.final.at ? " · " + c.final.at : "");
    }
    show(info, !!c.final);

    if (!playerReady) {
      show(note, true);
    } else if (!c.versions.length) {
      note.textContent = c.can_upload ? "No video yet. Use “Upload version” to add one." : "No video has been uploaded yet.";
      show(note, true);
    } else if (version && version.status !== "ready") {
      note.textContent = c.versions.every(function (v) { return v.status === "failed"; })
        ? "Video conversion failed. Please upload the video again, or ask your team to upload a new version."
        : "The video is being prepared. Interrupted conversions are retried automatically; the player appears when it is ready.";
      show(note, true);
    } else {
      show(note, false);
    }
    if (c.key === activeKey && version && version.status === "ready") loadFrame(c, version);
    else unloadFrame(c.key);
  }

  function updatePoster(c) {
    if (!c.key.startsWith("item:")) return;
    var tile = root.querySelector('[data-item="' + CSS.escape(c.key.slice(5)) + '"] [data-video-poster]');
    if (!tile) return;
    // Same rule as the server: the newest finished version, not an upload still running or converting.
    var latest = c.versions.find(function (version) { return version.status === "ready"; });
    var versionLabel = tile.closest("[data-item]").querySelector("[data-item-version]");
    versionLabel.textContent = latest ? " · v" + latest.number : "";
    var poster = playerReady && c.versions.find(function (version) { return version.poster_url; })?.poster_url;
    var img = tile.querySelector("img");
    if (poster && img.getAttribute("src") !== poster) img.setAttribute("src", poster);
    if (!poster) img.removeAttribute("src");
    img.hidden = !poster;
    tile.querySelector("[data-video-play-icon]").hidden = !poster;
    tile.querySelector("[data-video-poster-label]").hidden = !!poster;
  }

  function showChannel(key) {
    if (activeKey && activeKey !== key) unloadFrame(activeKey);
    activeKey = key;
    panels.forEach(function (p) { show(p, p.dataset.videoChannel === key); });
    var image = root.querySelector("[data-image-item]");
    if (image) image.hidden = !!key;
    var c = card(key);
    if (c) render(c);
  }

  function finalError(panel, text) {
    var box = panel.querySelector("[data-video-final-error]");
    window.jrcUI.message(box, text ? window.jrcMedia.errorText(text) : "", "error");
    show(box, !!text);
  }

  // P1-B37: a new final version after approval sends the channel back to review (and out of the plan).
  function finalNotice(panel, text) {
    var box = panel.querySelector("[data-video-final-notice]");
    if (!box) return;
    box.textContent = text;
    show(box, !!text);
  }

  root.addEventListener("click", function (event) {
    var button = event.target.closest && event.target.closest("[data-video-final-toggle]");
    if (!button) return;
    var panel = button.closest("[data-video-channel]");
    finalError(panel, "");
    finalNotice(panel, "");
    button.disabled = true;
    fetch(finalUrl(button.dataset.finalVersion), {
      method: "POST", credentials: "same-origin",
      headers: { "X-CSRFToken": csrf, "Content-Type": "application/json" },
      body: JSON.stringify({ final: button.dataset.mark === "1" }),
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok) throw new Error(data.error || "The request failed.");
        finalNotice(panel, data.review_notice || "");
      });
    }).then(function () {
      root.dispatchEvent(new CustomEvent("jrc-video:refresh"));
    }).catch(function (error) {
      finalError(panel, error.message);
    }).then(function () { button.disabled = false; });
  });

  root.addEventListener("click", async function (event) {
    var button = event.target.closest("[data-video-read], [data-video-latest], [data-video-trash], [data-video-rename], [data-video-back]");
    if (!button) return;
    const row = button.closest("[data-version]");
    const readingOwnUpload = button.hasAttribute("data-video-read") &&
      row?.dataset.status === "uploading" && row.dataset.mine === "1";
    if (root.jrcHasQueuedUploads?.() && !readingOwnUpload) return;
    if (button.hasAttribute("data-video-back")) {
      if (!window.jrcAutosave || await window.jrcAutosave.canLeave()) showChannel(root.dataset.openOutput || null);
      return;
    }
    var panel = button.closest("[data-video-channel]");
    var key = panel.dataset.videoChannel;
    var id = row.dataset.version;
    if (button.hasAttribute("data-video-read")) {
      chosen[key] = id;
      render(card(key));
      return;
    }
    var trash = button.hasAttribute("data-video-trash");
    var rename = button.hasAttribute("data-video-rename");
    var name;
    if (rename) {
      name = await window.jrcMedia.rename(root, row.dataset.versionName, "Rename version");
      if (name === null) return;
    }
    if (trash && !(await window.jrcUI.confirm("Move this version to Trash?"))) return;
    if (window.jrcAutosave && !(await window.jrcAutosave.canLeave())) return;
    button.disabled = true;
    try {
      var response = await fetch(row.dataset.actionUrl, {
        method: "POST", credentials: "same-origin",
        headers: { "X-CSRFToken": csrf, "Content-Type": "application/json" },
        body: JSON.stringify({action: rename ? "rename" : trash ? "trash" : "latest", name})
      });
      var data = await response.json();
      if (!response.ok || response.redirected) throw new Error(data.error || "The version could not be updated.");
      var menu = button.closest("[popover]");
      if (menu?.matches(":popover-open")) menu.hidePopover();
      if (rename) {
        byId(card(key), id).name = name.trim();
        render(card(key));
        root.dispatchEvent(new CustomEvent("jrc-video:refresh"));
        window.jrcUI.toast({title: data.message, tone: "success"});
        return;
      }
      var url = window.jrcMedia.contentURL(root, {item: key.slice(5), version: null});
      try {
        await window.jrcMedia.refreshContent(root, url, {beforeSwap: () => !root.jrcHasQueuedUploads?.()});
      } finally {
        window.jrcMedia.actionNotice(data, trash);
      }
    } catch (error) { finalError(panel, error.message); }
    finally { button.disabled = false; }
  });

  async function transcriptRequest(target, method, body) {
    var section = target.closest("[data-transcript]");
    var key = section.closest("[data-video-channel]").dataset.videoChannel;
    var id = section.dataset.transcriptVersion;
    var error = section.querySelector("[data-transcript-error]");
    show(error, false);
    target.disabled = true;
    try {
      if (method === "DELETE") {
        body = new FormData(); body.append("delete", "1");
      }
      var response = await fetch(transcriptUrl(id) + (method === "GET" ? "?preview=1" : ""), {
        method: method === "DELETE" ? "POST" : method, body: body, credentials: "same-origin", headers: { "X-CSRFToken": csrf }
      });
      var data = await response.json();
      if (!response.ok || response.redirected) throw new Error(data.error || "The request failed.");
      var v = byId(card(key), id);
      var preview = section.querySelector("[data-transcript-text]");
      if (method === "GET") {
        preview.textContent = data.text; setPreview(section, true);
      }
      else {
        v.transcript_filename = data.filename;
        setPreview(section, false);
        render(card(key));
        root.dispatchEvent(new CustomEvent("jrc-video:refresh"));
      }
    } catch (e) { window.jrcUI.message(error, window.jrcMedia.errorText(e.message), "error"); show(error, true); }
    finally { target.disabled = false; if (target.type === "file") target.value = ""; }
  }
  root.addEventListener("click", function (event) {
    var target = event.target.closest("button");
    if (!target) return;
    if (target.hasAttribute("data-transcript-pick")) target.closest("[data-transcript]").querySelector("[data-transcript-file]").click();
    if (target.hasAttribute("data-transcript-preview")) {
      var section = target.closest("[data-transcript]");
      if (target.getAttribute("aria-expanded") === "true") setPreview(section, false);
      else transcriptRequest(target, "GET");
    }
    if (target.hasAttribute("data-transcript-delete")) transcriptRequest(target, "DELETE");
  });
  function setPreview(section, visible) {
    show(section.querySelector("[data-transcript-text]"), visible);
    var button = section.querySelector("[data-transcript-preview]");
    button.textContent = visible ? "Close text" : "Preview text";
    button.setAttribute("aria-expanded", String(visible));
  }
  function escapePreview(event) {
    if (event.key !== "Escape" || !root.isConnected || document.querySelector("dialog[open]")) return;
    root.querySelectorAll("[data-transcript]").forEach(function (section) {
      if (!section.querySelector("[data-transcript-text]").classList.contains("hidden")) {
        setPreview(section, false);
        if (section.offsetParent) section.querySelector("[data-transcript-preview]").focus();
      }
    });
  }
  var panelLifetime = new AbortController();
  document.addEventListener("keydown", escapePreview, {signal: panelLifetime.signal});
  document.addEventListener("jrc:panel-unload", function unloadPreview(event) {
    if (event.detail && event.detail.panel && !event.detail.panel.contains(root)) return;
    panelLifetime.abort();
    document.removeEventListener("jrc:panel-unload", unloadPreview);
  });
  root.addEventListener("jrc-video:srt", function (event) {
    var target = event.detail.target;
    if (!target) return;
    var input = target.querySelector("[data-transcript-file]");
    if (!input || input.disabled) return;
    var body = new FormData(); body.append("file", event.detail.file);
    transcriptRequest(input, "POST", body);
  });
  root.addEventListener("change", function (event) {
    var input = event.target;
    if (!input.hasAttribute("data-transcript-file") || !input.files.length) return;
    var body = new FormData(); body.append("file", input.files[0]);
    transcriptRequest(input, "POST", body);
  });

  // Fresh state from the status feed (conversion finished, final mark changed, new version).
  root.addEventListener("jrc-video:channels", function (event) {
    channels = event.detail;
    channels.forEach(render);
  });

  root.addEventListener("jrc-video:show", function (event) {
    var key = event.detail.key;
    if (panelOf(key)) showChannel(key);
  });
  if (activeKey) showChannel(activeKey);
})();
