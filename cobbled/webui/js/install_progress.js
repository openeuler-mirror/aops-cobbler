import { queryInstallLog, queryInstallProgress } from "./api.js";
import { escapeHtml } from "./ui.js";

const waiting = "正在等待本轮 Anaconda 安装日志。若装机开始数分钟后仍无输出，请检查服务端 rsyslog TCP 514 监听与防火墙配置。";
const messages = {
    disabled: "未启用实时装机日志查看。如需查看 Anaconda 实时日志，请参考文档配置外部 rsyslog，并在 aops-cobbler.ini 的 [host] 段设置 enable_install_log_view = true 后重启服务。",
    not_started: "当前装机轮次尚未下发重启（或在准备阶段失败），暂无安装日志。",
    waiting, stale: waiting,
};

// A stopped request may still resolve after a restart, even if fetch was aborted.
function serialPoll(request, receive, failed) {
    let requestSeq = 0;
    let controller = null;
    let timer = null;

    function stop() {
        requestSeq++;
        clearTimeout(timer);
        timer = null;
        controller?.abort();
        controller = null;
    }

    async function start() {
        if (controller || timer !== null) return;
        const seq = ++requestSeq;
        controller = new AbortController();
        let delay;
        try {
            const { data } = await request(controller.signal);
            if (seq === requestSeq) delay = receive(data);
        } catch (error) {
            if (seq === requestSeq) delay = failed(error);
        }
        if (seq !== requestSeq) return;
        controller = null;
        if (delay != null) {
            timer = setTimeout(() => {
                timer = null;
                start();
            }, delay);
        }
    }
    return { start, stop };
}

function renderStages(container, data) {
    const stages = data.stages;
    const rebooted = stages.some(item => item.stage === "pxe_reboot_sent" && item.state === "done");
    const awaiting = data.status === 3 && rebooted &&
        !stages.some(item => item.stage === "install_finished" && ["done", "failed"].includes(item.state));
    const hints = [awaiting ? "等待完成回调" : data.current_phase_hint];
    if (awaiting && data.log_view_enabled && ["waiting", "stale"].includes(data.log_meta.state)) {
        hints.push("等待 Anaconda 日志");
    }
    if (data.elapsed_seconds != null) hints.push(`已用时 ${data.elapsed_seconds} 秒`);
    if (data.cleanup?.state === "pending") hints.push("等待重试清理");
    const symbols = { done: "✓", active: "●", skipped: "–", pending: "", failed: "!" };
    container.innerHTML = `<strong>${escapeHtml(hints.filter(Boolean).join(" · ") || "暂无装机记录")}</strong>
        <ol class="install-stages">${stages.map(item => `
            <li class="is-${escapeHtml(item.state)}">
                <span>${symbols[item.state]}</span>
                <div>${escapeHtml(item.label)}${item.state === "skipped" ? "（已跳过）" : ""}
                    <small>${escapeHtml(item.message)}</small></div>
                <time>${escapeHtml(item.timestamp)}</time>
            </li>`).join("")}</ol>`;
}

function logBuffer(find) {
    const box = find("lines");
    const search = find("search");
    const pause = find("pause");
    const notice = find("trim");
    const lines = [];
    let partial = false;
    let following = true;

    function follow(value) {
        following = value;
        pause.textContent = following ? "暂停自动滚动" : "恢复自动滚动";
        if (following) box.scrollTop = box.scrollHeight;
    }
    pause.onclick = () => follow(!following);
    box.onscroll = () => {
        if (following && box.clientHeight && box.scrollHeight - box.scrollTop - box.clientHeight > 4) follow(false);
    };
    search.oninput = () => {
        lines.forEach(({ node, text }) => { node.hidden = !text.includes(search.value); });
        if (following) box.scrollTop = box.scrollHeight;
    };

    function clear() {
        lines.length = 0;
        partial = false;
        box.replaceChildren();
        notice.hidden = true;
    }
    find("clear").onclick = clear;

    function append(content) {
        if (!content) return;
        const chunks = content.split("\n");
        const unfinished = !content.endsWith("\n");
        if (!unfinished) chunks.pop();
        if (partial) {
            const last = lines.at(-1);
            last.text += chunks.shift();
            last.node.textContent = last.text;
            last.node.hidden = !last.text.includes(search.value);
        }
        partial = unfinished;
        const excess = lines.length + chunks.length - 5000;
        if (excess > 0) {
            notice.hidden = false;
            const removed = lines.splice(0, excess);
            removed.forEach(({ node }) => node.remove());
            chunks.splice(0, excess - removed.length);
        }
        const fragment = document.createDocumentFragment();
        for (const text of chunks) {
            const node = document.createElement("div");
            node.textContent = text;
            node.hidden = !text.includes(search.value);
            lines.push({ node, text });
            fragment.append(node);
        }
        box.append(fragment);
        if (following) box.scrollTop = box.scrollHeight;
    }
    return { clear, append };
}

export function createInstallProgress(panel, hostId, download) {
    panel.innerHTML = `
        <div class="install-summary">正在读取装机进度…</div>
        <p class="install-warning" role="alert" hidden></p>
        <h3>装机日志</h3>
        <p class="install-message" role="status"></p>
        <button class="btn install-retry" hidden>手动刷新</button>
        <div class="install-stream" hidden>
            <div class="install-toolbar">
                <input class="install-search" type="search" placeholder="搜索当前日志" aria-label="搜索当前日志">
                <button class="btn install-pause">暂停自动滚动</button>
                <button class="btn install-clear">清空当前显示</button>
                <button class="btn install-download">下载完整日志</button>
            </div>
            <p class="install-trim" hidden>仅保留最近 5000 行，可下载完整日志。</p>
            <div class="install-lines" tabindex="0" aria-label="装机日志"></div>
        </div>`;
    const find = name => panel.querySelector(".install-" + name);
    const buffer = logBuffer(find);
    find("download").onclick = download;
    let active = false;
    let snapshot = null;
    let cursor = null;
    let state = null;
    let tailPending = false;

    function show(next, detail = "") {
        state = next;
        find("retry").hidden = state !== "error";
        find("stream").hidden = state !== "active";
        const message = find("message");
        message.classList.toggle("is-error", state === "error");
        if (state === "error") message.textContent = (detail || "无法读取日志") + "。请检查 os_install_log_dir 权限。";
        else if (state === "active") message.textContent = "最后收到日志时间 " + (detail || "—");
        else message.textContent = messages[state] || "";
    }

    function reset() {
        logs.stop();
        cursor = null;
        tailPending = false;
        buffer.clear();
        show(null);
    }

    const logs = serialPoll(signal => {
        tailPending = false;
        return queryInstallLog({
            host_id: hostId,
            expected_round_id: snapshot.installation_round,
            expected_file_token: cursor?.file_token,
            offset: cursor?.next_offset,
        }, { signal });
    }, data => {
        if (data.round_mismatch || data.installation_round !== snapshot.installation_round || data.truncated) {
            reset();
            resume();
            return;
        }
        show(data.log_state, data.error_message || data.last_modified);
        if (state === "error" || state === "disabled") return;
        if (state === "active") {
            buffer.append(data.content);
            cursor = { next_offset: data.next_offset, file_token: data.file_token, has_more: data.has_more };
        }
        if (state !== "active" && cursor) cursor.has_more = false;
        if (snapshot.status !== 3) return data.has_more || tailPending ? 0 : null;
        return state === "active" ? 2000 : 3000;
    }, error => show("error", error.message));

    const progress = serialPoll(signal => queryInstallProgress(hostId, { signal }), data => {
        if (data.host_id !== hostId) throw new Error("主机信息不匹配");
        find("warning").hidden = true;
        const prevStatus = snapshot?.installation_round === data.installation_round ? snapshot.status : null;
        if (!snapshot || snapshot.installation_round !== data.installation_round) reset();
        snapshot = data;
        renderStages(find("summary"), data);
        const meta = data.log_meta;
        const mode = data.log_view_enabled ? meta.state : "disabled";
        if (mode === "disabled" || mode === "error") {
            logs.stop();
            tailPending = false;
            show(mode);
        } else if (state !== "error") {
            // On first opening a finished round, or when leaving status 3, drain the tail before stopping.
            const initialTail = !cursor && mode === "active";
            if (prevStatus === 3 && data.status !== 3 && mode === "active") tailPending = true;
            if (!state || state === "disabled" || data.status !== 3) show(mode, meta.last_modified);
            if (data.status === 3 || cursor?.has_more || initialTail || tailPending) logs.start();
            else logs.stop();
        }
        if (data.status === 3) return 3000;
        return data.cleanup?.state === "pending" ? 5000 : null;
    }, error => {
        find("warning").hidden = false;
        find("warning").textContent = "读取装机进度失败，正在重试。" + error.message;
        return snapshot && snapshot.status !== 3 ? 5000 : 3000;
    });

    function resume() {
        progress.stop();
        logs.stop();
        if (active && !document.hidden) progress.start();
    }
    find("retry").onclick = () => {
        show(null);
        resume();
    };
    document.addEventListener("visibilitychange", resume);
    return {
        setActive(value) {
            if (active === value) return;
            active = value;
            resume();
        },
        destroy() {
            active = false;
            resume();
            document.removeEventListener("visibilitychange", resume);
        },
    };
}
