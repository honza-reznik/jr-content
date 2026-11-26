"use strict";

// Content detail tabs. P1-B31: scroll arrows on narrow screens. P2-B08: switching a tab loads only its
// panel from the server (``X-JRC-Tab: 1``), keeps the browser history (each tab has its own address,
// Back and Forward work) and runs the panel's scripts; "Copy link" copies the open tab's address.
(function () {
    const wrapper = document.querySelector("[data-content-tabs]");
    const holder = document.querySelector("[data-content-panel]");
    if (!wrapper) return;
    const scroller = wrapper.querySelector("[data-tabs-scroll]");
    const previous = wrapper.querySelector(".jrc-tabs-previous");
    const next = wrapper.querySelector(".jrc-tabs-next");
    const links = [...wrapper.querySelectorAll("[data-tab-link]")];
    const update = () => {
        previous.hidden = scroller.scrollLeft <= 1;
        next.hidden = scroller.scrollLeft + scroller.clientWidth >= scroller.scrollWidth - 1;
    };
    // Opening History changes only the horizontal position, without jumping the page.
    const revealActive = () => {
        const active = scroller.querySelector('[aria-selected="true"]');
        if (active) {
            const tab = active.getBoundingClientRect();
            const bounds = scroller.getBoundingClientRect();
            if (tab.left < bounds.left + 28 || tab.right > bounds.right - 28) {
                scroller.scrollLeft += tab.left - bounds.left - (bounds.width - tab.width) / 2;
            }
        }
        update();
    };
    previous.addEventListener("click", () => scroller.scrollBy({left: -scroller.clientWidth / 2, behavior: "smooth"}));
    next.addEventListener("click", () => scroller.scrollBy({left: scroller.clientWidth / 2, behavior: "smooth"}));
    scroller.addEventListener("scroll", update, {passive: true});
    new ResizeObserver(revealActive).observe(scroller);
    revealActive();

    const ACTIVE = ["border-accent-500", "text-accent-700"];
    const INACTIVE = ["border-transparent", "text-stone-500", "hover:text-stone-800"];
    function markActive(tab) {
        for (const link of links) {
            const on = link.dataset.tabLink === tab;
            link.setAttribute("aria-selected", String(on));
            link.classList.remove(...(on ? INACTIVE : ACTIVE));
            link.classList.add(...(on ? ACTIVE : INACTIVE));
        }
        revealActive();
    }
    const tabOf = (url) => new URL(url, location.href).searchParams.get("tab") || "";

    // Copy link: the address of the tab that is open now, absolute, as it can be pasted anywhere.
    const copy = document.querySelector("[data-copy-tab-link]");
    if (copy) copy.addEventListener("click", async () => {
        const label = copy.querySelector("[data-copy-tab-link-label]");
        const panel = holder && holder.querySelector("[data-tab]");
        const url = new URL(location.href);
        if (panel && panel.dataset.tab) url.searchParams.set("tab", panel.dataset.tab);
        url.hash = "";
        let copied = false;
        try {
            if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(url.href); copied = true; }
        } catch { /* fallback below */ }
        if (!copied) {
            const area = document.createElement("textarea");
            area.value = url.href;
            area.style.cssText = "position:fixed;left:0;top:0;opacity:0";
            document.body.append(area);
            area.select();
            try { copied = document.execCommand("copy"); } catch { copied = false; }
            area.remove();
            copy.focus();
        }
        copy.dataset.copied = copied ? url.href : "";
        label.textContent = copied ? "Link copied" : "Copy failed";
        copy.setAttribute("aria-label", copied ? "Link to this tab copied" : "Copying the link failed");
        clearTimeout(copy.resetTimer);
        copy.resetTimer = setTimeout(() => { label.textContent = "Copy link"; copy.setAttribute("aria-label", "Copy link to this tab"); }, 2500);
    });

    if (!holder || !window.fetch || !window.history || !history.pushState) return;

    // Scripts inserted as HTML do not run: recreate them. Classic scripts run again for the new panel;
    // an ES module runs once per page and mounts itself on "jrc:panel-ready" (jrc_texts/dist/script.js).
    const modules = new Set([...document.querySelectorAll('script[type="module"][src]')].map((script) => script.src));
    function runScripts(container) {
        for (const old of [...container.querySelectorAll("script")]) {
            const isModule = old.type === "module";
            if (isModule && modules.has(old.src)) { old.remove(); continue; }
            const script = document.createElement("script");
            for (const attribute of old.attributes) script.setAttribute(attribute.name, attribute.value);
            if (!old.src) script.textContent = old.textContent;
            if (isModule) modules.add(old.src);
            // Classic scripts keep their order, as in a page load.
            if (!isModule && old.src) script.async = false;
            old.replaceWith(script);
        }
    }

    // Only in-memory, per detail page. At most two background reads at once. A mutation
    // invalidates both fragments and text snapshots, including requests already in flight.
    const panels = new Map(), snapshots = new Map();
    let epoch = 0, warming = null, warmingTask = null, warmTimer = null, cacheBytes = 0;
    const keyOf = url => { const value = new URL(url, location.href); value.hash = ""; return value.href; };
    const nativeFetch = window.fetch.bind(window);
    const entry = async (url, signal = AbortSignal.timeout(15000)) => {
        const response = await nativeFetch(url, {
            credentials: "same-origin", cache: "no-store", signal, headers: {"X-JRC-Tab": "1", "X-Requested-With": "XMLHttpRequest", Accept: "text/html"},
        });
        if (!response.ok || response.redirected || !response.headers.get("X-JRC-Tab")) throw new Error("Tab unavailable");
        const html = await response.text();
        if (html.length > 1500000) throw new Error("Tab too large to preload");
        return {html, bytes: html.length, tab: response.headers.get("X-JRC-Tab")};
    };
    async function warm() {
        if (document.hidden) return;
        if (warming === epoch) return warmingTask;
        const generation = epoch; warming = generation;
        const current = holder.querySelector("[data-tab]")?.dataset.tab;
        const queue = [...links].sort((a, b) => Number(a.dataset.tabLink === current) - Number(b.dataset.tabLink === current))
            .map(link => keyOf(link.href));
        async function worker() {
            while (queue.length && generation === epoch) {
                const url = queue.shift();
                if (panels.has(url)) continue;
                try {
                    const panel = await entry(url);
                    if (generation !== epoch) return;
                    if (cacheBytes + panel.bytes > 8000000) continue;
                    panels.set(url, panel); cacheBytes += panel.bytes;
                    const parsed = new DOMParser().parseFromString(panel.html, "text/html");
                    const urls = [...parsed.querySelectorAll("#script-panel[data-url], [data-versions-url]")]
                        .map(node => keyOf(node.dataset.url || node.dataset.versionsUrl));
                    for (const target of urls) {
                        const response = await nativeFetch(target, {credentials: "same-origin", cache: "no-store", headers: {"X-Requested-With": "XMLHttpRequest"}, signal: AbortSignal.timeout(15000)});
                        if (!response.ok || response.redirected) continue;
                        const text = await response.text();
                        if (text.length > 2500000) continue;
                        const data = JSON.parse(text);
                        if (generation === epoch && "can_edit" in data && cacheBytes + text.length <= 8000000) {
                            cacheBytes -= snapshots.get(target)?.bytes || 0;
                            snapshots.set(target, {data, bytes: text.length}); cacheBytes += text.length;
                        }
                    }
                } catch { /* A failed speculative read never replaces the active panel. */ }
            }
        }
        warmingTask = Promise.all([worker(), worker()]);
        await warmingTask;
        if (generation === epoch) warming = null;
    }
    function scheduleWarm() { clearTimeout(warmTimer); warmTimer = setTimeout(warm, 600); }
    function invalidate() {
        epoch += 1; panels.clear(); snapshots.clear(); cacheBytes = 0; scheduleWarm();
    }
    // Covers autosave, menus, inline header edits, uploads and other fetch-based writers.
    window.fetch = async function(input, options) {
        const method = (options?.method || input?.method || "GET").toUpperCase();
        const mutation = !["GET", "HEAD", "OPTIONS"].includes(method);
        if (mutation) invalidate();
        try { return await nativeFetch(input, options); }
        finally { if (mutation) invalidate(); }
    };
    document.addEventListener("htmx:beforeRequest", event => {
        if (event.detail?.requestConfig?.verb?.toUpperCase() !== "GET") invalidate();
    });
    document.addEventListener("htmx:afterRequest", event => {
        if (event.detail?.requestConfig?.verb?.toUpperCase() !== "GET") invalidate();
    });
    document.addEventListener("jrc:trash-changed", invalidate);
    // A page returning from background must re-check permissions and current values.
    document.addEventListener("visibilitychange", () => { if (!document.hidden) invalidate(); });

    let loading = null;
    async function show(url, {push = false, focus = false} = {}) {
        if (loading) loading.abort();
        const controller = new AbortController();
        loading = controller;
        if (!(window.jrcAutosave ? await window.jrcAutosave.canLeave() : true)) { loading = null; return false; }
        if (loading !== controller) return false;
        holder.setAttribute("aria-busy", "true");
        let panel = panels.get(keyOf(url));
        if (!panel) {
            try { panel = await entry(url, AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])); }
            catch {
                if (loading !== controller) return false;
                loading = null; window.location.assign(url); return false;
            }
        }
        if (loading !== controller) return false;
        loading = null;
        const { html, tab } = panel;
        const old = holder.querySelector("[data-tab]");
        document.dispatchEvent(new CustomEvent("jrc:panel-unload", {detail: {panel: holder, tab: old && old.dataset.tab}}));
        holder.innerHTML = html;
        runScripts(holder);
        holder.removeAttribute("aria-busy");
        markActive(tab);
        if (push) history.pushState({jrcTab: tab}, "", url);
        document.dispatchEvent(new CustomEvent("jrc:panel-ready", {detail: {panel: holder, tab}}));
        if (focus) {
            const link = links.find((item) => item.dataset.tabLink === tab);
            if (link) link.focus();
        }
        scheduleWarm();
        return true;
    }
    window.jrcTabs = { show, invalidate, preload: warm, reload: () => { invalidate(); return show(location.href); },
        readJSON: url => { const cached = snapshots.get(keyOf(url)); return cached ? structuredClone(cached.data) : null; } };
    scheduleWarm();

    const current = holder.querySelector("[data-tab]");
    history.replaceState({jrcTab: current ? current.dataset.tab : tabOf(location.href)}, "", location.href);
    wrapper.addEventListener("click", (event) => {
        const link = event.target.closest("[data-tab-link]");
        if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        if (link.getAttribute("aria-selected") === "true" && !loading) return;
        show(new URL(link.getAttribute("href"), location.href).href, {push: true, focus: true});
    });
    // Arrow keys move between tabs (the WAI-ARIA tabs pattern); Enter or a click opens one.
    wrapper.addEventListener("keydown", (event) => {
        const link = event.target.closest("[data-tab-link]");
        if (!link || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const index = links.indexOf(link);
        const target = event.key === "Home" ? links[0] : event.key === "End" ? links.at(-1)
            : links[(index + (event.key === "ArrowRight" ? 1 : -1) + links.length) % links.length];
        target.focus();
    });
    window.addEventListener("popstate", async (event) => {
        if (!event.state || !("jrcTab" in event.state)) return;
        const shown = holder.querySelector("[data-tab]");
        const target = location.href;
        if (shown && shown.dataset.tab === event.state.jrcTab) return;
        const ok = await show(target);
        if (!ok && location.href === target && shown) {
            // Staying on the open tab (unsaved changes kept): put its address back.
            history.pushState({jrcTab: shown.dataset.tab}, "", `${location.pathname}?tab=${encodeURIComponent(shown.dataset.tab)}`);
        }
    });
})();
