// The browser sends video parts directly to the storage using short-lived signed URLs.
(function () {
  "use strict";
  const PARALLEL = 3;
  const ATTEMPTS = 5;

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

  async function sendPart(file, info, number, state, onBytes, request) {
    var start = (number - 1) * info.chunk_size;
    var blob = file.slice(start, Math.min(start + info.chunk_size, file.size));
    var lastError;
    for (var attempt = 0; attempt < ATTEMPTS; attempt++) {
      if (state.signal.aborted || state.halted) throw new DOMException("Upload stopped", "AbortError");
      try {
        // A fresh signed address for every attempt: they are short-lived.
        var signed = await request(info.part_url,
          { part: number, s3_key: info.s3_key, upload_id: info.upload_id }, state.signal);
        if (state.signal.aborted || state.halted) throw new DOMException("Upload stopped", "AbortError");
        await putPart(signed.url, blob, onBytes, state);
        return;
      } catch (error) {
        lastError = error;
        onBytes(0);
        // Storage trouble (including an expired address) is retried with a new address; a refusal
        // from the application (permission, wrong upload) will not heal by retrying.
        if (!error.storage && error.status && error.status !== 502 && error.status !== 503) throw error;
        if (state.signal.aborted || state.halted || error.name === "AbortError" || error.message === "aborted") throw error;
        await sleep(Math.min(8000, 800 * Math.pow(2, attempt)), state.signal);
      }
    }
    throw lastError;
  }

  async function transfer(file, info, signal, report, request) {
    var state = {xhr: new Set(), signal};
    signal.throwIfAborted();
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
      if (!signal.aborted && !state.halted) {
        report(held.size ? "Continuing…" : "Uploading…", fraction * 100);
      }
    }
    update();
    var cursor = 0;
    async function worker() {
      while (cursor < pending.length) {
        var number = pending[cursor++];
        await sendPart(file, info, number, state, function (loaded) { inFlight[number] = loaded; update(); }, request);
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
    const cancel = () => state.xhr.forEach(xhr => xhr.abort());
    signal.addEventListener("abort", cancel, {once: true});
    try {
      await Promise.all(workers);
      if (failure) throw failure;
    } finally {
      signal.removeEventListener("abort", cancel);
    }
  }

  window.jrcTransferVideo = transfer;
})();
