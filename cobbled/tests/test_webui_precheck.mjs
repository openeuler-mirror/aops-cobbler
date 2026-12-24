import test from "node:test";
import assert from "node:assert/strict";
import { appState } from "../webui/js/state.js";
import { closeDrawer } from "../webui/js/ui.js";
import { render } from "../webui/js/views/hosts.js";

const { hosts } = appState;
const ctx = { syncPolling() {} };
const id = name => document.getElementById(name);
const items = [
    { host_id: "a", host_name: "first", bmc_ip: "10.0.0.1", status: 0 },
    { host_id: "b", host_name: "locked", bmc_ip: "10.0.0.2", status: 3 },
];
const partial = {
    shared_ok: true, summary: { total: 2, passed: 1, failed: 1, skipped: 0 },
    shared_checks: [{ key: "pxe_dir", status: "passed", message: "PXE 可用" },
        { key: "ip_pool", status: "warning", message: "余量不足" }],
    ip_pool: { available: 1 },
    hosts: [
        { ...items[0], result: "passed", bmc_check: "skipped", ip_source: "pool", planned_host_ip: "10.1.0.5" },
        { ...items[1], result: "failed", bmc_check: "unknown", reason: "装机中" },
    ],
};

// Minimal DOM for the view's delegated events, modal lifecycle and generated IDs.
function element(id) {
    return {
        id, focus() {}, dataset: {}, elements: { status: {} }, isConnected: true, textContent: "",
        set innerHTML(html) {
            this.html = html;
            for (const child of this.children || []) {
                child.isConnected = false;
                document.nodes.delete(child.id);
            }
            this.children = Array.from(html.matchAll(/\bid="([^"]+)"/g), ([, name]) => {
                const child = element(name);
                child.hidden = html.includes(`id="${name}" hidden`);
                child.disabled = html.includes(`id="${name}" disabled`);
                document.nodes.set(name, child);
                return child;
            });
            if (id === "mainPane") {
                document.getElementById("hostFilters").elements = { keyword: {}, status: {}, cleanup_state: {} };
            }
        },
        get innerHTML() { return this.html; },
        append(child) { this.lastChild = child; },
        replaceChildren() {}, querySelectorAll() { return []; },
        querySelector(selector) { return selector === '[type="submit"]' ? element() : document.getElementById(selector.slice(1)); },
        closest(selector) {
            if (selector === "button") return this;
            if (selector === "tr[data-index]") return { dataset: { index: 0 } };
            return null;
        },
        addEventListener(name, callback) { this[name + "Listener"] = callback; },
        showModal() { this.open = true; },
        close(value) { this.open = false; this.returnValue = value; this.closeListener?.(); },
    };
}

async function setup(t) {
    const calls = [];
    const replies = [];
    globalThis.document = {
        nodes: new Map(), body: element(), createElement: element,
        getElementById(name) { return this.nodes.get(name); },
        querySelector() { return null; },
    };
    for (const name of ["drawer", "drawerBody", "drawerTitle", "drawerBackdrop", "drawerCloseBtn",
        "toastStack"]) {
        document.nodes.set(name, element(name));
    }
    ctx.container = element("mainPane");
    t.mock.method(globalThis, "setTimeout", () => {});
    const resources = {
        queryISO: [{ iso_name: "server.iso", arch: "x86_64" }],
        queryKickstart: [{ ks_name: "base.ks" }],
        queryScript: [{ script_name: "post.sh" }],
        queryHosts: { code: 200, data: { host_infos: items, total_page: 1, total_count: items.length } },
    };
    t.mock.method(globalThis, "fetch", async (url, options) => {
        const path = url.split("/").pop();
        let body = resources[path];
        if (!body) {
            calls.push({ path, payload: JSON.parse(options.body), signal: options.signal });
            const reply = replies.shift();
            body = { code: 200, data: typeof reply === "function" ? await reply(options.signal) : reply };
        }
        return { status: 200, json: async () => body };
    });
    const original = globalThis.FormData;
    globalThis.FormData = class {
        constructor(form) { return form.elements.map(field => [field.name, field.value]); }
    };
    t.after(() => {
        closeDrawer();
        delete globalThis.document;
        globalThis.FormData = original;
    });
    await render(ctx);
    id("selectPage").onchange({ target: { checked: true } });
    assert.equal(id("batchInstall").disabled, false);
    await id("batchInstall").onclick();
    assert.match(id("drawerBody").innerHTML, /装机前检查/);
    const form = id("hostForm");
    const values = { iso_name: "server.iso", ks_name: "base.ks", script_name: "post.sh", install_rpm: "",
        gateway: "", reuse_host_ip: "", host_ip_0: "", host_ip_1: "10.1.0.4" };
    form.elements = [];
    for (const [name, value] of Object.entries(values)) {
        form.elements[name] = { name, value };
        form.elements.push(form.elements[name]);
    }
    form.elements.iso_name.selectedOptions = [{ dataset: { arch: "x86_64" } }];
    form.elements.reuse_host_ip.checked = true;
    const submit = () => form.onsubmit({ preventDefault() {} });
    return { calls, replies, form, submit };
}

test("mixed batch checks locked hosts, protects excluded static IPs and shows the live receipt", async t => {
    const { calls, replies, form, submit } = await setup(t);
    replies.push(partial, [{ bmc_ip: items[0].bmc_ip, result: "failed", reason: "地址已被占用" }]);
    await submit();
    assert.equal(calls[0].path, "precheckInstall");
    assert.deepEqual(calls[0].payload.host_list, [
        { host_id: "a", bmc_ip: "10.0.0.1", host_ip: "" },
        { host_id: "b", bmc_ip: "10.0.0.2", host_ip: "10.1.0.4" },
    ]);
    const { iso_name, ks_name, script_name } = calls[0].payload;
    assert.deepEqual([iso_name, ks_name, script_name], ["server", "base", "post"]);
    const pane = id("installPrecheckPane");
    assert.equal(pane.hidden, false);
    assert.equal(id("installFormPane").hidden, true);
    assert.equal(form.isConnected, true);
    for (const text of ["status-idle\">已跳过", "地址池可用 1", "PXE 可用", "余量不足", "仅安装通过检查的 1 台"]) {
        assert.ok(pane.innerHTML.includes(text), text);
    }
    await id("confirmInstall").onclick();
    assert.equal(calls[1].path, "autoInstall");
    assert.deepEqual(calls[1].payload.host_list, [{ host_id: "a", bmc_ip: "10.0.0.1", host_ip: "10.1.0.5" }]);
    assert.match(id("drawerBody").innerHTML, /处理结果[\s\S]*地址已被占用/);
});

test("drawer close aborts the active check and releases the write lock", async t => {
    const { calls, replies, submit } = await setup(t);
    replies.push(signal => new Promise((resolve, reject) => {
        signal.addEventListener("abort", () => reject(signal.reason));
    }));
    const pending = submit();
    assert.equal(hosts.writing, true);
    closeDrawer();
    assert.equal(calls[0].signal.aborted, true);
    await pending;
    assert.equal(hosts.writing, false);
});

test("back preserves the form, unchanged blur-change keeps snapshot, and edits invalidate results", async t => {
    const { form, submit, calls, replies } = await setup(t);
    for (const [index, event] of ["input", "change"].entries()) {
        replies.push(partial);
        await submit();
        const confirm = id("confirmInstall");
        assert.equal(confirm.disabled, false);
        // Delayed blur/change fired when hiding a focused input must not disable confirm.
        form[event + "Listener"]();
        assert.equal(confirm.disabled, false);
        form.elements.install_rpm.value = "vim" + index;
        form[event + "Listener"]();
        assert.equal(confirm.disabled, true);
        confirm.disabled = false;
        await confirm.onclick();
        id("editInstall").onclick();
        assert.equal(form.isConnected, true);
        assert.equal(id("installFormPane").hidden, false);
        assert.equal(id("installPrecheckPane").hidden, true);
        assert.equal(form.elements.host_ip_1.value, "10.1.0.4");
        form.elements.gateway.value = "10.1.0.1";
        form[event + "Listener"]();
        assert.equal(confirm.disabled, true);
        await confirm.onclick();
    }
    assert.deepEqual(calls.map(call => call.path), ["precheckInstall", "precheckInstall"]);
    assert.equal(calls[1].payload.gateway, "10.1.0.1");
});

test("recheck replaces blocked results and permits a fully passing batch", async t => {
    const { calls, replies, submit } = await setup(t);
    replies.push({ ...partial, shared_ok: false, ip_pool: null },
        { ...partial, summary: { total: 2, passed: 0, failed: 1, skipped: 1 },
            hosts: [{ ...items[0], result: "skipped" }, partial.hosts[1]] },
        { ...partial, summary: { total: 2, passed: 2, failed: 0, skipped: 0 },
            hosts: [partial.hosts[0], { ...items[1], result: "passed", ip_source: "explicit" }] });
    await submit();
    assert.equal(id("confirmInstall").disabled, true);
    await id("recheckInstall").onclick();
    assert.equal(id("confirmInstall").disabled, true);
    assert.match(id("installPrecheckPane").innerHTML, /（跳过 1 台）/);
    await id("recheckInstall").onclick();
    assert.equal(id("confirmInstall").disabled, false);
    assert.match(id("installPrecheckPane").innerHTML, /发起装机/);
    assert.deepEqual(calls.map(call => call.path), Array(3).fill("precheckInstall"));
});
