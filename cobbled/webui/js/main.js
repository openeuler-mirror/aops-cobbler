import { getHealth } from "./api.js";
import { appState, HEALTH_STATUS_META, ROUTES } from "./state.js";
import { closeDrawer, renderErrorNotice } from "./ui.js";
import * as health from "./views/health.js";

const views = { health };
const container = document.getElementById("mainPane");
const sidebar = document.getElementById("sidebar");
const menuButton = document.getElementById("mobileMenuBtn");
const mobile = matchMedia("(max-width: 860px)");
const ctx = { container, setHealthSnapshot, navigate };
let currentView;

function setHealthSnapshot(snapshot, error = null) {
    appState.health.snapshot = snapshot;
    appState.health.error = error;
    const meta = HEALTH_STATUS_META[snapshot?.data.status] ?? { label: "自检失败", tone: "err" };
    for (const prefix of ["side", "top"]) {
        document.getElementById(prefix + "HealthText").textContent = meta.label;
        document.getElementById(prefix + "HealthDot").className = "status-dot is-" + meta.tone;
    }
    renderHealthError();
}

function renderHealthError() {
    container.querySelector("#healthError")?.remove();
    if (!appState.health.error || appState.route === "health") return;
    const notice = document.createElement("div");
    notice.id = "healthError";
    notice.innerHTML = renderErrorNotice(appState.health.error);
    container.prepend(notice);
}

async function refreshHealth() {
    const seq = ++appState.health.requestSeq;
    try {
        const snapshot = await getHealth();
        if (seq === appState.health.requestSeq) setHealthSnapshot(snapshot);
    } catch (error) {
        if (seq === appState.health.requestSeq) setHealthSnapshot(null, error);
    }
}

function setMenuOpen(open) {
    const wasOpen = sidebar.classList.contains("is-open");
    sidebar.classList.toggle("is-open", open);
    sidebar.inert = mobile.matches && !open;
    container.inert = open;
    document.getElementById("mobileTopbar").inert = open;
    document.getElementById("mobileScrim").hidden = !open;
    menuButton.setAttribute("aria-expanded", String(open));
    if (open) document.getElementById("sidebarCloseBtn").focus();
    else if (wasOpen && mobile.matches) menuButton.focus();
}

function navigate(route) {
    location.hash = Object.hasOwn(ROUTES, route) ? route : "health";
}

async function renderRoute() {
    const requested = location.hash.slice(1);
    const route = Object.hasOwn(ROUTES, requested) ? requested : "health";
    if (requested !== route) history.replaceState(null, "", "#" + route);

    const firstLoad = !currentView;
    currentView?.unmount?.();
    if (document.getElementById("confirmDialog").open) document.getElementById("confirmDialog").close("cancel");
    closeDrawer();
    setMenuOpen(false);
    appState.route = route;
    currentView = views[route];
    for (const link of sidebar.querySelectorAll("[data-view]")) {
        const active = link.dataset.view === route;
        link.classList.toggle("is-active", active);
        if (active) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
    }

    container.replaceChildren();
    if (firstLoad && route !== "health") refreshHealth();
    try {
        await currentView.render(ctx);
    } catch (error) {
        if (appState.route === route) container.innerHTML = renderErrorNotice(error);
    }
    if (appState.route !== route) return;
    renderHealthError();
    if (!firstLoad) container.focus({ preventScroll: true });
    window.scrollTo(0, 0);
}

menuButton.addEventListener("click", () => setMenuOpen(true));
document.getElementById("sidebarCloseBtn").addEventListener("click", () => setMenuOpen(false));
document.getElementById("mobileScrim").addEventListener("click", () => setMenuOpen(false));
sidebar.addEventListener("click", event => {
    if (event.target.closest("a")) setMenuOpen(false);
});
document.addEventListener("keydown", event => {
    if (event.key === "Escape" && sidebar.classList.contains("is-open")) setMenuOpen(false);
});
mobile.addEventListener("change", () => setMenuOpen(false));
window.addEventListener("hashchange", renderRoute);
document.getElementById("endpointHost").textContent = location.host;
renderRoute();
