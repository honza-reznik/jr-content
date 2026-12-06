import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {runInNewContext} from "node:vm";

const script = readFileSync(new URL("../../static/jrc_video/upload-queue.js", import.meta.url), "utf8");

function loadQueue({indexedDB = {open: () => ({})}, locks = {}} = {}) {
  const workspace = "source-workspace";
  const panel = {
    dataset: {user: "uploader", workspace: "other-workspace", workspaces: workspace},
    querySelector: () => ({}),
  };
  let channel;
  class BroadcastChannel {
    constructor() { channel = this; }
  }
  const listeners = new Map();
  const window = {indexedDB, BroadcastChannel, addEventListener: (type, callback) => listeners.set(type, callback)};
  const document = {querySelector: () => panel, addEventListener() {}};
  runInNewContext(script, {
    window, document, indexedDB, navigator: {locks}, BroadcastChannel, AbortController, AbortSignal, clearTimeout,
  });
  return {queue: window.jrcUploads, workspace, panel, channel, hide: listeners.get("pagehide")};
}

test("the queue orders files selected together by their picker position", () => {
  const {queue, workspace, panel, channel} = loadQueue();
  const created = Date.now();
  for (const [id, position, time] of [["a", 1, created], ["b", 0, created + 1], ["z", 0, created]]) {
    channel.onmessage({data: {id, job: {id, position, workspace, created: time}}});
  }

  const sorted = queue.matching(() => true);
  assert.deepEqual(Array.from(sorted, job => job.id), ["z", "a", "b"]);
  assert.equal(panel.hidden, true);
});

test("a video can be cancelled while the server is resolving completion", () => {
  const {queue} = loadQueue();
  const job = {started: true, committing: true, retryAt: Date.now() + 5000};
  assert.equal(queue.cancelable(job), true);
  assert.equal(queue.cancelable({...job, cancelRequested: true}), false);
  assert.equal(queue.cancelable({...job, doneAt: Date.now()}), false);
});

function firstScheduledJob(jobs) {
  return new Promise(resolve => {
    function transaction() {
      function read(result) {
        const query = {result};
        queueMicrotask(() => {
          query.onsuccess();
          tx.oncomplete();
        });
        return query;
      }
      const store = {
        index: () => ({getAll: () => read(jobs)}),
        get(id) {
          resolve(id);
          page.hide();
          return read();
        },
      };
      const tx = {objectStore: () => store};
      return tx;
    }
    const indexedDB = {open() {
      const request = {result: {transaction}};
      queueMicrotask(() => request.onsuccess());
      return request;
    }};
    const locks = {request: async (_name, _options, drain) => drain()};
    const page = loadQueue({indexedDB, locks});
  });
}

test("resuming an unfinished version unblocks newer videos in the same format", async () => {
  const created = Date.now();
  const waiting = {id: "waiting", created, post: "post", output: "format"};
  const resume = {...waiting, id: "resume", created: created + 1, version: "older-version"};
  const other = {...waiting, id: "other", created: created + 2, output: "other-format"};
  assert.equal(await firstScheduledJob([waiting, resume, other]), "resume");
  assert.equal(await firstScheduledJob([waiting, {...resume, retryAt: created + 60_000}, other]), "other");
});
