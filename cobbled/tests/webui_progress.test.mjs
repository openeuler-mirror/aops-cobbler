import test from "node:test";
import assert from "node:assert/strict";
import { setImmediate } from "node:timers/promises";
import { createInstallProgress } from "../webui/js/install_progress.js";
import { render, silentRefresh, unmount } from "../webui/js/views/hosts.js";
import { closeDrawer } from "../webui/js/ui.js";
import { queryInstallLog } from "../webui/js/api.js";

const snapshot = (round = "a", status = 3, mode = "active", cleanup = "none") => ({
    host_id: "host", installation_round: round, status, cleanup: { state: cleanup },
    stages: [{ stage: "pxe_reboot_sent", state: "done", label: "PXE" }],
    log_view_enabled: mode !== "disabled", log_meta: { state: mode },
});
const chunk = (content, extra = {}) => ({
    installation_round: "a", log_state: "active", file_token: "1:2", next_offset: 12, content, ...extra,
});
const id = name => document.getElementById(name);

// Only the DOM operations used by the drawer and the log stream.
function element() {
    const selectors = new Map();
    return {
        children: [], dataset: {}, value: "", scrollTop: 0, scrollHeight: 100, clientHeight: 20,
        classList: { toggle() {} }, elements: { keyword: {}, status: {}, cleanup_state: {} },
        set innerHTML(html) {
            this.html = html;
            selectors.clear();
            for (const [, key] of html.matchAll(/\bid="([^"]+)"/g)) document.nodes.set(key, element(key));
        },
        get innerHTML() { return this.html; },
        querySelector(selector) {
            if (!selectors.has(selector)) selectors.set(selector, element(selector));
            return selectors.get(selector);
        },
        querySelectorAll() { return []; },
        append(child) {
            if (child.fragment) child.children.forEach(node => this.append(node));
            else {
                this.children.push(child);
                child.remove = () => this.children.splice(this.children.indexOf(child), 1);
            }
        },
        replaceChildren() { this.children = []; },
        showModal() { this.open = true; },
        close() { this.open = false; },
    };
}

function setup(t) {
    const timers = new Map();
    const listeners = new Set();
    const calls = [];
    const progress = [];
    const logs = [];
    const hosts = [];
    globalThis.document = {
        nodes: new Map(), body: element(), createElement: element,
        createDocumentFragment: () => ({ ...element(), fragment: true }),
        getElementById(key) { return this.nodes.get(key); },
        querySelector() { return null; },
        addEventListener(event, handler) { assert.equal(event, "visibilitychange"); listeners.add(handler); },
        removeEventListener(event, handler) { listeners.delete(handler); },
    };
    t.mock.method(globalThis, "setTimeout", (fn, delay) => {
        timers.set(fn, delay);
        return fn;
    });
    t.mock.method(globalThis, "clearTimeout", fn => timers.delete(fn));
    t.mock.method(globalThis, "fetch", async (url, options) => {
        assert.equal(options.method, "POST");
        const action = url.slice("/cobbler/".length);
        calls.push({ action, body: JSON.parse(options.body), signal: options.signal });
        const data = action === "queryHosts" ? { host_infos: hosts, total_count: hosts.length, total_page: 1 }
            : await (action === "queryInstallProgress" ? progress : logs).shift();
        return { status: 200, json: async () => ({ code: 200, data }) };
    });
    const panel = element();
    let controller;
    t.after(() => {
        controller?.destroy();
        closeDrawer();
        unmount();
        delete globalThis.document;
    });
    return {
        calls, progress, logs, timers, hosts, listeners,
        find: key => panel.querySelector(".install-" + key),
        async start() {
            controller = createInstallProgress(panel, "host", () => {});
            controller.setActive(true);
            await setImmediate();
        },
        async tick(delay) {
            const fn = [...timers.keys()].find(key => timers.get(key) === delay);
            assert.ok(fn, "missing timer " + delay);
            timers.delete(fn);
            fn();
            await setImmediate();
        },
        visibility(hidden) {
            document.hidden = hidden;
            listeners.forEach(fn => fn());
        },
    };
}

test("disabled logs never poll during installation or cleanup retries", async t => {
    const s = setup(t);
    s.progress.push(snapshot("a", 3, "disabled"), snapshot("a", 1, "disabled", "pending"),
        snapshot("a", 1, "disabled", "done"));
    await s.start();
    assert.match(s.find("message").textContent, /未启用/);
    await s.tick(3000);
    await s.tick(5000);
    assert.equal(s.timers.size, 0);
    assert.deepEqual(s.calls.map(c => c.action), Array(3).fill("queryInstallProgress"));
});

test("visibility aborts both requests and stale resolutions cannot overwrite a new round", async t => {
    const s = setup(t);
    const oldLog = Promise.withResolvers();
    const oldProgress = Promise.withResolvers();
    const fresh = Promise.withResolvers();
    s.progress.push(snapshot(), oldProgress.promise, fresh.promise);
    s.logs.push(chunk("first"), oldLog.promise, chunk("new", { installation_round: "b" }));
    await s.start();
    await s.tick(2000);
    await s.tick(3000);
    assert.equal(s.timers.size, 0);
    s.visibility(true);
    assert.ok(s.calls.slice(-2).every(c => c.signal.aborted));
    s.visibility(false);
    assert.equal(s.calls.at(-1).action, "queryInstallProgress");
    fresh.resolve(snapshot("b"));
    await setImmediate();
    assert.deepEqual(s.calls.at(-1).body, { host_id: "host", expected_round_id: "b" });
    oldProgress.resolve(snapshot());
    oldLog.resolve(chunk("stale"));
    await setImmediate();
    assert.deepEqual(s.find("lines").children.map(n => n.textContent), ["new"]);
});

for (const flag of ["round_mismatch", "truncated"]) {
    test(flag + " clears displayed lines and cursor before reloading", async t => {
        const s = setup(t);
        const fresh = Promise.withResolvers();
        s.progress.push(snapshot(), fresh.promise);
        s.logs.push(chunk("old"), chunk("discard", { [flag]: true }), chunk("fresh"));
        await s.start();
        await s.tick(2000);
        assert.equal(s.find("lines").children.length, 0);
        fresh.resolve(snapshot());
        await setImmediate();
        assert.deepEqual(s.calls.at(-1).body, { host_id: "host", expected_round_id: "a" });
        assert.equal(s.find("lines").children[0].textContent, "fresh");
    });
}

test("incremental partial lines, cap, local filter, scroll lock and clear", async t => {
    const s = setup(t);
    s.progress.push(snapshot());
    s.logs.push(chunk("line\n".repeat(4999) + "hel"), chunk("lo\nnext\n"), chunk("later"));
    await s.start();
    const box = s.find("lines");
    const retained = box.children[1];
    box.scrollTop = 12;
    box.onscroll();
    s.find("search").value = "hello";
    s.find("search").oninput();
    await s.tick(2000);
    assert.equal(box.children.length, 5000);
    assert.equal(box.children[0], retained);
    assert.equal(s.find("trim").hidden, false);
    assert.deepEqual(box.children.filter(n => !n.hidden).map(n => n.textContent), ["hello"]);
    assert.equal(box.scrollTop, 12);
    s.find("pause").onclick();
    assert.equal(box.scrollTop, 100);
    s.find("clear").onclick();
    assert.equal(box.children.length, 0);
    await s.tick(2000);
    assert.equal(s.calls.at(-1).body.offset, 12);
    assert.equal(box.children[0].textContent, "later");
});

test("finished round drains remaining bytes then stops", async t => {
    const s = setup(t);
    s.progress.push(snapshot("a", 1));
    s.logs.push(chunk("one\n", { has_more: true }), chunk("two"));
    await s.start();
    await s.tick(0);
    assert.equal(s.timers.size, 0);
    assert.equal(s.find("lines").children.length, 2);
    assert.equal(s.calls.at(-1).body.expected_file_token, "1:2");
    s.logs.push(chunk(""));
    await queryInstallLog({ host_id: "host", expected_file_token: null, offset: 0, limit: 4 });
    assert.deepEqual(s.calls.at(-1).body, { host_id: "host", offset: 0, limit: 4 });
});

test("waiting hints and manual recovery after log errors", async t => {
    const s = setup(t);
    s.progress.push(snapshot("a", 3, "stale"), snapshot(), snapshot());
    s.logs.push(chunk("", { log_state: "waiting" }), chunk("", { log_state: "error" }), chunk("ok"));
    await s.start();
    assert.match(s.find("summary").innerHTML, /等待完成回调.*等待 Anaconda 日志/);
    assert.match(s.find("message").textContent, /TCP 514/);
    assert.deepEqual([...s.timers.values()], [3000, 3000]);
    await s.tick(3000);
    await s.tick(3000);
    assert.equal(s.find("retry").hidden, false);
    assert.equal(s.timers.size, 1);
    s.find("retry").onclick();
    await setImmediate();
    assert.equal(s.find("lines").children[0].textContent, "ok");
});

test("silent host refresh preserves progress DOM, search and scroll, tab and unmount stop polls", async t => {
    const s = setup(t);
    for (const key of ["drawer", "drawerBody", "drawerTitle", "drawerBackdrop", "drawerCloseBtn",
        "confirmDialog", "toastStack"]) document.nodes.set(key, element(key));
    const ctx = { container: element(), syncPolling() {} };
    s.hosts.push({ host_id: "host", host_name: "before", status: 3 });
    s.progress.push(snapshot(), snapshot());
    s.logs.push(chunk("line"), chunk("more"));
    await render(ctx);
    const button = { dataset: { action: "detail" } };
    id("hostRows").onclick({ target: { closest: selector => ({
        "tr[data-index]": { dataset: { index: 0 } }, button,
    })[selector] } });
    await setImmediate();
    const panel = id("hostDetailProgress");
    assert.equal(panel.hidden, false);
    panel.querySelector(".install-search").value = "needle";
    panel.querySelector(".install-lines").scrollTop = 34;
    s.hosts[0] = { ...s.hosts[0], host_name: "after" };
    await silentRefresh(ctx);
    assert.match(id("hostDetail").innerHTML, /after/);
    assert.equal(id("hostDetailProgress"), panel);
    assert.equal(panel.querySelector(".install-search").value, "needle");
    assert.equal(panel.querySelector(".install-lines").scrollTop, 34);
    id("basicTab").onclick();
    assert.equal(s.timers.size, 0);
    id("progressTab").onclick();
    unmount();
    assert.ok(s.calls.at(-1).signal.aborted);
    assert.equal(s.listeners.size, 0);
});

test("cleanup snapshots do not restart a drained log stream", async t => {
    const s = setup(t);
    s.progress.push(snapshot(), snapshot("a", 1, "active", "pending"), snapshot("a", 1, "active", "done"));
    s.logs.push(chunk("one\n"), chunk("two\n", { has_more: true }), chunk("three"));
    await s.start();
    await s.tick(2000);
    await s.tick(3000);
    await s.tick(2000);
    assert.deepEqual([...s.timers.values()], [5000]);
    await s.tick(5000);
    assert.equal(s.calls.filter(c => c.action === "queryInstallLog").length, 3);
    assert.equal(s.timers.size, 0);
});

test("status leaving 3 drains final logs even when previous cursor had has_more false", async t => {
    const s = setup(t);
    s.progress.push(snapshot(), snapshot("a", 1, "active", "pending"), snapshot("a", 1, "active", "done"));
    s.logs.push(chunk("one\n", { has_more: false }), chunk("final"));
    await s.start();
    await s.tick(3000);
    assert.deepEqual([...s.timers.values()].sort((a, b) => a - b), [2000, 5000]);
    await s.tick(2000);
    assert.deepEqual(s.find("lines").children.map(n => n.textContent), ["one", "final"]);
    assert.deepEqual([...s.timers.values()], [5000]);
    await s.tick(5000);
    assert.equal(s.calls.filter(c => c.action === "queryInstallLog").length, 2);
    assert.equal(s.timers.size, 0);
});

test("status leaving 3 while a log poll is in flight triggers one follow-up tail read", async t => {
    const s = setup(t);
    const inflight = Promise.withResolvers();
    s.progress.push(snapshot(), snapshot("a", 1, "active", "none"));
    s.logs.push(chunk("one\n", { has_more: false }), inflight.promise, chunk("final", { has_more: false }));
    await s.start();
    await s.tick(2000);
    await s.tick(3000);
    inflight.resolve(chunk("mid\n", { has_more: false }));
    await setImmediate();
    assert.deepEqual([...s.timers.values()], [0]);
    await s.tick(0);
    assert.deepEqual(s.find("lines").children.map(n => n.textContent), ["one", "mid", "final"]);
    assert.equal(s.calls.filter(c => c.action === "queryInstallLog").length, 3);
    assert.equal(s.timers.size, 0);
});

test("status leaving 3 with waiting log meta stops polling", async t => {
    const s = setup(t);
    s.progress.push(snapshot("a", 3, "waiting"), snapshot("a", 1, "waiting", "none"));
    s.logs.push(chunk("", { log_state: "waiting" }));
    await s.start();
    await s.tick(3000);
    assert.equal(s.calls.filter(c => c.action === "queryInstallLog").length, 1);
    assert.equal(s.timers.size, 0);
});
