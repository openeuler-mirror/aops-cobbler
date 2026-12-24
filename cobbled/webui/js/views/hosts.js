import { createInstallProgress } from "../install_progress.js";
import {
    addHost, autoInstall, batchAddHost, cancelInstall, deleteHost, downloadLogFile, getHostTemplateFile,
    controlPower, precheckInstall, queryPowerStatus, queryHosts, queryISO, queryKickstart, queryScript, stripSuffix, updateHost,
} from "../api.js";
import {
    appState, canCancelHost, CLEANUP_STATE_META, getSelectedHosts, HOST_STATUS_META, isCleanupActive,
    isHostLocked, ROUTES, BMC_CHECK_META, POWER_STATE_META, POWER_ACTION_META, POWER_RESULT_META,
    MAX_POWER_BATCH_SIZE, getBmcPowerMode, isPowerControlDisabled, clearHostPowerCache,
} from "../state.js";
import {
    applyFormErrors, bindFieldBlurValidation, closeDrawer, confirmAction, copyText, downloadBlob,
    escapeHtml, formatDateTime, openDrawer, preventBlurShift, renderErrorNotice, renderStatusCell,
    setFieldError, showToast, updateDrawerBody,
} from "../ui.js";
import {
    findAutoInstallHostIpErrors, parseAndValidateHostCsv, validateBmcIp, validateBmcPasswd,
    validateBmcUserName, validateGateway, validateHostMac, validateHostName, validateHostStatus,
    validateInstallRpm, validateOptionalHostIp,
} from "../validators.js";

const hosts = appState.hosts;
const byId = id => document.getElementById(id);
const display = value => escapeHtml(value == null || value === "" ? "—" : value);
const lockHint = "装机或清理尚未结束，暂不能装机、编辑或删除。";
let refreshDetail = null;
let progress = null;

function disposeDetail() {
    progress?.destroy();
    progress = null;
    refreshDetail = null;
}

function options(meta) {
    return Object.entries(meta).map(([value, { label }]) =>
        `<option value="${value}">${label}</option>`).join("");
}

function summary() {
    const count = status => hosts.items.filter(host => host.status === status).length;
    const pending = hosts.items.filter(isCleanupActive).length;
    return [
        ["主机总数", hosts.totalCount, ""],
        ["本页待装裸机", count(0), ""],
        ["本页装机中", count(3), "is-installing"],
        ["本页安装失败", count(4), "is-failed"],
        ["本页待清理", pending, "is-pending"],
    ].map(([label, value, tone]) => `
        <div class="summary-cell">
            <span class="summary-label">${label}</span>
            <span class="summary-value ${tone}">${display(value)}</span>
        </div>`).join("");
}

function powerMenuItems(targets, { includeProbeLabels = false } = {}) {
    const mode = getBmcPowerMode();
    if (mode === "off" || !targets.length) return "";
    const parts = [];
    if (includeProbeLabels) parts.push('<div class="action-menu-label">状态探测</div>');
    parts.push(
        '<button type="button" class="action-menu-item" role="menuitem" data-action="power_query">检测 BMC</button>',
        '<button type="button" class="action-menu-item" role="menuitem" data-action="power_refresh">刷新电源状态</button>',
    );
    if (mode === "control") {
        const item = (action, { label, danger }) => {
            const disabled = targets.every(host => isPowerControlDisabled(host, hosts.powerCache.get(host.host_id), action))
                ? "disabled" : "";
            return `<button type="button" class="action-menu-item${danger ? " is-danger" : ""}" role="menuitem" data-action="${action}" ${disabled}>${label}</button>`;
        };
        const normal = Object.entries(POWER_ACTION_META).filter(([, meta]) => !meta.danger);
        const dangerous = Object.entries(POWER_ACTION_META).filter(([, meta]) => meta.danger);
        if (includeProbeLabels) {
            parts.push('<div class="action-menu-divider" role="separator"></div>',
                '<div class="action-menu-label">电源控制</div>');
        }
        parts.push(...normal.map(([action, meta]) => item(action, meta)));
        if (dangerous.length) {
            parts.push('<div class="action-menu-divider" role="separator"></div>',
                ...dangerous.map(([action, meta]) => item(action, meta)));
        }
    }
    return parts.join("");
}

function batchPowerMenu(targets) {
    const items = powerMenuItems(targets, { includeProbeLabels: true });
    if (!items) return "";
    return `<details class="action-menu">
        <summary class="btn btn-sm action-menu-trigger" aria-haspopup="menu">电源管理</summary>
        <div class="action-menu-panel" role="menu">${items}</div>
    </details>`;
}

function rowMenuItems(host, lock) {
    const parts = [
        `<button type="button" class="action-menu-item" role="menuitem" data-action="edit" ${lock}>编辑</button>`,
        `<button type="button" class="action-menu-item" role="menuitem" data-action="log">下载日志</button>`,
    ];
    const powerItems = powerMenuItems([host]);
    if (powerItems) {
        parts.push('<div class="action-menu-divider" role="separator"></div>',
            '<div class="action-menu-label">BMC 与电源</div>',
            powerItems);
    }
    return parts.join("");
}

function hostRow(host, index) {
    const lock = isHostLocked(host) ? `disabled title="${lockHint}"` : "";
    const primary = canCancelHost(host)
        ? '<button class="text-link" data-action="cancel">取消</button>'
        : `<button class="text-link" data-action="install" ${lock}>装机</button>`;
    return `
        <tr class="is-clickable" data-index="${index}">
            <td><input type="checkbox" aria-label="选择 ${escapeHtml(host.host_name)}"></td>
            <td><div class="cell-primary">${display(host.host_name)}</div>
                <div class="cell-secondary mono">${display(host.host_mac)}</div></td>
            <td class="mono">${display(host.bmc_ip)}</td>
            <td class="mono">${display(host.host_ip)}</td>
            <td>${renderStatusCell(HOST_STATUS_META[host.status])}</td>
            <td>${renderStatusCell(CLEANUP_STATE_META[host.cleanup?.state])}</td>
            ${powerFields(host).map(([, value]) => `<td>${value}</td>`).join("")}
            <td><div class="row-actions">
                ${primary}
                <button class="text-link" data-action="detail">详情</button>
                <details class="action-menu">
                    <summary class="text-link action-menu-trigger" aria-haspopup="menu">更多</summary>
                    <div class="action-menu-panel" role="menu">${rowMenuItems(host, lock)}</div>
                </details>
            </div></td>
        </tr>`;
}

function updateSelection() {
    const selected = getSelectedHosts(appState);
    const locked = selected.some(isHostLocked);
    const all = byId("selectPage");
    all.disabled = !hosts.items.length;
    all.checked = selected.length > 0 && selected.length === hosts.items.length;
    all.indeterminate = selected.length > 0 && !all.checked;
    for (const row of byId("hostRows").querySelectorAll("tr[data-index]")) {
        const checked = hosts.selectedIds.has(hosts.items[row.dataset.index].host_id);
        row.setAttribute("aria-selected", String(checked));
        row.querySelector("input").checked = checked;
    }
    byId("hostSelection").hidden = !selected.length;
    byId("selectionInfo").textContent = `已选 ${selected.length} 台` + (locked ? " · 所选含锁定主机，可预检，不能批量删除" : "");
    byId("batchPower").innerHTML = batchPowerMenu(selected);
    byId("batchInstall").disabled = !selected.length;
    byId("batchCancel").disabled = !selected.some(canCancelHost);
    byId("batchDelete").disabled = locked || !selected.length;
}

function updateList() {
    byId("hostError").replaceChildren();
    byId("hostSummary").innerHTML = summary();
    byId("hostRows").innerHTML = hosts.items.map(hostRow).join("") ||
        `<tr><td colspan="${hostColumnCount()}"><div class="empty-state">暂无符合条件的主机</div></td></tr>`;
    hosts.selectedIds = new Set(getSelectedHosts(appState).map(host => host.host_id));
    updateSelection();
    byId("hostTotal").textContent = `共 ${hosts.totalCount} 台`;
    byId("pageSize").value = hosts.pageSize;
    byId("prevPage").disabled = hosts.pageNo <= 1;
    byId("nextPage").disabled = hosts.pageNo >= hosts.totalPage;
    byId("pageCount").textContent = `共 ${hosts.totalPage} 页`;
    const jump = byId("pageNo");
    jump.max = Math.max(1, hosts.totalPage);
    if (document.activeElement !== jump) jump.value = hosts.pageNo;
    jump.disabled = byId("jumpPage").disabled = !hosts.totalPage;
    refreshDetail?.();
}

export async function silentRefresh(ctx) {
    if (hosts.writing || appState.route !== "hosts") return;
    const seq = ++hosts.requestSeq;
    try {
        const { data } = await queryHosts({
            ...hosts.filters, page_no: hosts.pageNo, page_size: hosts.pageSize,
        });
        if (seq !== hosts.requestSeq) return;
        const lastPage = Math.max(1, data.total_page);
        if (hosts.pageNo > lastPage) {
            hosts.pageNo = lastPage;
            return silentRefresh(ctx);
        }
        hosts.items = data.host_infos;
        hosts.totalCount = data.total_count;
        hosts.totalPage = data.total_page;
        updateList();
    } catch (error) {
        if (seq !== hosts.requestSeq) return;
        byId("hostError").innerHTML = renderErrorNotice(error);
        if (!hosts.items.length) {
            byId("hostRows").innerHTML = `<tr><td colspan="${hostColumnCount()}">无法加载主机，请点击刷新重试。</td></tr>`;
        }
    } finally {
        if (seq === hosts.requestSeq) ctx.syncPolling();
    }
}

function changePage(ctx, pageNo) {
    hosts.pageNo = pageNo;
    hosts.selectedIds.clear();
    hosts.items = [];
    ctx.syncPolling();
    byId("hostError").replaceChildren();
    byId("hostSummary").replaceChildren();
    byId("hostRows").innerHTML = `<tr><td colspan="${hostColumnCount()}" class="cell-secondary">正在加载主机…</td></tr>`;
    byId("hostTotal").textContent = "";
    byId("pageCount").textContent = "";
    byId("pageNo").value = pageNo;
    byId("prevPage").disabled = byId("nextPage").disabled = true;
    byId("pageNo").disabled = byId("jumpPage").disabled = true;
    updateSelection();
    return silentRefresh(ctx);
}

function bindFilters(ctx) {
    const form = byId("hostFilters");
    const { keyword, status, cleanup_state } = form.elements;
    keyword.value = hosts.filters.keyword;
    status.value = hosts.filters.status[0] ?? "";
    cleanup_state.value = hosts.filters.cleanup_state[0] ?? "";
    function toggleReset() {
        byId("resetFilters").hidden = !keyword.value && !status.value && !cleanup_state.value &&
            !hosts.filters.keyword;
    }
    function apply() {
        hosts.filters = {
            keyword: keyword.value.trim(),
            status: status.value ? [Number(status.value)] : [],
            cleanup_state: cleanup_state.value ? [cleanup_state.value] : [],
        };
        toggleReset();
        changePage(ctx, 1);
    }
    toggleReset();
    keyword.oninput = toggleReset;
    status.onchange = cleanup_state.onchange = apply;
    form.onsubmit = event => {
        event.preventDefault();
        apply();
    };
    byId("resetFilters").onclick = () => {
        form.reset();
        apply();
    };
    byId("pageSize").value = hosts.pageSize;
    byId("pageSize").onchange = event => {
        hosts.pageSize = Number(event.target.value);
        changePage(ctx, 1);
    };
    byId("prevPage").onclick = () => changePage(ctx, hosts.pageNo - 1);
    byId("nextPage").onclick = () => changePage(ctx, hosts.pageNo + 1);
    byId("pagination").onsubmit = event => {
        event.preventDefault();
        changePage(ctx, byId("pageNo").valueAsNumber);
    };
}

let disposeMenus = null;

function closeActionMenus(except = null) {
    for (const containerId of ["hostRows", "hostSelection"]) {
        for (const menu of byId(containerId)?.querySelectorAll("details.action-menu[open]") || []) {
            if (menu !== except) menu.open = false;
        }
    }
}

function positionActionMenu(menu) {
    const trigger = menu.querySelector("summary");
    const panel = menu.querySelector(".action-menu-panel");
    if (!trigger?.getBoundingClientRect || !panel) return;
    const rect = trigger.getBoundingClientRect();
    const width = panel.offsetWidth || 156;
    const height = panel.offsetHeight || 200;
    const left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8));
    const below = rect.bottom + 4;
    const top = below + height <= window.innerHeight - 8 ? below : Math.max(8, rect.top - height - 4);
    panel.style.left = left + "px";
    panel.style.top = top + "px";
}

function bindActions(ctx) {
    disposeMenus?.();
    byId("newHost").onclick = () => openHostForm(ctx);
    byId("importCsv").onclick = () => openImport(ctx);
    byId("hostTemplate").onclick = downloadTemplate;
    byId("refreshHosts").onclick = () => silentRefresh(ctx);
    byId("selectPage").onchange = event => {
        hosts.selectedIds.clear();
        if (event.target.checked) hosts.items.forEach(host => hosts.selectedIds.add(host.host_id));
        updateSelection();
    };
    const hostRows = byId("hostRows");
    hostRows.onchange = event => {
        const host = hosts.items[event.target.closest("tr").dataset.index];
        if (event.target.checked) hosts.selectedIds.add(host.host_id);
        else hosts.selectedIds.delete(host.host_id);
        updateSelection();
    };
    const onMenuToggle = event => {
        const menu = event.target;
        if (!menu?.matches?.("details.action-menu") || !menu.open) return;
        closeActionMenus(menu);
        positionActionMenu(menu);
    };
    hostRows.addEventListener?.("toggle", onMenuToggle, true);
    byId("hostSelection").addEventListener?.("toggle", onMenuToggle, true);
    hostRows.onclick = event => {
        const row = event.target.closest("tr[data-index]");
        if (!row || event.target.closest("input, label, a, select, textarea, summary, button:disabled")) return;
        const button = event.target.closest("button");
        if (!button && event.target.closest(".action-menu")) return;
        const menu = button?.closest?.("details.action-menu");
        if (menu) menu.open = false;
        const host = hosts.items[row.dataset.index];
        const action = button?.dataset.action || "detail";
        return hostAction(ctx, host, action, button);
    };
    if (typeof window !== "undefined" && window.addEventListener) {
        const onDocClick = event => {
            if (!event.target?.closest?.("details.action-menu")) closeActionMenus();
        };
        const onKeyDown = event => {
            if (event.key === "Escape") closeActionMenus();
        };
        const onViewportChange = () => closeActionMenus();
        window.addEventListener("click", onDocClick);
        window.addEventListener("keydown", onKeyDown);
        window.addEventListener("scroll", onViewportChange, true);
        window.addEventListener("resize", onViewportChange);
        disposeMenus = () => {
            window.removeEventListener("click", onDocClick);
            window.removeEventListener("keydown", onKeyDown);
            window.removeEventListener("scroll", onViewportChange, true);
            window.removeEventListener("resize", onViewportChange);
            disposeMenus = null;
        };
    }
    byId("batchPower").onclick = event => {
        const button = event.target.closest("button");
        if (button && !button.disabled) {
            closeActionMenus();
            return powerAction(ctx, getSelectedHosts(appState), button);
        }
    };
    byId("clearSelection").onclick = () => {
        closeActionMenus();
        hosts.selectedIds.clear();
        updateSelection();
    };
    byId("batchInstall").onclick = () => {
        closeActionMenus();
        return openInstall(ctx, getSelectedHosts(appState));
    };
    byId("batchCancel").onclick = () => {
        closeActionMenus();
        return openCancel(ctx, getSelectedHosts(appState).filter(canCancelHost));
    };
    byId("batchDelete").onclick = event => {
        closeActionMenus();
        return removeHosts(ctx, getSelectedHosts(appState), event.currentTarget);
    };
}

export async function render(ctx) {
    ctx.container.innerHTML = `
        <header class="page-header">
            <div class="page-title-group">
                <h1 class="page-title">${ROUTES.hosts.title}</h1>
                <p class="page-desc">管理裸机信息，跟踪系统安装和清理进度。</p>
            </div>
            <div class="page-actions">
                <button class="btn btn-primary" id="newHost">新增主机</button>
                <button class="btn" id="importCsv">批量导入 CSV</button>
                <button class="btn" id="hostTemplate">下载模板</button>
                <button class="btn" id="refreshHosts">刷新</button>
            </div>
        </header>
        <div class="summary-strip" id="hostSummary"></div>
        <form class="toolbar" id="hostFilters" role="search">
            <div class="toolbar-group">
                <input class="input search-input" name="keyword" type="search" maxlength="128"
                    placeholder="搜索主机名、MAC、BMC IP 或业务 IP" aria-label="搜索主机">
                <button class="btn" type="submit">搜索</button>
            </div>
            <div class="toolbar-group">
                <select class="select" name="status" aria-label="主机状态">
                    <option value="">全部主机状态</option>${options(HOST_STATUS_META)}
                </select>
                <select class="select" name="cleanup_state" aria-label="清理状态">
                    <option value="">全部清理状态</option>${options(CLEANUP_STATE_META)}
                </select>
                <button class="text-link" type="button" id="resetFilters">重置筛选</button>
            </div>
        </form>
        <div id="hostError"></div>
        <div class="selection-bar" id="hostSelection" hidden>
            <div class="toolbar-group">
                <span class="selection-info" id="selectionInfo"></span>
                <button class="text-link" type="button" id="clearSelection">清空选择</button>
            </div>
            <div class="toolbar-group">
                <button class="btn btn-primary btn-sm" type="button" id="batchInstall">发起自动装机</button>
                <div id="batchPower"></div>
                <details class="action-menu" id="batchMoreMenu">
                    <summary class="btn btn-sm action-menu-trigger" aria-haspopup="menu">更多</summary>
                    <div class="action-menu-panel" role="menu">
                        <button type="button" class="action-menu-item" role="menuitem" id="batchCancel">取消装机</button>
                        <div class="action-menu-divider" role="separator"></div>
                        <button type="button" class="action-menu-item is-danger" role="menuitem" id="batchDelete">删除所选</button>
                    </div>
                </details>
            </div>
        </div>
        <div class="panel">
            <div class="table-scroll">
                <table aria-label="主机列表">
                    <thead><tr>
                        <th><input type="checkbox" id="selectPage" aria-label="全选本页"></th>
                        <th>主机名 / MAC</th><th>BMC IP</th><th>业务 IP</th>
                        <th>主机状态</th><th>清理状态</th>
                        <th id="bmcHeader" hidden>BMC 检测</th><th id="powerHeader" hidden>电源状态</th>
                        <th>操作</th>
                    </tr></thead>
                    <tbody id="hostRows"></tbody>
                </table>
            </div>
            <div class="table-footer">
                <div class="toolbar-group">
                    <span id="hostTotal"></span>
                    <select class="select" id="pageSize" aria-label="每页条数">
                        ${[10, 20, 50, 100].map(n => `<option value="${n}">${n} 条 / 页</option>`).join("")}
                    </select>
                </div>
                <form class="pagination" id="pagination">
                    <button type="button" class="btn btn-sm" id="prevPage">上一页</button>
                    <span id="pageCount"></span>
                    <button type="button" class="btn btn-sm" id="nextPage">下一页</button>
                    <input class="input" id="pageNo" type="number" aria-label="页码" min="1" required>
                    <button class="btn btn-sm" id="jumpPage">跳转</button>
                </form>
            </div>
        </div>`;
    syncPowerHeaders();
    bindFilters(ctx);
    bindActions(ctx);
    await changePage(ctx, hosts.pageNo);
}

export function unmount() {
    hosts.requestSeq++;
    disposeMenus?.();
    disposeDetail();
    hosts.selectedIds.clear();
    hosts.items = [];
}

async function downloadTemplate() {
    try {
        const { blob, filename } = await getHostTemplateFile();
        downloadBlob(blob, filename);
    } catch (error) {
        showToast("模板下载失败：" + error.message, "err");
    }
}

async function downloadLog(host) {
    try {
        const { blob, filename } = await downloadLogFile(`${host.host_name}-${host.host_id}`);
        downloadBlob(blob, filename);
    } catch (error) {
        const hint = error.status === 400 ? "未找到装机日志，请确认日志已生成。" : "日志下载失败：";
        showToast(hint + error.message, "err");
    }
}

async function write(ctx, button, busyText, operation, refreshHosts = true) {
    if (hosts.writing) {
        showToast("正在处理上一项操作，请稍后重试。", "info");
        return;
    }
    hosts.writing = true;
    hosts.requestSeq++;
    ctx.syncPolling();
    const label = button.textContent;
    button.disabled = true;
    button.textContent = busyText;
    let refresh = false;
    try {
        await operation();
        refresh = refreshHosts;
    } catch (error) {
        const formError = button.closest("form")?.querySelector("#drawerFormError");
        if (formError) formError.innerHTML = renderErrorNotice(error);
        showToast(error.message, "err");
    } finally {
        button.disabled = false;
        button.textContent = label;
        hosts.writing = false;
        ctx.syncPolling();
        if (appState.route === "hosts" && (refresh || !hosts.items.length)) await silentRefresh(ctx);
    }
}

async function removeHosts(ctx, targets, button) {
    if (!targets.length || targets.some(isHostLocked)) return;
    const ids = targets.map(host => host.host_id);
    const name = targets.length === 1 ? targets[0].host_name : `所选的 ${targets.length} 台主机`;
    const confirmed = await confirmAction({
        title: "删除主机", confirmText: "确认删除", danger: true,
        message: `确定删除${name}及关联的清理记录吗？此操作不可撤销。若任一主机被锁定，整批主机均不会删除。`,
    });
    if (!confirmed || !button.isConnected) {
        refreshDetail?.();
        return;
    }
    if (hosts.items.some(host => ids.includes(host.host_id) && isHostLocked(host))) {
        refreshDetail?.();
        showToast(lockHint, "err");
        return;
    }
    await write(ctx, button, "正在删除…", async () => {
        await deleteHost(ids);
        clearHostPowerCache(appState, ids);
        ids.forEach(id => hosts.selectedIds.delete(id));
        if (button.isConnected && button.closest(".drawer")) closeDrawer();
        showToast(`已删除 ${ids.length} 台主机`, "ok");
    });
}

function hostAction(ctx, host, action, button) {
    if (action.startsWith("power_")) return powerAction(ctx, [host], button);
    switch (action) {
        case "detail":
            openDetail(ctx, host);
            break;
        case "install":
            if (!isHostLocked(host)) openInstall(ctx, [host]);
            break;
        case "cancel":
            if (canCancelHost(host)) openCancel(ctx, [host]);
            break;
        case "edit":
            if (!isHostLocked(host)) openHostForm(ctx, host);
            break;
        case "log":
            downloadLog(host);
            break;
        case "delete":
            removeHosts(ctx, [host], button);
            break;
    }
}

function cleanupNotice(host) {
    const cleanup = host.cleanup || {};
    if (!isHostLocked(host) && !cleanup.last_error && !(cleanup.failures > 0)) return "";
    const reasons = [];
    if (host.installation_round && host.status === 3) reasons.push("正在装机");
    if (isCleanupActive(host)) reasons.push("等待清理");
    const message = reasons.length ? reasons.join("、") + "，暂不能装机、编辑或删除。" : "上次清理出现错误。";
    return `<div class="notice is-warn">${message}
清理失败 ${display(cleanup.failures ?? 0)} 次 · 下次重试 ${formatDateTime(cleanup.next_attempt_at)}
最近错误：${display(cleanup.last_error)}</div>`;
}

function detailMarkup(host) {
    const lock = isHostLocked(host) ? "disabled" : "";
    const cleanup = host.cleanup || {};
    const fields = [
        ["主机名", display(host.host_name)],
        ["主机 ID", display(host.host_id), "host_id"],
        ["MAC 地址", display(host.host_mac)],
        ["BMC IP", display(host.bmc_ip)],
        ...powerFields(host),
        ["BMC 用户名", display(host.bmc_user_name)],
        ["业务 IP", display(host.host_ip)],
        ["主机状态", renderStatusCell(HOST_STATUS_META[host.status])],
        ["装机轮次", display(host.installation_round), "installation_round"],
        ["清理状态", renderStatusCell(CLEANUP_STATE_META[cleanup.state])],
        ["清理失败次数", display(cleanup.failures)],
        ["下次重试", formatDateTime(cleanup.next_attempt_at)],
        ["最近错误", display(cleanup.last_error)],
        ["创建时间", formatDateTime(host.created_time)],
    ];
    return `
        ${cleanupNotice(host)}
        <dl class="kv-list">
            ${fields.map(([label, value, key]) => `
                <div class="kv-row"><dt>${label}</dt><dd class="mono">${value}
                    ${key && host[key] ? `<button class="text-link" data-copy="${key}" aria-label="复制${label}">复制</button>` : ""}
                </dd></div>`).join("")}
        </dl>
        <div class="form-actions">
            ${powerButtons([host])}
            <button class="btn btn-primary" data-action="install" ${lock}>发起装机</button>
            ${canCancelHost(host) ? '<button class="btn" data-action="cancel">取消装机</button>' : ""}
            <button class="btn" data-action="edit" ${lock}>编辑主机</button>
            <button class="btn" data-action="log">下载日志</button>
            <button class="btn btn-danger" data-action="delete" ${lock}>删除主机</button>
        </div>`;
}

function openDetail(ctx, host) {
    openDrawer({
        title: "主机详情",
        body: `<div class="detail-tabs">
                <button id="basicTab" aria-controls="hostDetailBasic">基本信息</button>
                <button id="progressTab" aria-controls="hostDetailProgress">装机进度与日志</button>
            </div>
            <section id="hostDetailBasic"><div id="hostDetail"></div></section>
            <section id="hostDetailProgress" hidden></section>`,
        onClose: disposeDetail,
    });
    const detail = byId("hostDetail");
    const basic = byId("hostDetailBasic");
    const panel = byId("hostDetailProgress");
    const basicTab = byId("basicTab");
    const progressTab = byId("progressTab");
    function selectTab(showProgress) {
        basic.hidden = showProgress;
        panel.hidden = !showProgress;
        basicTab.ariaPressed = String(!showProgress);
        progressTab.ariaPressed = String(showProgress);
        if (showProgress && !progress) {
            progress = createInstallProgress(panel, host.host_id, () => downloadLog(host));
        }
        progress?.setActive(showProgress);
    }
    basicTab.onclick = () => selectTab(false);
    progressTab.onclick = () => selectTab(true);
    selectTab(host.status === 3);
    let previous = detailMarkup(host);
    detail.innerHTML = previous;
    refreshDetail = () => {
        if (byId("confirmDialog").open) return;
        const current = hosts.items.find(item => item.host_id === host.host_id);
        if (!current) return;
        host = current;
        const markup = detailMarkup(host);
        if (markup !== previous) {
            detail.innerHTML = markup;
            previous = markup;
        }
    };
    detail.onclick = async event => {
        const button = event.target.closest("button");
        if (!button || button.disabled) return;
        if (button.dataset.copy) {
            try {
                await copyText(host[button.dataset.copy]);
                showToast("已复制", "ok");
            } catch {
                showToast("复制失败，请手动复制", "err");
            }
        } else {
            hostAction(ctx, host, button.dataset.action, button);
        }
    };
}

function field(name, label, control, hint = "") {
    return `<div class="field">
        <label for="field-${name}">${escapeHtml(label)}</label>
        ${control}
        ${hint ? `<div class="field-hint">${escapeHtml(hint)}</div>` : ""}
    </div>`;
}

function input(name, label, value = "", hint = "") {
    const type = name === "bmc_passwd" ? 'type="password" autocomplete="new-password"' : 'type="text"';
    return field(name, label,
        `<input class="input" id="field-${name}" name="${name}" ${type} value="${escapeHtml(value)}">`, hint);
}

function select(name, label, choices, disabled = false, hint = "") {
    return field(name, label,
        `<select class="select" id="field-${name}" name="${name}" ${disabled ? "disabled" : ""}>${choices}</select>`, hint);
}

function drawerForm(content, submitLabel, danger = false) {
    return `<form id="hostForm" class="form-stack" novalidate autocomplete="off">
        <div id="drawerFormError"></div>
        ${content}
        <div class="form-actions">
            <button type="button" class="btn" id="dismissForm">关闭</button>
            <button class="btn ${danger ? "btn-danger" : "btn-primary"}" type="submit">${submitLabel}</button>
        </div>
    </form>`;
}

function bindForm(ctx, validators, busyText, submit, validateGroup = () => ({}), refreshHosts = true) {
    const form = byId("hostForm");
    const button = form.querySelector('[type="submit"]');
    byId("dismissForm").onclick = closeDrawer;
    bindFieldBlurValidation(form, validators);
    preventBlurShift(button);
    form.onsubmit = event => {
        event.preventDefault();
        if (button.disabled) return;
        form.querySelector("#drawerFormError")?.replaceChildren();
        const values = Object.fromEntries(new FormData(form));
        const errors = validateGroup();
        for (const [name, validate] of Object.entries(validators)) {
            errors[name] = validate(form.elements[name].value);
        }
        if (!applyFormErrors(form, errors)) return;
        return write(ctx, button, busyText, () => submit(values, form), refreshHosts);
    };
    return form;
}

function openHostForm(ctx, host) {
    const isEdit = Boolean(host);
    const fixedStatus = Boolean(host?.installation_round);
    const content = `
        ${input("host_name", "主机名", host?.host_name)}
        ${input("host_mac", "PXE 网卡 MAC", host?.host_mac, "例如 52:54:00:ab:cd:10")}
        <div class="field-row">
            ${input("bmc_ip", "BMC IP", host?.bmc_ip)}
            ${input("host_ip", "业务 IP（可选）", host?.host_ip)}
        </div>
        ${input("bmc_user_name", "BMC 用户名", host?.bmc_user_name)}
        ${input("bmc_passwd", "BMC 密码", "", isEdit ? "留空保留原密码，输入新密码可替换。" : "请输入 1 至 128 个字符。")}
        ${select("status", "主机状态", options(HOST_STATUS_META), fixedStatus,
            fixedStatus ? "主机已有装机轮次，不能手动修改状态。" : "")}`;
    openDrawer({ title: isEdit ? "编辑主机" : "新增主机", body: drawerForm(content, "保存主机") });
    const validators = {
        host_name: validateHostName,
        host_mac: validateHostMac,
        bmc_ip: validateBmcIp,
        host_ip: validateOptionalHostIp,
        bmc_user_name: validateBmcUserName,
        bmc_passwd: value => validateBmcPasswd(value, { isEdit }),
        status: value => validateHostStatus(Number(value)),
    };
    const form = bindForm(ctx, validators, "正在保存…", async (values, form) => {
        values.status = fixedStatus ? host.status : Number(values.status);
        if (isEdit) {
            const current = hosts.items.find(item => item.host_id === host.host_id);
            if (current && isHostLocked(current)) throw new Error(lockHint);
            if (current && !values.bmc_passwd && current.bmc_passwd !== host.bmc_passwd) {
                throw new Error("BMC 密码已变更，请重新打开编辑面板。");
            }
            values.host_id = host.host_id;
            if (!values.bmc_passwd) values.bmc_passwd = host.bmc_passwd;
            try {
                await updateHost(values);
                clearHostPowerCache(appState, [host.host_id]);
            } catch (error) {
                if (form.isConnected && error.status === 400 && /passwd|password|密码/i.test(error.message)) {
                    applyFormErrors(form, { bmc_passwd: "服务端未接受密码，请重新输入 1 至 128 个字符的新密码。" });
                }
                throw error;
            }
        } else {
            await addHost(values);
        }
        if (form.isConnected) closeDrawer();
        showToast(isEdit ? "主机已更新" : "主机已新增", "ok");
    });
    form.elements.status.value = host?.status ?? 0;
}

function drawerTable(headers, rows) {
    return `<div class="table-scroll">
        <table class="drawer-table">
            <thead><tr>${headers.map(label => `<th>${label}</th>`).join("")}</tr></thead>
            <tbody>${rows.join("")}</tbody>
        </table>
    </div>`;
}

function resultCell(result) {
    if (result === "succeed") return renderStatusCell({ label: "成功", tone: "ok" });
    if (result === "failed") return renderStatusCell({ label: "失败", tone: "err" });
    if (result === "skipped") return renderStatusCell({ label: "已跳过", tone: "idle" });
    return display(result);
}

function identity(host) {
    return `<div class="cell-primary">${display(host.host_name)}</div>
        <div class="cell-secondary mono">${display(host.bmc_ip)}</div>`;
}

function showReceipt(ctx, form, type, results, targets, error = null) {
    if (!form.isConnected) {
        showToast("操作已返回，请刷新列表核对主机状态。");
        return;
    }
    const columns = {
        import: ["MAC"],
        install: ["实际业务 IP", "装机轮次"],
        cancel: ["清理状态", "电源操作", "警告"],
    };
    const headers = ["主机 / BMC IP", "结果", ...columns[type], "原因"];
    const rows = (results || []).map(item => {
        const target = targets.find(host => host.bmc_ip === item.bmc_ip);
        const name = item.host_name || target?.host_name;
        let extra;
        if (type === "import") {
            extra = `<td class="mono">${display(item.host_mac)}</td>`;
        } else if (type === "install") {
            extra = `<td class="mono">${display(item.host_ip)}</td>
                <td class="mono">${display(item.installation_round)}</td>`;
        } else {
            extra = `<td>${renderStatusCell(CLEANUP_STATE_META[item.cleanup_state])}</td>
                <td>${resultCell(item.power_action_result)}</td><td>${display(item.warning)}</td>`;
        }
        return `<tr><td>${identity({ ...item, host_name: name })}</td>
            <td>${resultCell(item.result)}</td>${extra}<td>${display(item.reason)}</td></tr>`;
    });
    updateDrawerBody(`<div class="form-stack">
        <h3>处理结果</h3>
        ${error ? renderErrorNotice(error) : ""}
        ${type === "install" ? '<p class="field-hint">成功表示已下发重启指令，安装进度请查看主机列表。</p>' : ""}
        ${rows.length ? drawerTable(headers, rows) : renderErrorNotice("服务未返回逐台处理结果，请核对主机状态。")}
        <div class="form-actions">
            <button class="btn btn-primary" id="finishReceipt">${type === "import" ? "关闭" : "完成"}并刷新列表</button>
        </div>
    </div>`);
    byId("finishReceipt").onclick = () => {
        closeDrawer();
        silentRefresh(ctx);
    };
    byId("finishReceipt").focus({ preventScroll: true });
}

function renderPreview(parsed) {
    const rows = parsed.rows.map(({ line, host, errors }) => {
        const messages = Object.values(errors);
        const state = messages.length ? `<span class="field-error">${escapeHtml(messages.join("；"))}</span>`
            : renderStatusCell({ label: "通过", tone: "ok" });
        return `<tr class="${messages.length ? "is-invalid" : ""}">
            <td>${line}</td><td>${display(host.host_name)}</td>
            <td class="mono">${display(host.host_mac)}</td><td class="mono">${display(host.bmc_ip)}</td>
            <td>${state}</td>
        </tr>`;
    });
    byId("csvPreview").innerHTML = parsed.errors.map(renderErrorNotice).join("") +
        (rows.length ? drawerTable(["行号", "主机名", "MAC", "BMC IP", "校验结果"], rows) : "");
}

function openImport(ctx) {
    const content = `
        <div class="toolbar-group">
            <button class="btn btn-sm" type="button" id="csvTemplate">下载模板</button>
            <span class="field-hint">每次导入 1 至 100 台主机</span>
        </div>
        <div class="field">
            <label for="csvFile">选择 CSV 文件</label>
            <input type="file" id="csvFile" accept=".csv">
        </div>
        ${field("csv", "CSV 内容（可直接粘贴）",
            '<textarea class="textarea mono" id="field-csv" name="csv" spellcheck="false"></textarea>',
            "请保留表头。下方预览不显示 BMC 密码。")}
        <div id="csvPreview"></div>`;
    openDrawer({ title: "批量导入 CSV", body: drawerForm(content, "确认导入") });
    byId("csvTemplate").onclick = downloadTemplate;
    let parsed;
    function preview(text) {
        parsed = parseAndValidateHostCsv(text);
        renderPreview(parsed);
        return parsed.valid ? "" : "请先修正 CSV 中的错误再导入。";
    }
    const form = bindForm(ctx, { csv: preview }, "正在导入…", async () => {
        const batch = parsed.rows.map(row => row.host);
        try {
            const { data } = await batchAddHost(batch);
            showReceipt(ctx, form, "import", data.result, batch);
        } catch (error) {
            if (error.status !== 400 || !Array.isArray(error.data?.result)) throw error;
            showReceipt(ctx, form, "import", error.data.result, batch, error);
        }
    });
    const fileInput = byId("csvFile");
    const csv = form.elements.csv;
    csv.oninput = () => {
        fileInput.value = "";
        setFieldError(csv, preview(csv.value));
    };
    fileInput.onchange = async () => {
        const file = fileInput.files[0];
        if (!file) return;
        csv.value = "";
        byId("csvPreview").replaceChildren();
        if (!/\.csv$/i.test(file.name)) {
            setFieldError(csv, "请选择 .csv 文件");
            return;
        }
        try {
            const text = await file.text();
            if (!form.isConnected || fileInput.files[0] !== file) return;
            csv.value = text;
            setFieldError(csv, preview(text));
        } catch {
            if (form.isConnected && fileInput.files[0] === file) setFieldError(csv, "无法读取文件，请重新选择。");
        }
    };
}

const precheckMeta = {
    passed: { label: "通过", tone: "ok" },
    warning: { label: "警告", tone: "warn" },
    failed: { label: "失败", tone: "err" },
    skipped: BMC_CHECK_META.skipped,
};

function renderPrecheck(payload, data) {
    const { total, passed, failed, skipped } = data.summary;
    const sources = { explicit: "指定", reused: "复用", pool: "地址池" };
    const checks = data.shared_checks.map(check => {
        const message = display(check.message);
        const highlight = check.key === "pxe_dir" || check.key === "ip_pool" || check.status === "warning";
        return `<div class="precheck-item">${renderStatusCell(precheckMeta[check.status])}
            <span>${highlight ? `<strong>${message}</strong>` : message}</span></div>`;
    });
    const rows = data.hosts.map(item => `<tr>
        <td>${identity(item)}</td>
        <td>${renderStatusCell(BMC_CHECK_META[item.bmc_check])}</td>
        <td class="mono">${display(item.planned_host_ip)}
            ${item.ip_source ? display(sources[item.ip_source]) : ""}</td>
        <td>${renderStatusCell(precheckMeta[item.result])}</td>
        <td>${display(item.reason)}</td></tr>`);
    return `<div class="form-stack">
        <h3>${display(payload.iso_name)} (${display(payload.arch)})</h3>
        <div>Kickstart 模板：${display(payload.ks_name)} · 安装后脚本：${display(payload.script_name || "不执行脚本")}</div>
        <h3>全局检查${data.ip_pool ? " · 地址池可用 " + display(data.ip_pool.available) + " 个 IP" : ""}</h3>
        <div class="precheck-list">${checks.join("")}</div>
        ${drawerTable(["主机 / BMC IP", "BMC 检测", "预计业务 IP", "结果", "原因"], rows)}
        <strong>共 ${display(total)} 台，通过 ${display(passed)} 台，失败 ${display(failed)} 台${skipped ? `（跳过 ${display(skipped)} 台）` : ""}</strong>
        <div class="form-actions">
            <button class="btn" id="editInstall">返回修改</button>
            <button class="btn" id="recheckInstall">重新检查</button>
            <button class="btn btn-primary" id="confirmInstall" disabled>
                ${passed === total ? "发起装机" : `仅安装通过检查的 ${display(passed)} 台`}</button>
        </div>
    </div>`;
}

function passedInstallHosts(hostList, results) {
    const passed = new Map(results.filter(item => item.result === "passed").map(item => [item.bmc_ip, item]));
    // An excluded static address would otherwise become available to the allocator.
    const pinPool = hostList.some(host => host.host_ip && !passed.has(host.bmc_ip));
    return hostList.filter(host => passed.has(host.bmc_ip)).map(host => {
        const item = passed.get(host.bmc_ip);
        if (pinPool && item.ip_source === "pool" && item.planned_host_ip) {
            return { ...host, host_ip: item.planned_host_ip };
        }
        return host;
    });
}

async function openInstall(ctx, targets) {
    let controller;
    openDrawer({
        onClose: () => controller?.abort(),
        title: "发起自动装机",
        body: '<div id="installLoading" role="status">正在加载镜像、模板和脚本…</div>',
    });
    const loading = byId("installLoading");
    const resources = await Promise.allSettled([queryISO(), queryKickstart(""), queryScript("")]);
    if (!loading.isConnected) return;
    const labels = ["ISO 镜像", "Kickstart 模板", "安装后脚本"];
    const errors = [];
    resources.forEach((resource, index) => {
        if (resource.status === "rejected") {
            errors.push(labels[index] + "加载失败：" + resource.reason.message);
        } else if (index < 2 && !resource.value.length) {
            errors.push("暂无可用的 " + labels[index] + "，请先添加。");
        }
    });
    if (errors.length) {
        updateDrawerBody(errors.map(renderErrorNotice).join("") + '<button class="btn" id="retryInstall">重试</button>');
        byId("retryInstall").onclick = () => openInstall(ctx, targets);
        return;
    }
    const [isos, templates, scripts] = resources.map(resource => resource.value);
    const isoChoices = isos.map(iso => {
        const base = escapeHtml(stripSuffix(iso.iso_name, ".iso"));
        const arch = escapeHtml(iso.arch);
        return `<option value="${base}" data-arch="${arch}">${base} (${arch})</option>`;
    }).join("");
    const ksChoices = templates.map(item => `<option>${escapeHtml(stripSuffix(item.ks_name, ".ks"))}</option>`).join("");
    const scriptChoices = scripts.map(item => `<option>${escapeHtml(stripSuffix(item.script_name, ".sh"))}</option>`).join("");
    const content = `
        <h3>目标主机（${targets.length} 台）</h3>
        ${targets.map((host, index) => input("host_ip_" + index, `${host.host_name} · ${host.bmc_ip}`, "",
            "业务 IP 可留空" + (host.host_ip ? `，当前为 ${host.host_ip}` : ""))).join("")}
        <label class="checkbox-row">
            <input type="checkbox" name="reuse_host_ip" checked>留空时优先复用已有业务 IP
        </label>
        ${select("iso_name", "ISO 镜像", '<option value="">请选择镜像</option>' + isoChoices)}
        ${select("ks_name", "Kickstart 模板", '<option value="">请选择模板</option>' + ksChoices)}
        ${select("script_name", "安装后脚本", '<option value="">不执行脚本</option>' + scriptChoices)}
        ${input("install_rpm", "额外软件包（可选）", "",
            "用英文逗号分隔，最多 10 个包、256 个字符。服务端将执行 yum search 检查。")}
        ${input("gateway", "网关（可选）", "", "填写 IPv4 地址，留空沿用服务端配置。")}
        <p class="field-hint">下发指令将重启目标主机并开始安装，请确认已备份重要数据。</p>`;
    updateDrawerBody(`<div id="installFormPane">${drawerForm(content, "装机前检查")}</div>
        <div id="installPrecheckPane" hidden></div>`);
    const formPane = byId("installFormPane");
    const precheckPane = byId("installPrecheckPane");
    const form = byId("hostForm");
    const arch = () => form.elements.iso_name.selectedOptions[0]?.dataset.arch;
    const hostList = () => targets.map((host, index) => ({
        host_id: host.host_id, bmc_ip: host.bmc_ip, host_ip: form.elements["host_ip_" + index].value,
    }));
    const validators = {
        iso_name: value => value && arch() ? "" : "请选择包含架构信息的 ISO 镜像",
        ks_name: value => value ? "" : "请选择 Kickstart 模板",
        install_rpm: validateInstallRpm,
        gateway: validateGateway,
    };
    function ipErrors() {
        const { rows } = findAutoInstallHostIpErrors(hostList());
        const errors = {};
        for (const [index, message] of Object.entries(rows)) {
            errors["host_ip_" + index] = message;
        }
        return errors;
    }
    form.addEventListener("blur", event => {
        if (!event.target.name?.startsWith("host_ip_")) return;
        const errors = ipErrors();
        targets.forEach((_, index) => {
            const name = "host_ip_" + index;
            setFieldError(form.elements[name], errors[name]);
        });
    }, true);
    let snapshot;
    let checkedKey = "";
    function buildPayload(values = Object.fromEntries(new FormData(form))) {
        const payload = {
            host_list: hostList(), iso_name: values.iso_name, arch: arch(), ks_name: values.ks_name,
            script_name: values.script_name, install_rpm: values.install_rpm,
            reuse_host_ip: form.elements.reuse_host_ip.checked,
        };
        if (values.gateway) payload.gateway = values.gateway;
        return payload;
    }
    function invalidate() {
        snapshot = null;
        checkedKey = "";
        controller?.abort();
        const confirm = precheckPane.querySelector("#confirmInstall");
        if (confirm) confirm.disabled = true;
    }
    function invalidateOnChange() {
        if (checkedKey && JSON.stringify(buildPayload()) === checkedKey) return;
        invalidate();
    }
    form.addEventListener("input", invalidateOnChange);
    form.addEventListener("change", invalidateOnChange);

    async function check(values) {
        if (form.contains?.(document.activeElement)) document.activeElement.blur();
        invalidate();
        controller = new AbortController();
        const { signal } = controller;
        const payload = buildPayload(values);
        const key = JSON.stringify(payload);
        try {
            const { data } = await precheckInstall(payload, { signal });
            if (signal.aborted || !form.isConnected) return;
            showPrecheck(payload, data, key);
        } catch (error) {
            if (!signal.aborted) throw error;
        } finally {
            controller = null;
        }
    }

    function showPrecheck(payload, data, key) {
        precheckPane.innerHTML = renderPrecheck(payload, data);
        formPane.hidden = true;
        precheckPane.hidden = false;
        const confirm = byId("confirmInstall");
        const retry = byId("recheckInstall");
        const edit = byId("editInstall");
        edit.onclick = () => {
            invalidate();
            precheckPane.hidden = true;
            formPane.hidden = false;
        };
        retry.onclick = () => write(ctx, retry, "正在检查…",
            () => check(Object.fromEntries(new FormData(form))), false);
        if (data.shared_ok === true && data.summary.passed > 0) {
            snapshot = data;
            checkedKey = key;
            confirm.disabled = false;
        }
        confirm.onclick = () => {
            if (confirm.disabled || snapshot !== data) return;
            return write(ctx, confirm, "正在下发装机指令…", install);
        };

        async function install() {
            edit.disabled = retry.disabled = true;
            try {
                const host_list = passedInstallHosts(payload.host_list, data.hosts);
                const passedTargets = targets.filter(host => host_list.some(item => item.bmc_ip === host.bmc_ip));
                const result = await autoInstall({ ...payload, host_list });
                showReceipt(ctx, form, "install", result.data, passedTargets);
            } finally {
                edit.disabled = retry.disabled = false;
            }
        }
    }

    bindForm(ctx, validators, "正在检查…", check, ipErrors, false);
}

function openCancel(ctx, targets) {
    const rows = targets.map(host => `
        <tr><td>${identity(host)}</td><td class="mono">${display(host.installation_round)}</td></tr>`);
    const content = `
        <h3>装机中（${targets.length} 台）</h3>
        ${drawerTable(["主机 / BMC IP", "装机轮次"], rows)}
        <div class="notice is-warn">取消后主机将标记为安装失败，并开始清理装机配置。取消记录不会自动停止已启动的安装程序。</div>
        <div class="radio-group" role="radiogroup" aria-label="电源操作">
            <label class="radio-option">
                <input type="radio" name="power_action" value="none" checked>不执行 IPMI 指令，保持当前电源状态
            </label>
            <label class="radio-option">
                <input type="radio" name="power_action" value="boot_disk">将下次启动项切回本地磁盘
            </label>
            <label class="radio-option">
                <input type="radio" name="power_action" value="power_off">切回本地磁盘后立即关机，未保存的数据可能丢失
            </label>
        </div>`;
    openDrawer({ title: "取消装机", body: drawerForm(content, "确认取消装机", true) });
    bindForm(ctx, {}, "正在取消装机…", async (values, form) => {
        const hostList = targets.map(host => ({
            host_id: host.host_id,
            bmc_ip: host.bmc_ip,
            ...(host.installation_round ? { installation_round: host.installation_round } : {}),
        }));
        const { data } = await cancelInstall({ host_list: hostList, power_action: values.power_action });
        showReceipt(ctx, form, "cancel", data, targets);
    });
}

let displayedMode;

function hostColumnCount() {
    return getBmcPowerMode() === "off" ? 7 : 9;
}

function syncPowerHeaders() {
    displayedMode = getBmcPowerMode();
    byId("bmcHeader").hidden = byId("powerHeader").hidden = displayedMode === "off";
}

function refreshPowerCells() {
    if (appState.route !== "hosts" || !byId("hostRows")) return;
    if (hosts.items.length) byId("hostRows").innerHTML = hosts.items.map(hostRow).join("");
    else {
        const placeholder = byId("hostRows").querySelector("td");
        if (placeholder) placeholder.colSpan = hostColumnCount();
    }
    updateSelection();
    refreshDetail?.();
}

export function onHealthChange(ctx) {
    if (!byId("hostRows") || displayedMode === getBmcPowerMode()) return;
    syncPowerHeaders();
    refreshPowerCells();
    if (byId("submitPower") || (displayedMode === "off" && byId("verifyPower"))) closeDrawer();
}

function powerReading(cached, field, meta) {
    if (!cached) return "未检测";
    return renderStatusCell(meta[cached[field]] ?? meta.unknown) +
        `<div class="cell-secondary">${formatDateTime(cached.checked_at)}</div>`;
}

function powerFields(host) {
    if (getBmcPowerMode() === "off") return [];
    const cached = hosts.powerCache.get(host.host_id);
    return [
        ["BMC 检测", powerReading(cached, "bmc_check", BMC_CHECK_META)],
        ["电源状态", powerReading(cached, "power_state", POWER_STATE_META)],
    ];
}

function powerButtons(targets, style = "btn btn-sm") {
    const mode = getBmcPowerMode();
    if (mode === "off" || !targets.length) return "";
    const query = `<button class="${style}" data-action="power_query">检测 BMC</button>
        <button class="${style}" data-action="power_refresh">刷新电源状态</button>`;
    if (mode === "query") return query;
    return query + Object.entries(POWER_ACTION_META).map(([action, { label }]) => {
        const disabled = targets.every(host => isPowerControlDisabled(host, hosts.powerCache.get(host.host_id), action));
        return `<button class="${style}" data-action="${action}" ${disabled ? "disabled" : ""}>${label}</button>`;
    }).join("");
}

function powerAction(ctx, targets, button) {
    if (hosts.writing || !targets.length || button.disabled) return;
    if (targets.length > MAX_POWER_BATCH_SIZE) {
        showToast(`请分批选择，每批最多 ${MAX_POWER_BATCH_SIZE} 台主机。`, "warn");
        return;
    }
    const action = button.dataset.action;
    if (action === "power_query" || action === "power_refresh") return runPowerQuery(ctx, targets, button);
    if (getBmcPowerMode() === "control") openPowerControl(ctx, targets, action);
}

async function runPowerQuery(ctx, targets, button) {
    if (getBmcPowerMode() === "off" || hosts.writing) return;
    await write(ctx, button, "正在检测…", async () => {
        const { data } = await queryPowerStatus(targets.map(host => host.host_id));
        const checked_at = Date.now();
        for (const result of data) hosts.powerCache.set(result.host_id, { ...result, checked_at });
        refreshPowerCells();
        if (button.isConnected && button.id === "verifyPower") {
            byId("verifiedPower").innerHTML = drawerTable(["主机", "BMC 检测", "最新电源状态", "原因"],
                targets.map(host => `<tr><td>${identity(host)}</td>
                    ${powerFields(host).map(([, value]) => `<td>${value}</td>`).join("")}
                    <td>${display(hosts.powerCache.get(host.host_id)?.reason)}</td></tr>`));
        }
    }, false);
}

function openPowerControl(ctx, targets, action) {
    const { label, danger } = POWER_ACTION_META[action];
    const warning = `${label}可能导致未保存的数据丢失。`;
    const rows = targets.map(host => {
        const skip = host.status === 3 || isCleanupActive(host);
        return `<tr><td>${identity(host)}</td><td>${skip ? "装机中或待清理，将被跳过" : "待执行（下发前校验状态）"}</td></tr>`;
    });
    openDrawer({
        title: `确认${label}`,
        body: `<p>对 ${targets.length} 台主机执行${label}</p>
            ${danger ? `<div class="notice is-warn">${warning}</div>` : ""}
            ${drawerTable(["主机 / BMC IP", "说明"], rows)}
            <div class="form-actions">
                <button class="btn" id="cancelPower">取消</button>
                <button class="btn ${danger ? "btn-danger" : "btn-primary"}" id="submitPower">确认${label}</button>
            </div>`,
    });
    byId("cancelPower").onclick = closeDrawer;
    const button = byId("submitPower");
    button.onclick = async () => {
        if (button.disabled || hosts.writing) return;
        if (danger && !await confirmAction({
            title: `再次确认${label}`, message: warning, confirmText: label, danger: true,
        })) return;
        if (!button.isConnected || getBmcPowerMode() !== "control") return;
        byId("cancelPower").disabled = true;
        await write(ctx, button, "正在提交…", async () => {
            const ids = targets.map(host => host.host_id);
            let results;
            try {
                const { data } = await controlPower(ids, action);
                if (!Array.isArray(data)) throw new Error("未收到有效结果");
                results = data;
            } catch (error) {
                clearHostPowerCache(appState, ids);
                if (button.isConnected) showPowerVerification(ctx, targets, renderErrorNotice(error) +
                    '<div class="notice is-warn">命令可能已下发，请查询核实，切勿重复提交。</div>', "查询核实");
                refreshPowerCells();
                return;
            }
            clearHostPowerCache(appState, results.filter(item =>
                ["accepted", "unknown"].includes(item.result)).map(item => item.host_id));
            if (button.isConnected) showPowerResults(ctx, targets, action, results);
            refreshPowerCells();
        }, false);
    };
}

function showPowerResults(ctx, targets, action, results) {
    const summary = ["accepted", "skipped", "failed", "unknown"].map(key =>
        `${POWER_RESULT_META[key].label} ${results.filter(item => item.result === key).length}`).join(" · ");
    const rows = results.map(item => {
        const host = targets.find(target => target.host_id === item.host_id);
        return `<tr><td>${host ? identity(host) : display(item.host_id)}</td>
            <td>${renderStatusCell(POWER_STATE_META[item.power_state])}</td>
            <td>${renderStatusCell(POWER_RESULT_META[item.result])}</td><td>${display(item.reason)}</td></tr>`;
    });
    const accepted = targets.filter(host => results.some(item =>
        item.host_id === host.host_id && item.result === "accepted"));
    let body = `<p>${POWER_ACTION_META[action].label} · ${summary}</p>` +
        drawerTable(["主机", "操作前状态", "结果", "原因"], rows);
    if (accepted.length && action === "power_soft") {
        body += '<div class="notice is-warn">请等待并确认主机已关机后再开始装机。</div>';
    }
    if (accepted.length && action === "power_reset") {
        body += '<div class="notice is-warn">复位命令已受理，请核实系统启动情况</div>';
    }
    showPowerVerification(ctx, action === "power_reset" ? [] : accepted, body, "刷新状态");
}

function showPowerVerification(ctx, targets, body, label) {
    if (targets.length) body += `<div class="form-actions">
        <button class="btn" id="verifyPower">${label}</button></div><div id="verifiedPower"></div>`;
    openDrawer({ title: "电源控制结果", body });
    const button = byId("verifyPower");
    if (button) button.onclick = () => runPowerQuery(ctx, targets, button);
}
