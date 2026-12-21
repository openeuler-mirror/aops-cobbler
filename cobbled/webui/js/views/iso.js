import { deleteISO, queryISO, stripSuffix, uploadISO } from "../api.js";
import { appState, DEFAULT_ARCH_OPTIONS, ROUTES } from "../state.js";
import {
    applyFormErrors, bindFieldBlurValidation, closeDrawer, confirmAction, copyText, escapeHtml,
    formatBytes, openDrawer, renderErrorNotice, setFieldError, showToast, updateDrawerBody,
} from "../ui.js";
import { suggestIsoName, validateIsoFile, validateIsoName } from "../validators.js";

const iso = appState.iso;
const byId = id => document.getElementById(id);
const validateFile = file => validateIsoFile(file, 5 * 1024 * 1024 * 1024);
let listSeq = 0;

function isoRow(item, index) {
    const hash = item.iso_sha256_value;
    const shortHash = hash?.length > 24 ? hash.slice(0, 16) + "…" + hash.slice(-8) : hash;
    const checksum = hash ? `
        <div class="row-actions">
            <span class="mono" title="${escapeHtml(hash)}">${escapeHtml(shortHash)}</span>
            <button class="text-link" data-action="copy">复制</button>
        </div>` : "—";
    return `
        <tr data-index="${index}">
            <td class="mono">${escapeHtml(item.iso_name)}</td>
            <td>${escapeHtml(item.arch)}</td>
            <td class="tabular">${escapeHtml(formatBytes(item.iso_size))}</td>
            <td>${checksum}</td>
            <td><button class="text-link is-danger" data-action="delete">删除</button></td>
        </tr>`;
}

function syncActions() {
    byId("uploadIso").disabled = iso.writing;
    byId("refreshIso").disabled = iso.writing;
    for (const button of byId("isoRows").querySelectorAll('[data-action="delete"]')) {
        button.disabled = iso.writing;
    }
}

async function refreshList() {
    const seq = ++listSeq;
    byId("isoError").replaceChildren();
    byId("refreshIso").disabled = true;
    byId("isoRows").innerHTML = '<tr><td colspan="5" class="cell-secondary">正在加载镜像…</td></tr>';
    try {
        const items = await queryISO();
        if (seq !== listSeq) return;
        iso.items = items;
        byId("isoRows").innerHTML = items.map(isoRow).join("") ||
            '<tr><td colspan="5"><div class="empty-state">暂无 ISO 镜像</div></td></tr>';
    } catch (error) {
        if (seq !== listSeq) return;
        byId("isoError").innerHTML = renderErrorNotice(error);
        byId("isoRows").innerHTML = '<tr><td colspan="5">无法加载镜像，请点击刷新重试。</td></tr>';
    } finally {
        if (seq === listSeq) syncActions();
    }
}

async function removeIso(item) {
    const mount = "/mnt/" + stripSuffix(item.iso_name, ".iso") + "-" + item.arch;
    const confirmed = await confirmAction({
        title: "删除 ISO 镜像", danger: true, confirmText: "确认删除",
        message: `确认删除 ${item.iso_name}（${item.arch}）？\n将卸载 ${mount}，从 Cobbler 删除对应的 profile 和 distro 并执行 sync，最后删除本地镜像、校验文件和挂载点目录。`,
    });
    if (!confirmed || iso.writing || !byId("isoRows")) return;
    iso.writing = true;
    syncActions();
    byId("isoError").replaceChildren();
    try {
        await deleteISO({ isoName: item.iso_name, arch: item.arch });
        if (!byId("isoRows")) return;
        showToast("镜像已删除", "ok");
        await refreshList();
    } catch (error) {
        if (byId("isoError")) byId("isoError").innerHTML = renderErrorNotice(error);
    } finally {
        iso.writing = false;
        if (byId("isoRows")) syncActions();
    }
}

async function copyChecksum(hash) {
    try {
        await copyText(hash);
        showToast("已复制 SHA-256", "ok");
    } catch {
        showToast("复制失败，请手动复制 SHA-256", "err");
    }
}

function abortUpload() {
    const upload = iso.upload;
    iso.upload = null;
    upload?.abort();
}

function showReceipt() {
    updateDrawerBody(`
        <div class="notice is-ok" role="status">镜像已上传，Cobbler 后台导入正在进行，请稍后刷新镜像列表查看。</div>
        <div class="form-actions">
            <button type="button" class="btn" id="closeIsoReceipt">关闭</button>
            <button type="button" class="btn btn-primary" id="refreshIsoList">刷新镜像列表</button>
        </div>`);
    byId("closeIsoReceipt").onclick = closeDrawer;
    byId("refreshIsoList").onclick = () => {
        closeDrawer();
        refreshList();
    };
    byId("refreshIsoList").focus();
}

function openUpload() {
    const options = DEFAULT_ARCH_OPTIONS.map(arch => `<option>${escapeHtml(arch)}</option>`).join("");
    openDrawer({
        title: "上传镜像",
        onClose: abortUpload,
        body: `
            <form class="form-stack" id="isoForm" novalidate>
                <div class="field">
                    <label for="isoFile">ISO 文件</label>
                    <input class="input" type="file" id="isoFile" name="file" accept=".iso" required
                        aria-describedby="isoFileHint">
                    <div class="field-hint" id="isoFileHint"><span class="tabular" id="isoSize"></span>服务端默认上传上限为 5 GiB。</div>
                </div>
                <div class="field">
                    <label for="isoName">镜像名称</label>
                    <input class="input" id="isoName" name="iso_name" required aria-describedby="isoNameHint">
                    <div class="field-hint" id="isoNameHint">填写基础名称，省略 .iso 后缀和架构标记。</div>
                </div>
                <div class="field">
                    <label for="isoArch">架构</label>
                    <select class="select" id="isoArch" name="arch">${options}</select>
                </div>
                <div id="isoUploadError"></div>
                <div id="isoProgress" class="field" hidden>
                    <div class="progress-track" role="progressbar" aria-label="上传进度" aria-valuenow="0">
                        <div class="progress-fill"></div>
                    </div>
                    <div class="section-head">
                        <span class="tabular" id="isoPercent">0%</span>
                        <button type="button" class="btn" id="cancelIsoUpload">取消上传</button>
                    </div>
                </div>
                <div class="form-actions">
                    <button type="button" class="btn" id="closeIsoForm">关闭</button>
                    <button type="submit" class="btn btn-primary">开始上传</button>
                </div>
            </form>`,
    });
    const form = byId("isoForm");
    const { file, iso_name: name, arch } = form.elements;
    const progress = byId("isoProgress");
    const track = progress.querySelector(".progress-track");
    const percentText = byId("isoPercent");
    let suggestion = "";

    bindFieldBlurValidation(form, { file: validateFile, iso_name: validateIsoName });
    name.oninput = () => {
        if (name.hasAttribute("aria-invalid")) setFieldError(name, validateIsoName(name.value));
    };
    file.onchange = () => {
        const selected = file.files[0];
        byId("isoSize").textContent = selected ? formatBytes(selected.size) + " · " : "";
        setFieldError(file, validateFile(selected));
        if (selected?.name.endsWith(".iso") && (!name.value || name.value === suggestion)) {
            suggestion = suggestIsoName(selected.name);
            name.value = suggestion;
            setFieldError(name, validateIsoName(suggestion));
        }
    };
    byId("closeIsoForm").onclick = closeDrawer;
    byId("cancelIsoUpload").onclick = () => iso.upload?.abort();

    function onProgress(percent) {
        track.setAttribute("aria-valuenow", percent);
        track.querySelector(".progress-fill").style.width = percent + "%";
        percentText.textContent = percent + "%";
    }

    function setUploading(busy) {
        file.disabled = name.disabled = arch.disabled = busy;
        form.querySelector('[type="submit"]').disabled = busy;
        form.querySelector(".form-actions").hidden = busy;
        progress.hidden = !busy;
    }

    form.onsubmit = async event => {
        event.preventDefault();
        if (iso.upload || iso.writing) return;
        const selected = file.files[0];
        const errors = { file: validateFile(selected), iso_name: validateIsoName(name.value) };
        byId("isoUploadError").replaceChildren();
        if (!applyFormErrors(form, errors)) return;

        onProgress(0);
        setUploading(true);
        const upload = uploadISO({ file: selected, isoName: name.value, arch: arch.value, onProgress });
        iso.upload = upload;
        try {
            await upload.promise;
            if (iso.upload === upload) showReceipt();
        } catch (error) {
            if (iso.upload !== upload) return;
            setUploading(false);
            byId("isoUploadError").innerHTML = renderErrorNotice(error);
        } finally {
            if (iso.upload === upload) iso.upload = null;
        }
    };
}

export async function render(ctx) {
    ctx.container.innerHTML = `
        <header class="page-header">
            <div class="page-title-group">
                <h1 class="page-title">${escapeHtml(ROUTES.iso.title)}</h1>
                <p class="page-desc">管理用于 PXE 装机的系统镜像及其适用架构。</p>
            </div>
            <div class="page-actions">
                <button class="btn btn-primary" id="uploadIso">上传镜像</button>
                <button class="btn" id="refreshIso">刷新</button>
            </div>
        </header>
        <div id="isoError"></div>
        <div class="panel">
            <div class="table-scroll">
                <table aria-label="ISO 镜像列表">
                    <thead><tr><th>镜像名称</th><th>架构</th><th>镜像大小</th><th>SHA-256</th><th>操作</th></tr></thead>
                    <tbody id="isoRows"></tbody>
                </table>
            </div>
        </div>`;
    byId("uploadIso").onclick = () => openUpload();
    byId("refreshIso").onclick = () => refreshList();
    byId("isoRows").onclick = event => {
        const button = event.target.closest("button[data-action]");
        if (!button) return;
        const item = iso.items[button.closest("tr").dataset.index];
        if (button.dataset.action === "copy") copyChecksum(item.iso_sha256_value);
        if (button.dataset.action === "delete") removeIso(item);
    };
    syncActions();
    await refreshList();
}

export function unmount() {
    listSeq++;
    abortUpload();
}
