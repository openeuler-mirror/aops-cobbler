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
        powerCache: new Map(),
        requestSeq: 0,
        writing: false,
    },
    iso: { items: [], upload: null, writing: false },
    kickstart: { items: [], keyword: "", selectedName: "", writing: false },
    scripts: { items: [], keyword: "", selectedName: "", writing: false },
    drawer: { open: false, title: "" },
};

export const BMC_CHECK_META = {
    skipped: { label: "已跳过", tone: "idle" },
    passed: { label: "检测通过", tone: "ok" },
    failed: { label: "检测失败", tone: "err" },
    unknown: { label: "状态未知", tone: "idle" },
};

export const POWER_STATE_META = {
    on: { label: "已开机", tone: "ok" },
    off: { label: "已关机", tone: "idle" },
    unknown: { label: "未知", tone: "warn" },
};

export const POWER_ACTION_META = {
    power_on: { label: "开机", danger: false },
    power_soft: { label: "正常关机", danger: false },
    power_off: { label: "强制关机", danger: true },
    power_reset: { label: "强制重启", danger: true },
};

export const POWER_RESULT_META = {
    succeed: { label: "成功", tone: "ok" },
    accepted: { label: "已受理", tone: "info" },
    skipped: { label: "已跳过", tone: "idle" },
    failed: { label: "失败", tone: "err" },
    unknown: { label: "结果未知", tone: "warn" },
};

export const MAX_POWER_BATCH_SIZE = 10;

export function getBmcPowerMode(state = appState) {
    const mode = state?.health?.snapshot?.data?.bmc_power_mode;
    return ["query", "control"].includes(mode) ? mode : "off";
}

export function isPowerControlDisabled(host, cachedPower, action) {
    if (host.status === 3 || isCleanupActive(host)) return true;
    if (action === "power_on") return cachedPower?.power_state === "on";
    return ["power_soft", "power_off", "power_reset"].includes(action) && cachedPower?.power_state === "off";
}

export function clearHostPowerCache(state, hostIds) {
    for (const id of hostIds) state.hosts.powerCache.delete(id);
}
