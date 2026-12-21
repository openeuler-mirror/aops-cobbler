import { addKickstart, deleteKickstart, queryKickstart, stripSuffix, updateKickstart } from "../api.js";
import { appState, ROUTES } from "../state.js";
import {
    applyFormErrors, bindFieldBlurValidation, confirmAction, copyText, escapeHtml, formatBytes,
    preventBlurShift, renderErrorNotice, setFieldError, showToast,
} from "../ui.js";
import { validateKsContent, validateKsName } from "../validators.js";

const kickstart = appState.kickstart;
const byId = id => document.getElementById(id);
const encoder = new TextEncoder();
let requestSeq = 0;
let creating = false;

function fileItem({ ks_name, ks_content }, index) {
    const lines = ks_content ? ks_content.split("\n").length - Number(ks_content.endsWith("\n")) : 0;
    return `
        <button class="file-item" data-index="${index}">
            <span class="mono">${escapeHtml(ks_name)}</span><br>
            <small class="cell-secondary">${lines} 行 · ${formatBytes(encoder.encode(ks_content).length)}</small>
        </button>`;
}

function updateActiveItem() {
    for (const button of byId("ksList").querySelectorAll(".file-item")) {
        const item = kickstart.items[button.dataset.index];
        const active = !creating && item.ks_name === kickstart.selectedName;
        button.classList.toggle("is-active", active);
    }
}

async function loadList(ctx) {
    const seq = ++requestSeq;
    const { keyword } = kickstart;
    const list = byId("ksList");
    byId("ksError").replaceChildren();
    try {
        const items = await queryKickstart(keyword);
        if (seq !== requestSeq) return;
        kickstart.items = items;
        list.innerHTML = items.map(fileItem).join("") ||
            '<div class="empty-state">暂无匹配的模板</div>';
        if (!creating) selectTemplate(ctx);
    } catch (error) {
        if (seq !== requestSeq) return;
        byId("ksError").innerHTML = renderErrorNotice(error);
        if (!kickstart.items.length) list.textContent = "";
    }
}

function selectTemplate(ctx, name = kickstart.selectedName) {
    const item = kickstart.items.find(entry => entry.ks_name === name) ?? kickstart.items[0];
    const draft = byId("ksContent");
    if (!creating && item?.ks_name === kickstart.selectedName && draft && draft.value !== draft.defaultValue) {
        updateActiveItem();
        return;
    }
    creating = false;
    kickstart.selectedName = item?.ks_name ?? "";
    updateActiveItem();
    if (item) {
        renderEditor(ctx, item);
    } else {
        byId("ksEditor").innerHTML = '<div class="empty-state">请选择模板或新建模板</div>';
    }
}

function renderEditor(ctx, item) {
    const base = item ? stripSuffix(item.ks_name, ".ks") : "";
    byId("ksEditor").innerHTML = `
        <form class="form-stack" id="ksForm" novalidate>
            ${creating ? '<div class="notice is-warn">如果模板名称已存在，创建时会覆盖同名的 .ks 文件。</div>' : ""}
            <div class="field">
                <label for="ksName">模板名称</label>
                <div class="row-actions">
                    <div class="field">
                        <input id="ksName" class="input mono" name="ks_name" value="${escapeHtml(base)}"
                            ${creating ? 'placeholder="输入名称，不含后缀"' : "readonly"}>
                    </div>
                    <span class="mono">.ks</span>
                </div>
            </div>
            ${item ? `<div class="toolbar-group">
                <span class="mono">${escapeHtml(item.ks_address)}</span>
                <button class="btn btn-sm" type="button" id="copyKsAddress">复制地址</button>
            </div>` : ""}
            <p class="field-hint">保存前，服务端会用 ksvalidator 检查语法。Cobbler 使用 Cheetah 渲染模板，请将 Shell 中的字面量 <code>$</code> 写成 <code>\\$</code>。<code>rootpw --iscrypted</code> 的密码哈希会自动保护。</p>
            <div id="ksFormError" class="notice is-err mono" role="alert" hidden></div>
            <div class="field">
                <label for="ksContent">模板内容</label>
                <textarea name="ks_content" id="ksContent" class="textarea mono" rows="16" spellcheck="false"></textarea>
            </div>
            <div class="form-actions">
                ${creating ? '<button class="btn" type="button" id="cancelKs">取消</button>' :
                    '<button class="btn btn-danger" type="button" id="deleteKs">删除模板</button>'}
                <button class="btn btn-primary" type="submit">${creating ? "创建模板" : "保存修改"}</button>
            </div>
        </form>`;

    const form = byId("ksForm");
    const { ks_name, ks_content } = form.elements;
    ks_content.defaultValue = item?.ks_content ?? "";
    const validators = { ks_content: validateKsContent };
    if (creating) {
        validators.ks_name = validateKsName;
        byId("cancelKs").onclick = () => selectTemplate(ctx);
        ks_name.focus();
    } else {
        byId("copyKsAddress").onclick = async () => {
            try {
                await copyText(item.ks_address);
                showToast("模板地址已复制", "ok");
            } catch {
                showToast("复制失败，请手动复制地址", "err");
            }
        };
        byId("deleteKs").onclick = async () => {
            const confirmed = await confirmAction({
                title: "删除模板", message: `确定删除模板 ${item.ks_name} 吗？此操作不可撤销。`,
                confirmText: "删除模板", danger: true,
            });
            if (confirmed && form.isConnected) {
                await write(ctx, () => deleteKickstart(base), "模板已删除", "");
            }
        };
    }
    bindFieldBlurValidation(form, validators);
    preventBlurShift(form.querySelector(".form-actions"));
    form.oninput = ({ target }) => {
        const validate = validators[target.name];
        if (validate) setFieldError(target, validate(target.value));
    };
    form.onsubmit = event => {
        event.preventDefault();
        if (kickstart.writing) return;
        byId("ksFormError").hidden = true;
        const ksName = creating ? ks_name.value : base;
        const ksContent = ks_content.value;
        const errors = { ks_content: validateKsContent(ksContent) };
        if (creating) errors.ks_name = validateKsName(ksName);
        if (!applyFormErrors(form, errors)) return;
        const save = creating ? addKickstart : updateKickstart;
        write(ctx, () => save({ ksName, ksContent }), creating ? "模板已创建" : "模板已保存", ksName + ".ks");
    };
}

function lockControls(ctx) {
    for (const field of ctx.container.querySelectorAll("button, input, textarea")) {
        field.disabled = kickstart.writing;
    }
}

async function write(ctx, operation, message, selectedName) {
    if (kickstart.writing) return;
    const wasCreating = creating;
    kickstart.writing = true;
    requestSeq++;
    lockControls(ctx);
    const notice = byId("ksFormError");
    notice.hidden = true;
    try {
        await operation();
        showToast(message, "ok");
        if (wasCreating) {
            kickstart.keyword = "";
            if (byId("ksSearch")) byId("ksSearch").elements.keyword.value = "";
        }
        creating = false;
        kickstart.selectedName = selectedName;
        if (notice.isConnected) {
            byId("ksEditor").replaceChildren();
            byId("ksList").replaceChildren();
            kickstart.items = [];
        }
    } catch (error) {
        if (notice.isConnected) {
            notice.textContent = error.message;
            notice.hidden = false;
            notice.scrollIntoView({ block: "nearest" });
        } else {
            showToast(error.message, "err");
        }
        return;
    } finally {
        kickstart.writing = false;
        if (byId("ksSearch")) lockControls(ctx);
    }
    if (byId("ksSearch")) await loadList(ctx);
}

export async function render(ctx) {
    ctx.container.innerHTML = `
        <header class="page-header">
            <div class="page-title-group">
                <h1 class="page-title">${ROUTES.kickstart.title}</h1>
                <p class="page-desc">查看和编辑自动装机使用的 Kickstart 配置。</p>
            </div>
            <div class="page-actions">
                <button class="btn btn-primary" id="newKs">新建模板</button>
                <button class="btn" id="refreshKs">刷新</button>
            </div>
        </header>
        <div id="ksError"></div>
        <div class="code-split">
            <div class="file-list">
                <form class="file-list-head row-actions" id="ksSearch" role="search">
                    <input class="input" type="search" name="keyword" placeholder="搜索模板" aria-label="搜索模板">
                    <button class="btn btn-sm" type="submit">搜索</button>
                    <button class="text-link" type="button" id="clearKs">清空</button>
                </form>
                <div id="ksList" aria-live="polite">正在加载模板…</div>
            </div>
            <section class="file-editor-pane" id="ksEditor" aria-label="模板编辑器"></section>
        </div>`;

    const search = byId("ksSearch");
    search.elements.keyword.value = kickstart.keyword;
    search.onsubmit = event => {
        event.preventDefault();
        kickstart.keyword = search.elements.keyword.value.trim();
        loadList(ctx);
    };
    byId("clearKs").onclick = () => {
        search.elements.keyword.value = "";
        search.requestSubmit();
    };
    byId("refreshKs").onclick = () => loadList(ctx);
    byId("ksList").onclick = event => {
        const button = event.target.closest(".file-item");
        if (button && !button.classList.contains("is-active")) {
            selectTemplate(ctx, kickstart.items[button.dataset.index].ks_name);
        }
    };
    byId("newKs").onclick = () => {
        if (creating) return;
        creating = true;
        updateActiveItem();
        renderEditor(ctx);
    };
    lockControls(ctx);
    await loadList(ctx);
    if (kickstart.writing && byId("ksSearch") === search) lockControls(ctx);
}

export function unmount() {
    requestSeq++;
    creating = false;
    kickstart.items = [];
}
