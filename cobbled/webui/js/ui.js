import { appState } from "./state.js";

const byId = id => document.getElementById(id);
const entities = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

export function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, char => entities[char]);
}

export function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) return "—";
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    let index = 0;
    while (bytes >= 1024 && index < units.length - 1) {
        bytes /= 1024;
        index++;
    }
    return Number(bytes.toFixed(2)) + " " + units[index];
}

export function formatDateTime(value) {
    if (value == null || value === "") return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleString("sv-SE", { hour12: false });
}

export function renderStatusCell({ label = "未知", tone = "idle" } = {}) {
    return `<span class="status-cell status-${escapeHtml(tone)}">${escapeHtml(label)}</span>`;
}

export function renderErrorNotice(error) {
    const status = error?.status ? "HTTP " + error.status + " · " : "";
    const message = error?.message || error || "请求失败，请稍后重试";
    return `<div class="notice is-err" role="alert">${escapeHtml(status + message)}</div>`;
}

// Keep announcements in the active modal's accessible subtree.
function placeToastStack() {
    const parent = document.querySelector(".confirm-dialog[open]") || document.querySelector(".drawer[open]");
    (parent || document.body).append(byId("toastStack"));
}

export function showToast(message, tone = "info", duration = 3500) {
    const toast = document.createElement("div");
    toast.className = "toast is-" + tone;
    toast.textContent = message;
    placeToastStack();
    byId("toastStack").append(toast);
    setTimeout(() => toast.remove(), duration);
}

export function updateDrawerBody(content) {
    const body = byId("drawerBody");
    if (typeof content === "string") body.innerHTML = content;
    else body.replaceChildren(content);
    body.scrollTop = 0;
}

export function isDrawerOpen() {
    return appState.drawer.open;
}

let drawerCloseCallback = null;

export function openDrawer({ title, body = "", onClose = null }) {
    const drawer = byId("drawer");
    if (drawer.open && drawerCloseCallback) {
        const prevClose = drawerCloseCallback;
        drawerCloseCallback = null;
        prevClose();
    }
    drawerCloseCallback = onClose;
    byId("drawerTitle").textContent = title;
    appState.drawer.title = title;
    updateDrawerBody(body);
    if (drawer.open) return;

    byId("drawerBackdrop").hidden = false;
    byId("drawerCloseBtn").onclick = closeDrawer;
    byId("drawerBackdrop").onclick = closeDrawer;
    drawer.onclick = event => {
        if (event.target === drawer && event.clientX < drawer.getBoundingClientRect().left) closeDrawer();
    };
    drawer.oncancel = event => {
        event.preventDefault();
        closeDrawer();
    };
    appState.drawer.open = true;
    drawer.showModal();
}

export function closeDrawer() {
    if (!isDrawerOpen()) return;
    const onClose = drawerCloseCallback;
    drawerCloseCallback = null;
    if (onClose) onClose();
    byId("drawer").close();
    byId("drawerBackdrop").hidden = true;
    appState.drawer.open = false;
    appState.drawer.title = "";
    placeToastStack();
    updateDrawerBody("");
}

export function confirmAction({ title = "确认操作", message, confirmText = "确认", danger = false }) {
    const dialog = byId("confirmDialog");
    if (dialog.open) return Promise.resolve(false);
    const submit = byId("confirmSubmit");
    submit.textContent = confirmText;
    submit.className = danger ? "btn btn-danger" : "btn btn-primary";
    byId("confirmTitle").textContent = title;
    byId("confirmMessage").textContent = message;
    byId("confirmBackdrop").hidden = false;
    dialog.returnValue = "cancel";
    return new Promise(resolve => {
        dialog.addEventListener("close", () => {
            byId("confirmBackdrop").hidden = true;
            placeToastStack();
            resolve(dialog.returnValue === "confirm");
        }, { once: true });
        dialog.showModal();
    });
}

let errorId = 0;

export function setFieldError(field, message) {
    if (!field) return;
    let error = field.dataset.errorId && byId(field.dataset.errorId);
    if (!message) {
        field.removeAttribute("aria-invalid");
        if (error) error.textContent = "";
        return;
    }
    if (!error) {
        error = document.createElement("div");
        error.className = "field-error";
        error.id = "field-error-" + ++errorId;
        error.setAttribute("role", "alert");
        field.after(error);
        field.dataset.errorId = error.id;
        const hint = field.getAttribute("aria-describedby");
        field.setAttribute("aria-describedby", hint ? hint + " " + error.id : error.id);
    }
    field.setAttribute("aria-invalid", "true");
    error.textContent = message;
}

export function clearFormErrors(form) {
    for (const field of form.querySelectorAll('[aria-invalid="true"]')) setFieldError(field, "");
}

export function applyFormErrors(form, errors) {
    clearFormErrors(form);
    let first;
    for (const field of form.elements) {
        if (!Object.hasOwn(errors, field.name) || !errors[field.name]) continue;
        setFieldError(field, errors[field.name]);
        first ??= field;
    }
    first?.focus();
    return !first;
}

export function bindFieldBlurValidation(form, validators) {
    function onBlur({ target }) {
        if (!Object.hasOwn(validators, target.name)) return;
        const value = target.type === "file" ? target.files[0] : target.value;
        setFieldError(target, validators[target.name](value, target));
    }
    form.addEventListener("blur", onBlur, true);
    return () => form.removeEventListener("blur", onBlur, true);
}

export function preventBlurShift(target) {
    target.addEventListener("mousedown", event => {
        if (event.target.closest("button")) event.preventDefault();
    });
}

export async function copyText(text) {
    if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        return;
    }

    // The management network may serve the console over plain HTTP.
    const previous = document.activeElement;
    const field = document.createElement("textarea");
    field.value = text;
    field.readOnly = true;
    field.style.cssText = "position: fixed; top: 0; left: 0; opacity: 0";
    (previous?.closest?.("dialog") || document.body).append(field);
    try {
        field.select();
        if (!document.execCommand("copy")) throw new Error("复制失败，请手动复制");
    } finally {
        field.remove();
        previous?.focus?.({ preventScroll: true });
    }
}

export function downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.download = filename;
    link.href = url;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}
