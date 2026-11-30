// JR Content: přidáno 2026-11-29 (blok P2-B46, JRC-72 bod 7), AGPL-3.0.
// Content item strip (carousel.js) on a minimal DOM double: touch, reorder and interrupted uploads.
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
  addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
  setPointerCapture(id) { this.captured.push(id); }
  focus() {}
  scrollIntoView() {}
  getBoundingClientRect() { return { left: 0, right: 1000, top: 0, bottom: 200 }; }
  compareDocumentPosition(other) {
    const order = this.parent.children;
    return order.indexOf(other) > order.indexOf(this) ? 4 : 2;
  }
}

function strip(upload) {
  const root = new El("section", { "data-carousel": "", "data-action": "/action/", "data-csrf": "t", "data-selected-output": "o" });
  const list = new El("ol", {}, "jrc-media-items");
  root.append(list);
  if (upload) {
    root.append(new El("input", {"data-item-files": ""}), new El("button", {"data-item-add": ""}));
    root.jrcUploadNewVideo = upload;
  }
  const items = ["a", "b", "c"].map(id => {
    const row = new El("li", { "data-item": id }, "jrc-media-item");
    const link = new El("a", { "data-content-item-link": "" });
    const thumb = new El("span", {}, "jrc-media-thumb");
    thumb.append(new El("img"));
    link.append(thumb);
    const grip = new El("button", { "data-item-grip": "" }, "jrc-media-grip");
    const menu = new El("details", {}, "jrc-media-menu");
    menu.append(new El("summary"));
    row.append(link, grip, menu);
    list.append(row);
    return row;
  });
  const requests = [];
  const navigations = [];
  const flashes = [];
  let pointAt = null;
  const context = {
    console, URL, FormData, AbortController, CSS: { escape: value => value },
    Node: { DOCUMENT_POSITION_FOLLOWING: 4 },
    location: { href: "http://jrc.test/content/", replace: url => navigations.push(url) },
    fetch: async (url, init) => {
      requests.push({ url, order: init.body.getAll("order"), action: init.body.get("action") });
      return { status: 204 };
    },
    document: {
      querySelector: selector => (selector === "[data-carousel]" ? root : null),
      createElement: tag => new El(tag),
      addEventListener() {},
      elementFromPoint: () => pointAt,
    },
  };
  context.window = Object.assign(context, {
    addEventListener() {},
    jrcMedia: { bindMenus() {}, errorText: text => text },
    jrcUI: { message() {}, flash: message => flashes.push(message) },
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
  return { root, list, items, requests, navigations, flashes, fire, point: node => { pointAt = node; } };
}

const settle = () => new Promise(resolve => setTimeout(resolve, 0));

test("a touch tap on the preview, the menu or a link does not throw and starts no drag", () => {
  const { items, fire } = strip();
  const [first, second] = items;
  for (const target of [first.querySelector("img"), first.querySelector("summary"), second.querySelector("a")]) {
    assert.doesNotThrow(() => fire("pointerdown", target, { pointerType: "touch" }));
    fire("pointermove", target, { pointerType: "touch", clientX: 80 });
    assert.equal(first.hasAttribute("data-item-dragging") || second.hasAttribute("data-item-dragging"), false);
    assert.deepEqual(target.closest("[data-item]").querySelector(".jrc-media-thumb").captured, []);
    // The tap still opens the item: the click is not cancelled.
    assert.notEqual(fire("click", target).defaultPrevented, true);
  }
});

test("on touch the grip alone reorders and saves the new order", async () => {
  const { items, requests, fire, point } = strip();
  const [first, , third] = items;
  const grip = first.querySelector("[data-item-grip]");
  const down = fire("pointerdown", grip, { pointerType: "touch" });
  assert.equal(down.defaultPrevented, true);
  assert.deepEqual(grip.captured, [1]);
  point(third.querySelector("img"));
  fire("pointermove", grip, { pointerType: "touch", clientX: 300 });
  assert.equal(first.hasAttribute("data-item-dragging"), true);
  assert.equal(third.hasAttribute("data-item-drop"), true);
  fire("pointerup", grip, { pointerType: "touch", clientX: 300 });
  assert.equal(first.hasAttribute("data-item-dragging"), false);
  assert.equal(third.hasAttribute("data-item-drop"), false);
  await settle();
  assert.deepEqual(requests, [{ url: "/action/", action: "reorder", order: ["b", "c", "a"] }]);
});

test("a mouse may drag by the preview; a click after the drag does not open the item", async () => {
  const { items, requests, fire, point } = strip();
  const [first, second] = items;
  const image = second.querySelector("img");
  fire("pointerdown", image, { pointerType: "mouse" });
  assert.deepEqual(second.querySelector(".jrc-media-thumb").captured, [1]);
  point(first.querySelector("img"));
  fire("pointermove", image, { pointerType: "mouse", clientX: 200 });
  fire("pointerup", image, { pointerType: "mouse", clientX: 200 });
  assert.equal(fire("click", image).defaultPrevented, true);
  await settle();
  assert.deepEqual(requests.map(request => request.order), [["b", "a", "c"]]);
});

test("an interrupted new video opens the persisted item and version instead of dropping the tile", async () => {
  const upload = async () => {
    throw Object.assign(new Error("The connection was interrupted."), {
      upload: {item: "unfinished", version: "v1"},
    });
  };
  const {root, navigations, flashes} = strip(upload);
  await root.listeners["jrc-media:add"][0]({detail: [{name: "clip.mp4", type: "video/mp4"}]});
  assert.equal(navigations[0].searchParams.get("item"), "unfinished");
  assert.equal(navigations[0].searchParams.get("version"), "v1");
  assert.match(flashes[0].title, /connection was interrupted/);
});
