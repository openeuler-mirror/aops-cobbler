import { deleteScript, queryScript, stripSuffix, uploadScript } from "../api.js";
import { appState, ROUTES } from "../state.js";
import {
    applyFormErrors, bindFieldBlurValidation, closeDrawer, confirmAction, copyText, escapeHtml, formatBytes,
    openDrawer, preventBlurShift, renderErrorNotice, setFieldError, showToast,
} from "../ui.js";
import { validateScriptFile, validateScriptName } from "../validators.js";

const scripts = appState.scripts;
const byId = id => document.getElementById(id);
const maxBytes = 10240;
const encoder = new TextEncoder();

let requestSeq = 0;

function scriptSize(item) {
    return formatBytes(encoder.encode(item.script_content).length);
}

function fileItem(item, index) {
    return `
        <button class="file-item" data-index="${index}">
            <span class="mono">${escapeHtml(item.script_name)}</span><br>
            <small class="cell-secondary">${scriptSize(item)}</small>
        </button>`;
}

async function loadList(ctx) {
    const seq = ++requestSeq;
    const { keyword } = scripts;
    const list = byId("scriptList");
    byId("scriptError").replaceChildren();
    try {
        const items = await queryScript(keyword);
        if (seq !== requestSeq) return;
        scripts.items = items;
        list.innerHTML = items.map(fileItem).join("") ||
            '<div class="empty-state">暂无匹配的脚本</div>';
        const selected = items.find(item => item.script_name === scripts.selectedName);
        preview(ctx, selected ?? items[0]);
    } catch (error) {
        if (seq !== requestSeq) return;
        byId("scriptError").innerHTML = renderErrorNotice(error);
        if (!scripts.items.length) list.textContent = "";
    }
}

function preview(ctx, item) {
    const pane = byId("scriptPreview");
    scripts.selectedName = item?.script_name ?? "";
    for (const button of byId("scriptList").querySelectorAll(".file-item")) {
        button.classList.toggle("is-active", scripts.items[button.dataset.index] === item);
    }
    if (!item) {
        pane.innerHTML = '<div class="empty-state">请选择脚本或上传脚本</div>';
        return;
    }
    pane.innerHTML = `
        <div class="section-head">
            <div class="page-title-group">
                <h2 class="mono">${escapeHtml(item.script_name)}</h2>
                <p class="cell-secondary">约 ${scriptSize(item)}</p>
            </div>
            <div class="page-actions">
                <button class="btn btn-sm" id="copyScript">复制源码</button>
                <button class="btn btn-sm btn-danger" id="deleteScript">删除脚本</button>
            </div>
        </div>
        <pre class="code-block"><code>${escapeHtml(item.script_content)}</code></pre>`;
    byId("copyScript").onclick = async () => {
        try {
            await copyText(item.script_content);
            showToast("脚本源码已复制", "ok");
        } catch {
            showToast("复制失败，请手动复制源码", "err");
        }
    };
    byId("deleteScript").disabled = scripts.writing;
    byId("deleteScript").onclick = async () => {
        const confirmed = await confirmAction({
            title: "删除脚本", message: `确定删除脚本 ${item.script_name} 吗？此操作不可撤销。`,
            confirmText: "删除脚本", danger: true,
        });
        if (confirmed && pane.isConnected) {
            await write(ctx, () => deleteScript(item.script_name));
        }
    };
}

function validateSize(bytes) {
    if (!bytes) return "脚本内容不能为空";
    return bytes > maxBytes ? `脚本大小不能超过 ${maxBytes} 字节` : "";
}

function uploadDrawer(ctx) {
    openDrawer({
        title: "上传脚本",
        body: `
            <p class="notice is-warn">请提交普通 Shell 脚本。装机时会自动转义 <code>$</code>，无需手动转义。服务端使用 <code>bash -n</code> 检查语法，大小上限为 ${maxBytes} 字节（以服务端配置为准）。上传会覆盖同名的 .sh 文件。</p>
            <div id="scriptDrawerError" class="notice is-err mono" role="alert" hidden></div>
            <form class="form-stack" id="scriptForm" novalidate>
                <div class="field">
                    <label for="scriptName">脚本名称（不含 .sh）</label>
                    <input class="input mono" name="script_name" id="scriptName" placeholder="post_init">
                </div>
                <div class="radio-group" role="radiogroup" aria-label="输入方式">
                    <label class="radio-option"><input type="radio" name="mode" value="file" checked>选择文件</label>
                    <label class="radio-option"><input type="radio" name="mode" value="inline">在线编写</label>
                </div>
                <div class="field" id="fileField">
                    <label for="scriptFile">脚本文件</label>
                    <input class="input" type="file" id="scriptFile" name="script_file" accept=".sh">
                </div>
                <div class="field" id="inlineField" hidden>
                    <label for="scriptContent">脚本内容</label>
                    <textarea name="script_content" class="textarea mono" id="scriptContent" spellcheck="false"
                        placeholder="#!/bin/bash\n..." aria-describedby="scriptBytes"></textarea>
                    <span class="field-hint tabular" id="scriptBytes">0 / ${maxBytes} 字节（UTF-8）</span>
                </div>
                <div class="form-actions">
                    <button class="btn" type="button" id="cancelUpload">取消</button>
                    <button class="btn btn-primary" type="submit">上传脚本</button>
                </div>
            </form>`,
    });
    const form = byId("scriptForm");
    const { script_name, script_file, script_content, mode } = form.elements;
    const notice = byId("scriptDrawerError");
    const validateFile = file => validateScriptFile(file, maxBytes);
    bindFieldBlurValidation(form, {
        script_name: validateScriptName,
        script_file: validateFile,
        script_content: value => validateSize(encoder.encode(value).length),
    });
    byId("cancelUpload").onclick = closeDrawer;
    preventBlurShift(form.querySelector(".form-actions"));
    script_name.oninput = () => setFieldError(script_name, validateScriptName(script_name.value));
    for (const radio of mode) {
        radio.onchange = () => {
            byId("fileField").hidden = mode.value !== "file";
            byId("inlineField").hidden = mode.value !== "inline";
            notice.hidden = true;
        };
    }
    let suggestion = "";
    script_file.onchange = () => {
        const file = script_file.files[0];
        setFieldError(script_file, validateFile(file));
        if (!file?.name.endsWith(".sh")) return;
        if (!script_name.value || script_name.value === suggestion) {
            suggestion = stripSuffix(file.name, ".sh").replace(/[^A-Za-z0-9_-]+/g, "-").slice(0, 128);
            script_name.value = suggestion;
            setFieldError(script_name, validateScriptName(suggestion));
        }
    };
    script_content.oninput = () => {
        const bytes = encoder.encode(script_content.value).length;
        byId("scriptBytes").textContent = `${bytes} / ${maxBytes} 字节（UTF-8）`;
        setFieldError(script_content, validateSize(bytes));
    };
    form.onsubmit = event => {
        event.preventDefault();
        if (scripts.writing) return;
        notice.hidden = true;
        const scriptName = script_name.value;
        const inline = mode.value === "inline";
        const content = script_content.value;
        const errors = { script_name: validateScriptName(scriptName) };
        if (inline) errors.script_content = validateSize(encoder.encode(content).length);
        else errors.script_file = validateFile(script_file.files[0]);
        if (!applyFormErrors(form, errors)) return;
        const file = inline ? new Blob([content], { type: "text/x-shellscript" }) : script_file.files[0];
        write(ctx, () => uploadScript({ file, scriptName }), scriptName + ".sh");
    };
}

function lockControls() {
    byId("newScript").disabled = scripts.writing;
    const remove = byId("deleteScript");
    if (remove) remove.disabled = scripts.writing;
    const form = byId("scriptForm");
    if (form) {
        for (const field of form.elements) field.disabled = scripts.writing;
    }
}

async function write(ctx, operation, uploadedName) {
    if (scripts.writing) return;
    scripts.writing = true;
    lockControls();
    const notice = byId("scriptDrawerError");
    try {
        await operation();
        if (notice?.isConnected) closeDrawer();
        showToast(uploadedName ? "脚本已上传" : "脚本已删除", "ok");
        if (uploadedName) {
            scripts.selectedName = uploadedName;
            scripts.keyword = "";
            if (byId("scriptSearch")) byId("scriptSearch").elements.keyword.value = "";
        }
    } catch (error) {
        if (notice?.isConnected) {
            notice.textContent = error.message;
            notice.hidden = false;
            notice.scrollIntoView({ block: "nearest" });
        } else {
            showToast(error.message, "err");
        }
        return;
    } finally {
        scripts.writing = false;
        if (byId("scriptSearch")) lockControls();
    }
    if (byId("scriptSearch")) await loadList(ctx);
}

export async function render(ctx) {
    ctx.container.innerHTML = `
        <header class="page-header">
            <div class="page-title-group">
                <h1 class="page-title">${ROUTES.scripts.title}</h1>
                <p class="page-desc">管理系统安装完成后执行的 Shell 脚本。</p>
            </div>
            <div class="page-actions">
                <button class="btn btn-primary" id="newScript">上传脚本</button>
                <button class="btn" id="refreshScripts">刷新</button>
            </div>
        </header>
        <div id="scriptError"></div>
        <div class="code-split">
            <div class="file-list">
                <form class="file-list-head row-actions" id="scriptSearch" role="search">
                    <input class="input" type="search" name="keyword" placeholder="搜索脚本" aria-label="搜索脚本">
                    <button class="btn btn-sm" type="submit">搜索</button>
                    <button class="text-link" type="button" id="clearScripts">清空</button>
                </form>
                <div id="scriptList" aria-live="polite">正在加载脚本…</div>
            </div>
            <section class="file-editor-pane" id="scriptPreview" aria-label="脚本预览"></section>
        </div>`;

    const search = byId("scriptSearch");
    search.elements.keyword.value = scripts.keyword;
    search.onsubmit = event => {
        event.preventDefault();
        scripts.keyword = search.elements.keyword.value.trim();
        loadList(ctx);
    };
    byId("clearScripts").onclick = () => {
        search.elements.keyword.value = "";
        search.requestSubmit();
    };
    byId("refreshScripts").onclick = () => loadList(ctx);
    byId("scriptList").onclick = event => {
        const button = event.target.closest(".file-item");
        if (button) preview(ctx, scripts.items[button.dataset.index]);
    };
    byId("newScript").onclick = () => uploadDrawer(ctx);
    lockControls();
    await loadList(ctx);
}

export function unmount() {
    requestSeq++;
    scripts.items = [];
}
