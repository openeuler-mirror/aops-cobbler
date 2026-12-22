import test from "node:test";
import assert from "node:assert/strict";
import { appState, getBmcPowerMode, isPowerControlDisabled } from "../webui/js/state.js";
import { closeDrawer, formatDateTime } from "../webui/js/ui.js";
import { render, silentRefresh, onHealthChange } from "../webui/js/views/hosts.js";

const { hosts } = appState;
const host = { host_id: "a", host_name: "node", bmc_ip: "10.0.0.1", status: 0 };
const second = { ...host, host_id: "b", host_name: "other" };
const reading = { host_id: "a", bmc_check: "passed", power_state: "on", result: "succeed" };
const accepted = { host_id: "a", result: "accepted", power_state: "on" };
const ctx = { syncPolling() {} };
const id = name => document.getElementById(name);
const drawer = () => id("drawerBody").innerHTML;
const selectAll = () => id("selectPage").onchange({ target: { checked: true } });

function mode(bmc_power_mode) {
    appState.health.snapshot = { data: { bmc_power_mode } };
    onHealthChange(ctx);
}

// Minimal DOM for the view's delegated events, modal lifecycle and generated IDs.
function element(id) {
    return {
        id, dataset: {}, elements: { status: {} }, isConnected: true, textContent: "",
        set innerHTML(html) {
            this.html = html;
            for (const child of this.children || []) {
                child.isConnected = false;
                document.nodes.delete(child.id);
            }
            this.children = Array.from(html.matchAll(/\bid="([^"]+)"/g), ([, name]) => {
                const child = element(name);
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
        querySelector(selector) { return selector === '[type="submit"]' ? element() : null; },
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

function click(action, container = "hostRows") {
    const target = element();
    target.dataset.action = action;
    assert.ok(id(container).innerHTML.includes(`data-action="${action}"`));
    return id(container).onclick({ target });
}

async function setup(t, items = [host], powerMode = "control") {
    const calls = [];
    const replies = [];
    globalThis.document = {
        nodes: new Map(), body: element(), createElement: element,
        getElementById(name) { return this.nodes.get(name); },
        querySelector() { return null; },
    };
    for (const name of ["drawer", "drawerBody", "drawerTitle", "drawerBackdrop", "drawerCloseBtn",
        "confirmDialog", "confirmSubmit", "confirmTitle", "confirmMessage", "confirmBackdrop", "toastStack"]) {
        document.nodes.set(name, element(name));
    }
    ctx.container = element("mainPane");
    t.mock.method(globalThis, "setTimeout", () => {});
    t.mock.method(globalThis, "fetch", async (url, options) => {
        calls.push([url, options.method, JSON.parse(options.body)]);
        const data = url === "/cobbler/queryHosts"
            ? { host_infos: items, total_page: 1, total_count: items.length }
            : await replies.shift();
        if (data instanceof Error) throw data;
        return { status: 200, json: async () => ({ code: 200, data }) };
    });
    t.after(() => { closeDrawer(); delete globalThis.document; });
    hosts.powerCache.clear();
    mode(powerMode);
    await render(ctx);
    return { calls, replies };
}

test("health switches headers, row, detail and batch actions without probing during polling", async t => {
    const { calls } = await setup(t, [host], "off");
    selectAll();
    click("detail");
    for (const value of [undefined, "invalid", "query", "control", "off"]) {
        mode(value);
        const hidden = !["query", "control"].includes(value);
        assert.equal(getBmcPowerMode(), hidden ? "off" : value);
        for (const name of ["bmcHeader", "powerHeader"]) assert.equal(id(name).hidden, hidden);
        for (const name of ["hostRows", "hostDetail", "batchPower"]) {
            const html = id(name).innerHTML;
            assert.equal(html.includes("检测 BMC"), !hidden);
            assert.equal(html.includes("刷新电源状态"), !hidden);
            assert.equal(html.includes("强制重启"), value === "control");
            if (name !== "batchPower") assert.equal(html.includes("未检测"), !hidden);
        }
        await silentRefresh(ctx);
    }
    assert.ok(calls.every(([url]) => url === "/cobbler/queryHosts"));
});

test("single and batch probes cache both readings and display their timestamps", async t => {
    const { calls, replies } = await setup(t, [host, second], "query");
    replies.push([reading], [reading, { host_id: "b", bmc_check: "failed", power_state: "unknown" }]);
    await click("power_query");
    assert.equal(hosts.powerCache.size, 1);
    assert.equal(hosts.powerCache.get("a").power_state, "on");
    selectAll();
    await click("power_refresh", "batchPower");
    assert.deepEqual(calls.slice(1), [["a"], ["a", "b"]].map(ids =>
        ["/cobbler/queryPowerStatus", "POST", { host_list: ids.map(host_id => ({ host_id })) }]));
    const html = id("hostRows").innerHTML;
    for (const key of ["a", "b"]) {
        const { checked_at } = hosts.powerCache.get(key);
        assert.ok(checked_at && html.includes(formatDateTime(checked_at)));
    }
    assert.match(html, /检测通过[\s\S]*已开机/);
    assert.match(html, /检测失败/);
    assert.doesNotMatch(html, /离线/);
});

test("oversized batches stop before query or control", async t => {
    const { calls } = await setup(t, Array.from({ length: 11 }, (_, i) => ({ ...host, host_id: String(i) })));
    selectAll();
    for (const action of ["power_query", "power_on"]) {
        click(action, "batchPower");
        assert.match(id("toastStack").lastChild.textContent, /分批.*10/);
    }
    assert.equal(calls.length, 1);
    assert.equal(appState.drawer.open, false);
});

test("batch disables only unanimously ineligible actions and identifies skipped hosts", async t => {
    const { calls } = await setup(t, [host, { ...second, status: 3 },
        { ...host, host_id: "c", cleanup: { state: "pending" } }]);
    hosts.powerCache.set("a", reading);
    selectAll();
    assert.match(id("batchPower").innerHTML, /power_on" disabled/);
    assert.doesNotMatch(id("batchPower").innerHTML, /power_soft" disabled/);
    for (const action of ["power_soft", "power_reset", "power_off"]) {
        assert.ok(isPowerControlDisabled(host, { power_state: "off" }, action));
    }
    click("power_soft", "batchPower");
    assert.match(drawer(), /3 台主机执行正常关机/);
    assert.match(drawer(), /node[\s\S]*10\.0\.0\.1/);
    assert.equal(drawer().match(/将被跳过/g).length, 2);
    id("cancelPower").onclick();
    assert.equal(calls.length, 1);
});

for (const action of ["power_off", "power_reset"]) {
    test(`${action} requires a second confirmation and respects cancellation`, async t => {
        const { calls, replies } = await setup(t);
        click(action);
        assert.match(drawer(), /数据丢失/);
        const cancel = id("submitPower").onclick();
        assert.match(id("confirmSubmit").className, /danger/);
        id("confirmDialog").close("cancel");
        await cancel;
        assert.equal(calls.length, 1);
        replies.push([accepted]);
        const submit = id("submitPower").onclick();
        id("confirmDialog").close("confirm");
        await submit;
        assert.deepEqual(calls[1], ["/cobbler/controlPower", "POST", { host_list: [{ host_id: "a" }], action }]);
        if (action === "power_reset") assert.match(drawer(), /复位命令已受理，请核实系统启动情况/);
        else assert.match(drawer(), /刷新状态/);
    });
}

test("in-flight lock, per-host outcomes and fresh readings only for accepted hosts", async t => {
    const { calls, replies } = await setup(t, [host, second]);
    hosts.powerCache.set("a", reading);
    selectAll();
    click("power_soft", "batchPower");
    const pending = Promise.withResolvers();
    replies.push(pending.promise);
    const button = id("submitPower");
    const submit = button.onclick();
    assert.ok(button.disabled && hosts.writing);
    await button.onclick();
    assert.equal(calls.length, 2);
    pending.resolve([accepted, { host_id: "b", result: "skipped", reason: "正在装机" }]);
    await submit;
    assert.equal(hosts.powerCache.has("a"), false);
    assert.match(drawer(), /已受理 1 · 已跳过 1 · 失败 0 · 结果未知 0/);
    assert.match(drawer(), /操作前状态[\s\S]*已开机[\s\S]*正在装机/);
    assert.match(drawer(), /确认主机已关机后再开始装机/);
    assert.doesNotMatch(id("hostRows").innerHTML, /已开机/);
    replies.push([{ ...reading, power_state: "off" }]);
    await id("verifyPower").onclick();
    assert.deepEqual(calls[2][2].host_list, [{ host_id: "a" }]);
    assert.match(id("verifiedPower").innerHTML, /最新电源状态[\s\S]*已关机/);
    assert.match(id("hostRows").innerHTML, /已关机/);
});

test("lost control response offers only a read-only verification", async t => {
    const { calls, replies } = await setup(t);
    replies.push(new Error("lost"), [reading]);
    click("power_on");
    await id("submitPower").onclick();
    assert.match(drawer(), /可能已下发[\s\S]*查询核实/);
    assert.equal(drawer().match(/<button/g).length, 1);
    assert.doesNotMatch(drawer(), /重试|submitPower/);
    await id("verifyPower").onclick();
    assert.deepEqual(calls.slice(1).map(([url]) => url), ["/cobbler/controlPower", "/cobbler/queryPowerStatus"]);
    assert.match(id("verifiedPower").innerHTML, /已开机/);
});

test("successful edit and deletion invalidate only affected cache entries", async t => {
    const { calls } = await setup(t);
    hosts.powerCache.set("a", reading);
    hosts.powerCache.set("b", reading);
    click("edit");
    const form = id("hostForm");
    const values = { ...host, host_mac: "52:54:00:ab:cd:10", host_ip: "", bmc_user_name: "admin", bmc_passwd: "" };
    form.elements = Object.entries(values).map(([name, value]) => ({ name, value }));
    for (const field of form.elements) form.elements[field.name] = field;
    t.mock.method(globalThis, "FormData", function () { return Object.entries(values); });
    form.onsubmit({ preventDefault() {} });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(calls[1]?.[0], "/cobbler/updateHost");
    assert.deepEqual([...hosts.powerCache.keys()], ["b"]);
    hosts.powerCache.set("a", reading);
    selectAll();
    const deletion = id("batchDelete").onclick({ currentTarget: id("batchDelete") });
    id("confirmDialog").close("confirm");
    await deletion;
    assert.ok(calls.some(([url]) => url === "/cobbler/deleteHost"));
    assert.deepEqual([...hosts.powerCache.keys()], ["b"]);
});
