import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {runInNewContext} from "node:vm";

const script = readFileSync(new URL("../../static/jrc_video/upload-queue.js", import.meta.url), "utf8");

test("the queue orders files selected together by their picker position", () => {
  const workspace = "source-workspace";
  const panel = {
    dataset: {user: "uploader", workspace: "other-workspace", workspaces: workspace},
    querySelector: () => ({}),
  };
  let channel;
  class BroadcastChannel {
    constructor() { channel = this; }
  }
  // Supply rows in primary-key order, as an IndexedDB read does.
  const indexedDB = {open: () => ({})};
  const window = {indexedDB, BroadcastChannel, addEventListener() {}};
  const document = {querySelector: () => panel, addEventListener() {}};
  runInNewContext(script, {window, document, indexedDB, navigator: {locks: {}}, BroadcastChannel, AbortController});

  const created = Date.now();
  for (const [id, position, time] of [["a", 1, created], ["b", 0, created + 1], ["z", 0, created]]) {
    channel.onmessage({data: {id, job: {id, position, workspace, created: time}}});
  }

  const queue = window.jrcUploads.matching(() => true);
  assert.deepEqual(Array.from(queue, job => job.id), ["z", "a", "b"]);
  assert.equal(panel.hidden, true);
});
