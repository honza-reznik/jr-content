// JR Content: přidáno 2026-11-29 (blok P2-B46, JRC-72 bod 7), AGPL-3.0.
// Content item strip (carousel.js) on a minimal DOM double.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../static/jrc_video/carousel.js", import.meta.url), "utf8");

class El {
  constructor(tag, attrs = {}, className = "") {
    this.tag = tag;
    this.attrs = { ...attrs };
    this.className = className;
    this.children = [];
    this.parent = null;
    this.listeners = {};
    this.captured = [];
    this.isConnected = true;
  }
  append(...nodes) {
    for (const node of nodes) {
      if (node.parent) node.parent.children.splice(node.parent.children.indexOf(node), 1);
      node.parent = this;
      this.children.push(node);
    }
    return this;
  }
  insertBefore(node, before) {
    if (node.parent) node.parent.children.splice(node.parent.children.indexOf(node), 1);
    node.parent = this;
    const at = before ? this.children.indexOf(before) : -1;
    if (at < 0) this.children.push(node);
    else this.children.splice(at, 0, node);
    return node;
  }
  remove() {
    if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1);
    this.parent = null;
  }
  matches(selector) {
    if (selector.includes(",")) return selector.split(",").some(part => this.matches(part.trim()));
    if (selector.startsWith(".")) return this.className.split(" ").includes(selector.slice(1));
    const attr = /^\[([\w-]+)\]$/.exec(selector);
    return attr ? attr[1] in this.attrs : this.tag === selector;
  }
  closest(selector) {
    for (let node = this; node; node = node.parent) if (node.matches(selector)) return node;
    return null;
  }
  querySelectorAll(selector) {
    const found = [];
    const walk = node => node.children.forEach(child => {
      if (child.matches(selector)) found.push(child);
      walk(child);
    });
    walk(this);
    return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  contains(node) {
    for (; node; node = node.parent) if (node === this) return true;
    return false;
  }
  get dataset() {
    const data = {};
    for (const [name, value] of Object.entries(this.attrs)) {
      if (name.startsWith("data-")) data[name.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase())] = value;
    }
    return data;
  }
  get nextElementSibling() { return this.parent?.children[this.parent.children.indexOf(this) + 1] || null; }
  get previousElementSibling() { return this.parent?.children[this.parent.children.indexOf(this) - 1] || null; }
  hasAttribute(name) { return name in this.attrs; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  removeAttribute(name) { delete this.attrs[name]; }
  toggleAttribute(name, on) { if (on) this.setAttribute(name, ""); else this.removeAttribute(name); }
  addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
  dispatchEvent(event) { for (const listener of this.listeners[event.type] || []) listener(event); }
  setPointerCapture(id) { this.captured.push(id); }
  focus() {}
  scrollIntoView() {}
  getBoundingClientRect() { return this.bounds || { left: 0, right: 1000, top: 0, bottom: 200 }; }
}

function strip() {
  const root = new El("section", { "data-carousel": "", "data-action": "/action/", "data-csrf": "t", "data-selected-output": "o" });
  const list = new El("ol", {}, "jrc-media-items");
  root.append(list);
  root.append(new El("input", {"data-item-files": ""}), new El("button", {"data-item-add": ""}));
  const items = ["a", "b", "c"].map((id, index) => {
    const row = new El("li", { "data-item": id, "data-item-sortable": "" }, "jrc-media-item");
    const link = new El("a", { "data-content-item-link": "" });
    const thumb = new El("span", {}, "jrc-media-thumb");
    thumb.append(new El("img"));
    link.append(thumb);
    const menu = new El("details", {}, "jrc-media-menu");
    menu.append(new El("summary"));
    row.bounds = {left: index * 120, width: 100};
    row.append(link, menu);
    list.append(row);
    return row;
  });
  const requests = [];
  const refreshes = [];
  const toasts = [];
  const jobs = [];
  const subscribers = [];
  const documentEvents = new Map();
  const windowEvents = new Map();
  const target = {post: "p", output: "o", tab: "content", href: "/content/?tab=content&output=o"};
  function repaint() {
    subscribers.forEach(({listener, signal}) => {
      if (!signal.aborted) listener();
    });
  }
  const context = {
    console, URL, FormData, AbortController, CustomEvent, CSS: { escape: value => value },
    location: { href: "http://jrc.test/content/", origin: "http://jrc.test" },
    fetch: async (url, init) => {
      requests.push({ url, order: init.body.getAll("order"), action: init.body.get("action") });
      return { status: 204 };
    },
    document: {
      querySelector: selector => (selector === "[data-carousel]" ? root : null),
      createElement: tag => new El(tag),
      addEventListener(type, listener) { documentEvents.set(type, listener); },
    },
  };
  context.window = Object.assign(context, {
    addEventListener(type, listener) { windowEvents.set(type, listener); },
    jrcUploads: {
      target: () => target,
      pending: job => !job.doneAt,
      enqueue(files, link, fields) {
        jobs.push(...files.map(file => ({...link, ...fields(file), name: file.name})));
        repaint();
      },
      matching: predicate => jobs.filter(predicate),
      watch(listener, signal) { subscribers.push({listener, signal}); listener(); },
      paint(list, shown) {
        for (const tile of list.querySelectorAll("[data-upload-item]")) tile.remove();
        for (const job of shown) {
          const tile = new El("li", {"data-upload-item": ""});
          const cancel = new El("button");
          cancel.addEventListener("click", () => { jobs.splice(jobs.indexOf(job), 1); repaint(); });
          list.append(tile.append(cancel));
        }
      },
    },
    jrcMedia: {
      bindMenus() {}, errorText: text => text, actionNotice() {},
      contentURL: (_root, selection) => selection,
      refreshContent: async (_root, url) => { refreshes.push(url); return true; },
    },
    jrcUI: {
      message() {}, toast: message => toasts.push(message),
      confirm: async () => true,
    },
    jrcAutosave: { canLeave: async () => true },
  });
  vm.runInNewContext(SOURCE, context);
  const fire = (type, target, extra = {}) => {
    const event = {
      type, target, pointerId: 1, isPrimary: true, button: 0, clientX: 10, clientY: 10, detail: 1,
      preventDefault() { this.defaultPrevented = true; }, ...extra,
    };
    for (const listener of list.listeners[type] || []) listener(event);
    return event;
  };
  return { root, list, items, requests, refreshes, toasts, fire, jobs, documentEvents, windowEvents };
}

const settle = () => new Promise(resolve => setTimeout(resolve, 0));

test("a touch tap opens the preview and pressing the menu does not start a drag", () => {
  const { items, fire } = strip();
  const preview = items[0].querySelector("img");
  fire("pointerdown", preview, { pointerType: "touch" });
  fire("pointerup", preview);
  assert.notEqual(fire("click", preview).defaultPrevented, true);
  const menu = items[0].querySelector("summary");
  fire("pointerdown", menu, { pointerType: "touch" });
  fire("pointermove", menu, { clientX: 240 });
  assert.equal(items[0].hasAttribute("data-item-dragging"), false);
});

test("touch drag from the card name inserts it after the last card without navigation", async () => {
  const { items, requests, fire, refreshes } = strip();
  const [first, , third] = items;
  const name = new El("strong");
  first.querySelector("a").append(name);
  fire("pointerdown", name, { pointerType: "touch" });
  assert.deepEqual(name.captured, [1]);
  fire("pointermove", name, { pointerType: "touch", clientX: 330 });
  assert.equal(first.hasAttribute("data-item-dragging"), true);
  assert.equal(third.attrs["data-item-drop"], "after");
  fire("pointerup", name, { pointerType: "touch", clientX: 330 });
  assert.equal(first.hasAttribute("data-item-dragging"), false);
  assert.equal(third.hasAttribute("data-item-drop"), false);
  await settle();
  assert.deepEqual(requests, [{ url: "/action/", action: "reorder", order: ["b", "c", "a"] }]);
  assert.equal(refreshes.length, 1);
});

test("a mouse drag can insert before a card; its click does not open the preview", async () => {
  const { items, requests, fire } = strip();
  const image = items[1].querySelector("img");
  fire("pointerdown", image, { clientX: 160 });
  fire("pointermove", image, { clientX: 40 });
  assert.equal(items[0].attrs["data-item-drop"], "before");
  fire("pointerup", image, { clientX: 40 });
  assert.equal(fire("click", image).defaultPrevented, true);
  await settle();
  assert.deepEqual(requests.map(request => request.order), [["b", "a", "c"]]);
});

test("the carousel refreshes the last saved item when its upload queue drains", async () => {
  const {root, jobs, refreshes, windowEvents} = strip();
  root.jrcQueueUploads([{name: "first.mp4"}, {name: "last.mp4"}]);
  const settleUpload = job => windowEvents.get("jrc:upload-settled")({detail: job});
  Object.assign(jobs[0], {doneAt: 1, url: "/content/?item=first"});
  settleUpload(jobs[0]);
  assert.equal(refreshes.length, 0);
  Object.assign(jobs[1], {doneAt: 2, url: "/content/?item=last"});
  settleUpload(jobs[1]);
  await settle();
  assert.deepEqual(refreshes, ["/content/?item=last"]);
});

test("adding another file during upload leaves the other entries independently cancellable", () => {
  const {root, list, jobs} = strip();
  root.jrcQueueUploads([{name: "first.mp4"}]);
  root.jrcQueueUploads([{name: "cancel.mp4"}, {name: "last.mp4"}]);
  assert.equal(list.querySelectorAll("[data-upload-item]").length, 3);
  list.querySelectorAll("[data-upload-item]")[1].querySelector("button").listeners.click[0]();
  assert.deepEqual(jobs.map(job => job.name), ["first.mp4", "last.mp4"]);
});

test("replacing the content panel leaves running and queued jobs in the shared queue", () => {
  const {root, jobs, documentEvents} = strip();
  root.jrcQueueUploads([{name: "active.mp4"}, {name: "waiting.mp4"}]);
  documentEvents.get("jrc:panel-unload")({detail: {panel: root}});
  assert.deepEqual(jobs.map(job => job.name), ["active.mp4", "waiting.mp4"]);
});
