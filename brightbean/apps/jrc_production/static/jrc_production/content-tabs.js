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

    function markActive(tab) {
        for (const link of links) {
            const on = link.dataset.tabLink === tab;
            link.setAttribute("aria-selected", String(on));
            link.tabIndex = on ? 0 : -1;
        }
        revealActive();
    }
    // Arrow keys move focus. Enter or a click opens the section.
    wrapper.addEventListener("keydown", (event) => {
        const link = event.target.closest("[data-tab-link]");
        if (!link || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const index = links.indexOf(link);
        const target = event.key === "Home" ? links[0] : event.key === "End" ? links.at(-1)
            : links[(index + (event.key === "ArrowRight" ? 1 : -1) + links.length) % links.length];
        target.focus();
    });

    // P2-B51: on the New content page each section submits the form, which creates the content (no panel here).
    if (!holder) return;

    holder.addEventListener("click", async event => {
        const copy = event.target.closest("[data-copy-tab-link]");
        if (!copy) return;
        const label = copy.querySelector("[data-copy-tab-link-label]");
        const panel = holder.querySelector("[data-tab]");
        const url = new URL(location.href);
        if (panel && panel.dataset.tab) url.searchParams.set("tab", panel.dataset.tab);
        if (panel?.dataset.output) url.searchParams.set("output", panel.dataset.output);
        else if (panel?.dataset.tab !== "content") url.searchParams.delete("output");
        url.searchParams.delete("return");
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

    if (!window.fetch || !window.history || !history.pushState) return;
    const returnTo = document.querySelector("[data-detail-back]")?.dataset.returnTo;
    const outputTabs = wrapper.querySelectorAll("[data-output-tab]");
    function updateOutputLinks() {
        const output = holder.querySelector("[data-tab]")?.dataset.output;
        if (!output) return;
        for (const link of outputTabs) {
            const url = new URL(link.href);
            url.searchParams.set("output", output);
            link.href = url.href;
        }
    }

    function detailURL(url) {
        const target = new URL(url, location.href);
        if (returnTo) target.searchParams.set("return", returnTo);
        else target.searchParams.delete("return");
        return target.href;
    }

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
    // invalidates affected fragments and snapshots, including requests already in flight.
    const panels = new Map(), snapshots = new Map();
    let epoch = 0, warming = null, warmingTask = null, warmTimer = null, cacheBytes = 0;
    const CACHE_TTL = 45000, WRITE_IDLE = 8000;
    let writes = 0, warmAfter = 0;
    const fresh = value => value && performance.now() - value.loadedAt < CACHE_TTL;
    const keyOf = url => { const value = new URL(url, location.href); value.hash = ""; return value.href; };
    const nativeFetch = window.fetch.bind(window);
    const entry = async (url, signal = AbortSignal.timeout(15000)) => {
        const loadedAt = performance.now();
        const response = await nativeFetch(url, {
            credentials: "same-origin", cache: "no-store", signal, headers: {"X-JRC-Tab": "1", "X-Requested-With": "XMLHttpRequest", Accept: "text/html"},
        });
        if (!response.ok || response.redirected || !response.headers.get("X-JRC-Tab")) throw new Error("Tab unavailable");
        const html = await response.text();
        if (html.length > 1500000) throw new Error("Tab too large to preload");
        return {html, bytes: html.length, tab: response.headers.get("X-JRC-Tab"), loadedAt};
    };
    async function warm() {
        if (document.hidden || writes) return;
        if (performance.now() < warmAfter) { scheduleWarm(); return; }
        if (warming === epoch) return warmingTask;
        const generation = epoch; warming = generation;
        const current = holder.querySelector("[data-tab]")?.dataset.tab;
        const queue = [...links].sort((a, b) => Number(a.dataset.tabLink === current) - Number(b.dataset.tabLink === current))
            .map(link => keyOf(link.href));
        async function worker() {
            while (queue.length && generation === epoch) {
                const url = queue.shift();
                if (fresh(panels.get(url))) continue;
                evict(panels, url);
                try {
                    const panel = await entry(url);
                    if (generation !== epoch) return;
                    if (cacheBytes + panel.bytes > 8000000) continue;
                    panels.set(url, panel); cacheBytes += panel.bytes;
                    const parsed = new DOMParser().parseFromString(panel.html, "text/html");
                    const urls = [...parsed.querySelectorAll("#script-panel[data-url], [data-versions-url]")]
                        .map(node => keyOf(node.dataset.url || node.dataset.versionsUrl));
                    for (const target of urls) {
                        const loadedAt = performance.now();
                        const response = await nativeFetch(target, {credentials: "same-origin", cache: "no-store", headers: {"X-Requested-With": "XMLHttpRequest"}, signal: AbortSignal.timeout(15000)});
                        if (!response.ok || response.redirected) continue;
                        const text = await response.text();
                        if (text.length > 2500000) continue;
                        const data = JSON.parse(text);
                        if (generation === epoch && "can_edit" in data && cacheBytes + text.length <= 8000000) {
                            cacheBytes -= snapshots.get(target)?.bytes || 0;
                            snapshots.set(target, {data, bytes: text.length, loadedAt, tab: panel.tab}); cacheBytes += text.length;
                        }
                    }
                } catch { /* A failed speculative read never replaces the active panel. */ }
            }
        }
        warmingTask = Promise.all([worker(), worker()]);
        await warmingTask;
        if (generation === epoch) warming = null;
    }
    function evict(cache, key) {
        cacheBytes -= cache.get(key)?.bytes || 0;
        cache.delete(key);
    }
    function scheduleWarm() {
        clearTimeout(warmTimer);
        warmTimer = setTimeout(warm, Math.max(600, warmAfter - performance.now()));
    }
    function invalidate(tabs = null, {idle = false} = {}) {
        // DOM event listeners and callers without an explicit scope invalidate everything.
        if (!Array.isArray(tabs)) tabs = null;
        epoch += 1;
        for (const [key, value] of panels) if (!tabs || tabs.includes(value.tab)) evict(panels, key);
        for (const [key, value] of snapshots) if (!tabs || tabs.includes(value.tab)) evict(snapshots, key);
        if (idle) warmAfter = performance.now() + WRITE_IDLE;
        scheduleWarm();
    }
    function affectedTabs(input) {
        const path = new URL(typeof input === "string" || input instanceof URL ? input : input.url, location.href).pathname;
        if (/\/concept\/$/.test(path)) return ["concept", "history"];
        if (/\/script\/$/.test(path)) return ["script", "shotlist", "history"];
        if (/\/captions\/[^/]+\/autosave\/$/.test(path)) return ["caption", "approval", "publish", "history"];
        if (/\/versions\/[^/]+\/(action|name)\/$/.test(path)) {
            const tab = holder.querySelector("[data-tab]")?.dataset.tab;
            if (["concept", "script", "caption"].includes(tab)) {
                return tab === "caption" ? [tab, "approval", "publish", "history"] : [tab, "shotlist", "history"];
            }
        }
        return null; // Unknown writes can change permissions, outputs or the whole detail.
    }
    function beginWrite(tabs) { writes += 1; invalidate(tabs, {idle: true}); }
    function endWrite(tabs) { writes = Math.max(0, writes - 1); invalidate(tabs, {idle: true}); }
    // Invalidate before and after a write to reject both older and concurrent reads. No
    // speculative requests run during a write or until eight seconds after the last one.
    window.fetch = async function(input, options) {
        const method = (options?.method || input?.method || "GET").toUpperCase();
        const mutation = !["GET", "HEAD", "OPTIONS"].includes(method);
        const tabs = mutation ? affectedTabs(input) : null;
        if (mutation) beginWrite(tabs);
        try { return await nativeFetch(input, options); }
        finally { if (mutation) endWrite(tabs); }
    };
    // beforeRequest can be cancelled; beforeSend only fires for requests actually sent.
    document.addEventListener("htmx:beforeSend", event => {
        if (["POST", "PUT", "PATCH", "DELETE"].includes(event.detail?.requestConfig?.verb?.toUpperCase())) beginWrite(null);
    });
    document.addEventListener("htmx:afterRequest", event => {
        if (["POST", "PUT", "PATCH", "DELETE"].includes(event.detail?.requestConfig?.verb?.toUpperCase())) endWrite(null);
    });
    document.addEventListener("jrc:trash-changed", event => invalidate(event.detail?.type === "version"
        ? ["concept", "script", "caption", "shotlist", "approval", "publish", "history"] : null, {idle: true}));
    // Returning to the page rechecks permissions/data on the next switch, keeping unsaved text.
    document.addEventListener("visibilitychange", () => { if (!document.hidden) invalidate(); });
    window.addEventListener("focus", () => invalidate());

    let loading = null, showing = null, shownURL = detailURL(location.href);
    history.replaceState({jrcDetail: true}, "", shownURL);
    function show(url, options) {
        const request = loadPanel(url, options);
        showing = request;
        const clear = () => { if (showing === request) showing = null; };
        request.then(clear, clear);
        return request;
    }
    function clearPanelBusy() {
        holder.removeAttribute("aria-busy");
        holder.inert = false;
    }
    async function loadPanel(url, {push = false, focus = false, refresh = false, beforeSwap, navigateOnError = true} = {}) {
        url = detailURL(url);
        if (loading) loading.abort();
        const controller = new AbortController();
        loading = controller;
        const canLeave = refresh || !window.jrcAutosave || await window.jrcAutosave.canLeave();
        if (loading !== controller) return false;
        if (!canLeave) { loading = null; clearPanelBusy(); return false; }
        holder.setAttribute("aria-busy", "true");
        // The outgoing output is still visible during the fetch. Prevent new actions on it
        // after its leave guards have already accepted the navigation.
        holder.inert = !refresh;
        const key = keyOf(url);
        let panel = panels.get(key);
        if (panel && !fresh(panel)) {
            evict(panels, key);
            for (const [target, value] of snapshots) if (value.tab === panel.tab) evict(snapshots, target);
            panel = null;
        }
        if (!panel) {
            try { panel = await entry(url, AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])); }
            catch {
                if (loading !== controller) return false;
                loading = null;
                clearPanelBusy();
                if (refresh) throw new Error("The changes were saved, but the tab could not be updated.");
                if (navigateOnError) window.location.assign(url);
                else window.jrcUI.toast({title: "The tab could not be opened. Try again.", tone: "error"});
                return false;
            }
        }
        if (loading !== controller) return false;
        loading = null;
        if (beforeSwap && !beforeSwap()) {
            clearPanelBusy();
            return false;
        }
        const { html, tab } = panel;
        const old = holder.querySelector("[data-tab]");
        const strip = refresh ? old?.querySelector(".jrc-media-items") : null;
        document.dispatchEvent(new CustomEvent("jrc:panel-unload", {detail: {panel: holder, tab: old && old.dataset.tab}}));
        holder.innerHTML = html;
        const replacement = holder.querySelector("[data-tab]");
        if (strip && old.dataset.output === replacement?.dataset.output) {
            const nextStrip = replacement.querySelector(".jrc-media-items");
            if (nextStrip) nextStrip.scrollLeft = strip.scrollLeft;
        }
        runScripts(holder);
        updateOutputLinks();
        clearPanelBusy();
        markActive(tab);
        if (push) history.pushState({jrcDetail: true}, "", url);
        else if (refresh) history.replaceState(history.state, "", url);
        shownURL = url;
        document.dispatchEvent(new CustomEvent("jrc:panel-ready", {detail: {panel: holder, tab}}));
        if (focus) {
            const link = focus === true ? links.find((item) => item.dataset.tabLink === tab) : holder.querySelector(focus);
            if (link) link.focus();
        }
        scheduleWarm();
        return true;
    }
    async function refresh(url, options) {
        // A write may finish while a navigation confirmation is open. If the person
        // stays, show the saved data. If they leave, keep the newly opened panel.
        while (showing) await showing.catch(() => {});
        if (options?.beforeSwap && !options.beforeSwap()) return false;
        invalidate();
        return show(url, {...options, refresh: true});
    }

    const mediaTabs = new Set(["content", "approval", "publish", "history"]);
    const mediaBusy = () => holder.querySelector("[data-carousel]")?.jrcMediaBusy?.();
    let mediaRefreshPending = false, mediaRefreshRunning = false;
    async function refreshRestoredMedia() {
        if (mediaRefreshRunning) return;
        mediaRefreshRunning = true;
        try {
            while (mediaRefreshPending) {
                while (showing) await showing.catch(() => {});
                if (mediaBusy()) return;
                mediaRefreshPending = false;
                if (!mediaTabs.has(holder.querySelector("[data-tab]")?.dataset.tab)) return;
                try {
                    if (!(await refresh(shownURL, {beforeSwap: () => !mediaBusy()}))) mediaRefreshPending = true;
                } catch (error) {
                    window.jrcUI.toast({title: error.message, tone: "error"});
                }
            }
        } finally {
            mediaRefreshRunning = false;
        }
    }
    document.addEventListener("jrc:trash-changed", event => {
        if (event.detail?.type !== "media" || !event.detail.restored) return;
        mediaRefreshPending = true;
        refreshRestoredMedia();
    });
    holder.addEventListener("jrc:media-idle", refreshRestoredMedia);
    document.addEventListener("jrc:panel-ready", refreshRestoredMedia);

    window.jrcTabs = { show, invalidate, preload: warm, reload: () => { invalidate(); return show(location.href); }, refresh,
        readJSON: url => {
            const key = keyOf(url), cached = snapshots.get(key);
            if (fresh(cached)) return structuredClone(cached.data);
            evict(snapshots, key);
            return null;
        } };
    scheduleWarm();

    wrapper.addEventListener("click", (event) => {
        const link = event.target.closest("[data-tab-link]");
        if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        if (link.getAttribute("aria-selected") === "true" && !loading) return;
        show(new URL(link.getAttribute("href"), location.href).href, {push: true, focus: true});
    });
    holder.addEventListener("click", event => {
        const selectors = ["[data-output-link]", "[data-thumbnail-version]", "[data-content-item-link]", "[data-content-version-link]"];
        const link = event.target.closest(selectors.join(", "));
        if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        if (link.getAttribute("aria-current") === "page" && !loading &&
            !holder.querySelector('[data-video-channel]:not(.hidden) [data-video-back]')) return;
        const focus = selectors.find(selector => link.matches(selector));
        show(link.href, {push: true, focus: `${focus}[aria-current=page]`});
    });
    window.addEventListener("popstate", async (event) => {
        if (!event.state?.jrcDetail) return;
        const target = location.href;
        if (keyOf(shownURL) === keyOf(target) && !loading) return;
        const ok = await show(target);
        if (!ok && location.href === target) {
            // Staying on the open tab (unsaved changes kept): put its address back.
            history.pushState({jrcDetail: true}, "", shownURL);
        }
    });

    // Calendar links copied before output tabs identified their target only by its anchor.
    const initialURL = new URL(shownURL);
    const legacyOutput = initialURL.hash.match(/^#publish-output-([\da-f-]{36})$/i);
    if (initialURL.searchParams.get("tab") === "publish" && !initialURL.searchParams.has("output") && legacyOutput) {
        initialURL.searchParams.set("output", legacyOutput[1]);
        history.replaceState({jrcDetail: true}, "", initialURL);
        show(initialURL);
    }
})();
