export const HOST_STATUS_META = {
    0: { label: "裸机", tone: "idle" },
    1: { label: "已安装", tone: "ok" },
    2: { label: "已纳管", tone: "ok" },
    3: { label: "装机中", tone: "info" },
    4: { label: "安装失败", tone: "err" },
};

export const CLEANUP_STATE_META = {
    none: { label: "无任务", tone: "idle" },
    pending: { label: "待清理", tone: "warn" },
    done: { label: "已完成", tone: "ok" },
};

export const HEALTH_STATUS_META = {
    ok: { label: "服务正常", tone: "ok" },
    degraded: { label: "服务降级", tone: "warn" },
    unhealthy: { label: "服务异常", tone: "err" },
};

export const ROUTES = {
    hosts: { title: "主机与装机" },
    iso: { title: "ISO 镜像" },
    kickstart: { title: "Kickstart 模板" },
    scripts: { title: "装机脚本" },
    health: { title: "系统自检" },
};

export const DEFAULT_ARCH_OPTIONS = ["x86_64", "aarch64"];

export function isCleanupActive(host) {
    const state = host.cleanup?.state;
    return Boolean(state) && state !== "none" && state !== "done";
}

export function isHostLocked(host) {
    return (Boolean(host.installation_round) && host.status === 3) || isCleanupActive(host);
}

export function canCancelHost(host) {
    return host.status === 3;
}

export function hasActiveHostWork(hosts) {
    return hosts.some(host => host.status === 3 || isCleanupActive(host));
}

export function getSelectedHosts(state) {
    const { items, selectedIds } = state.hosts;
    return items.filter(host => selectedIds.has(host.host_id));
}

export const appState = {
    route: "hosts",
    health: { snapshot: null, error: null, requestSeq: 0 },
    hosts: {
        items: [],
        pageNo: 1,
        pageSize: 20,
        totalCount: 0,
        totalPage: 0,
        filters: { keyword: "", status: [], cleanup_state: [] },
        selectedIds: new Set(),
        requestSeq: 0,
        writing: false,
    },
    iso: { items: [], upload: null, writing: false },
    kickstart: { items: [], keyword: "", selectedName: "", writing: false },
    scripts: { items: [], keyword: "", selectedName: "", writing: false },
    drawer: { open: false, title: "" },
};
