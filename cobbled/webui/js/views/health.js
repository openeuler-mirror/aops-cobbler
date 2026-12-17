import { getHealth } from "../api.js";
import { appState, HEALTH_STATUS_META, ROUTES } from "../state.js";
import { escapeHtml, formatDateTime, renderErrorNotice, renderStatusCell } from "../ui.js";

const CHECK_STATUS_META = {
    ok: { label: "正常", tone: "ok" },
    degraded: { label: "降级", tone: "warn" },
    unhealthy: { label: "异常", tone: "err" },
};

const directories = { iso: "ISO 镜像", ks: "Kickstart 模板", script: "装机脚本", install_log: "装机日志" };
const tools = { ipmitool: "ipmitool", ksvalidator: "ksvalidator" };

function flag(value, yes, no) {
    if (typeof value !== "boolean") return "—";
    return value ? yes : no;
}

function latency(check) {
    return Number.isFinite(check?.latency_ms) ? check.latency_ms + " ms" : "—";
}

function diagnostics(check) {
    return [check.error, check.reason, check.detail].filter(Boolean).map(text =>
        `<div class="cell-secondary">${escapeHtml(text)}</div>`).join("");
}

function summary(data) {
    const { mysql, cobbler } = data.checks;
    const cells = [
        ["整体状态", renderStatusCell(HEALTH_STATUS_META[data.status])],
        ["MySQL 延迟", escapeHtml(latency(mysql))],
        ["Cobbler 延迟", escapeHtml(latency(cobbler))],
        ["缓存状态", data.cached ? "命中 5s 缓存" : "实时探测"],
        ["探测时间", escapeHtml(formatDateTime(data.timestamp))],
    ];
    return `<div class="summary-strip">${cells.map(([label, value]) => `
        <div class="summary-cell">
            <span class="summary-label">${escapeHtml(label)}</span>
            <span class="summary-value">${value}</span>
        </div>`).join("")}</div>`;
}

function row(label, value) {
    return `<div class="kv-row"><dt>${escapeHtml(label)}</dt><dd class="tabular">${escapeHtml(value ?? "—")}</dd></div>`;
}

function section(title, check, rows, wide = false) {
    return `
        <section class="health-section${wide ? " is-wide" : ""}">
            <div class="section-head">
                <h2>${escapeHtml(title)}</h2>
                <div class="toolbar-group">
                    ${check.required == null ? "" : `<small>${flag(check.required, "必需", "非必需")}</small>`}
                    ${renderStatusCell(CHECK_STATUS_META[check.status])}
                </div>
            </div>
            <dl class="kv-list">${rows}</dl>
            ${diagnostics(check)}
        </section>`;
}

function itemRows(check, labels, showAvailability = false) {
    return Object.entries(labels).map(([key, label]) => {
        const item = check.items?.[key] ?? {};
        return `
            <div class="kv-row">
                <dt>${escapeHtml(label)}${label === key ? "" : `<div class="mono">${escapeHtml(key)}</div>`}</dt>
                <dd>
                    <div class="toolbar-group">
                        ${renderStatusCell(CHECK_STATUS_META[item.status])}
                        <small>${flag(item.required, "必需", "非必需")}</small>
                        ${showAvailability ? `<small>${flag(item.available, "可用", "缺失")}</small>` : ""}
                    </div>
                    ${diagnostics(item)}
                </dd>
            </div>`;
    }).join("");
}

function renderChecks(data) {
    const { mysql = {}, cobbler = {}, directories: dirs = {}, tools: commands = {}, scheduler = {} } = data.checks;
    const mysqlRows = row("响应延迟", latency(mysql))
        + row("raw_host", flag(mysql.tables?.raw_host, "可读", "不可读"))
        + row("installation_cleanup", flag(mysql.tables?.installation_cleanup, "可读", "不可读"));
    const schedulerRows = row("运行状态", flag(scheduler.running, "运行中", "未运行"))
        + row("任务 ID", scheduler.job_id)
        + row("定时任务", flag(scheduler.job_present, "存在", "缺失"))
        + row("下次运行时间", formatDateTime(scheduler.next_run_time));

    return `
        ${summary(data)}
        ${diagnostics(data)}
        <div class="health-grid">
            ${section("MySQL", mysql, mysqlRows)}
            ${section("Cobbler", cobbler, row("响应延迟", latency(cobbler)))}
            ${section("关键目录", dirs, itemRows(dirs, directories))}
            ${section("外部工具", commands, itemRows(commands, tools, true))}
            ${section("后台定时调度器", scheduler, schedulerRows, true)}
        </div>`;
}

function renderFailure(error) {
    const hint = error.status === 503
        ? "服务可能未通过启动门禁。请查看服务日志，检查 AES 密钥配置、数据库连接和主机 ID 格式后重试。"
        : "请检查服务地址、网络连接和服务日志后重试。";
    return `
        <section class="panel empty-state">
            <h2>无法获取自检结果</h2>
            ${renderErrorNotice(error)}
            <p>${escapeHtml(hint)}</p>
            <button class="btn" id="retryHealth">重试</button>
        </section>`;
}

export async function render(ctx) {
    ctx.container.innerHTML = `
        <header class="page-header">
            <div class="page-title-group">
                <h1 class="page-title">${escapeHtml(ROUTES.health.title)}</h1>
                <p class="page-desc">检查 MySQL、Cobbler、目录、工具和调度器的运行状态。</p>
            </div>
            <div class="page-actions">
                <button class="btn btn-primary" id="refreshHealth">强制实时探测</button>
            </div>
        </header>
        <div id="healthResults" aria-live="polite"></div>`;
    const button = ctx.container.querySelector("#refreshHealth");
    const results = ctx.container.querySelector("#healthResults");

    async function probe(refresh) {
        const seq = ++appState.health.requestSeq;
        button.disabled = true;
        results.innerHTML = '<div class="panel empty-state">正在探测服务及依赖…</div>';
        try {
            const snapshot = await getHealth({ mode: "full", refresh });
            if (seq !== appState.health.requestSeq) return;
            ctx.setHealthSnapshot(snapshot, null);
            results.innerHTML = renderChecks(snapshot.data);
        } catch (error) {
            if (seq !== appState.health.requestSeq) return;
            ctx.setHealthSnapshot(null, error);
            results.innerHTML = renderFailure(error);
            results.querySelector("#retryHealth").onclick = () => probe(true);
        } finally {
            if (seq === appState.health.requestSeq) button.disabled = false;
        }
    }

    button.onclick = () => probe(true);
    await probe(false);
}

export function unmount() {
    appState.health.requestSeq++;
}
