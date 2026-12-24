/**
 * @typedef {{code: number, msg: string, data?: any}} ApiResult
 * @typedef {{host_name: string, host_mac: string, bmc_ip: string, bmc_user_name: string,
 *   bmc_passwd: string, host_ip?: string, host_id?: string, status?: number}} Host
 * @typedef {{ksName: string, ksContent: string}} Kickstart
 * @typedef {{host_id?: string, bmc_ip: string, host_ip?: string}} InstallHost
 * @typedef {{host_id?: string, bmc_ip?: string, installation_round?: string}} CancelHost
 */

export class ApiError extends Error {
    constructor(message, { status = 0, code = null, data = null } = {}) {
        super(message);
        this.name = "ApiError";
        this.status = status;
        this.code = code;
        this.data = data;
    }
}

export function stripSuffix(name, ext) {
    const suffix = ext.startsWith(".") ? ext : "." + ext;
    return typeof name === "string" && name.endsWith(suffix) ? name.slice(0, -suffix.length) : name;
}

function jsonBody(payload) {
    return {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
    };
}

async function request(path, options) {
    try {
        return await fetch("/cobbler/" + path, options);
    } catch (error) {
        throw new ApiError(error.name === "AbortError" ? "请求已取消" : "网络连接失败，请检查服务地址和网络");
    }
}

function checkResult(status, body) {
    if (status < 200 || status >= 300 || body?.code >= 400) {
        throw new ApiError(body?.msg || "请求失败 (HTTP " + status + ")", {
            status, code: body?.code, data: body?.data,
        });
    }
    if (body == null || typeof body !== "object") {
        throw new ApiError("服务返回了无效的 JSON 数据", { status });
    }
    return body;
}

async function readJson(response) {
    try {
        return await response.json();
    } catch {
        throw new ApiError("无法读取服务返回的 JSON 数据", { status: response.status });
    }
}

function checkEnvelope(status, body) {
    checkResult(status, body);
    if (!Number.isInteger(body.code)) {
        throw new ApiError("服务响应缺少状态码", { status });
    }
    return body;
}

async function result(path, options) {
    const response = await request(path, options);
    return checkEnvelope(response.status, await readJson(response));
}

async function list(path, options) {
    const response = await request(path, options);
    const body = checkResult(response.status, await readJson(response));
    if (!Array.isArray(body)) throw new ApiError("服务未返回列表", { status: response.status });
    return body;
}

async function download(path, options, mediaType) {
    const response = await request(path, options);
    const type = response.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase();
    if (!response.ok || (type !== "application/octet-stream" && type !== mediaType)) {
        const body = await readJson(response);
        checkResult(response.status, body);
        throw new ApiError(body.msg || "服务未返回文件", { status: response.status, code: body.code, data: body.data });
    }
    try {
        return await response.blob();
    } catch {
        throw new ApiError("文件下载中断", { status: response.status });
    }
}

/**
 * @param {{page_no: number, page_size: number, keyword?: string, status?: number|number[],
 *   cleanup_state?: string|string[], host_name?: string, host_id?: string, host_mac?: string,
 *   bmc_ip?: string, host_ip?: string}} params
 * @param {{signal?: AbortSignal}} options
 */
export function queryHosts({ page_no, page_size, ...filters }, { signal } = {}) {
    const payload = { page_no, page_size };
    for (const [key, value] of Object.entries(filters)) {
        if (value == null || value === "" || (Array.isArray(value) && !value.length)) continue;
        payload[key] = value;
    }
    return result("queryHosts", { ...jsonBody(payload), signal });
}

export async function getHostTemplateFile() {
    const blob = await download("getHostTemplateFile", { method: "GET" }, "text/csv");
    return { blob, filename: "template.csv" };
}

/** @param {Host} payload */
export function addHost(payload) {
    return result("addHost", jsonBody(payload));
}

/** @param {Host[]} hostList */
export function batchAddHost(hostList) {
    return result("batchAddHost", jsonBody({ host_list: hostList }));
}

/** @param {Host & {host_id: string, status: number}} payload */
export function updateHost(payload) {
    return result("updateHost", jsonBody(payload));
}

/** @param {string[]} hostList */
export function deleteHost(hostList) {
    return result("deleteHost", jsonBody({ host_list: hostList }));
}

/**
 * @param {{host_list: InstallHost[], iso_name: string, arch: string, ks_name: string,
 *   script_name?: string, install_rpm?: string, gateway?: string, reuse_host_ip?: boolean}} payload
 */
function installBody(payload) {
    return jsonBody({
        ...payload,
        iso_name: stripSuffix(payload.iso_name, ".iso"),
        ks_name: stripSuffix(payload.ks_name, ".ks"),
        script_name: stripSuffix(payload.script_name, ".sh"),
    });
}

export function autoInstall(payload) {
    return result("autoInstall", installBody(payload));
}

export function precheckInstall(payload, { signal } = {}) {
    return result("precheckInstall", { ...installBody(payload), signal });
}

/** @param {{host_list: CancelHost[], power_action?: "none"|"boot_disk"|"power_off"}} payload */
export function cancelInstall(payload) {
    return result("cancelInstall", jsonBody(payload));
}

/** @param {string} logFileName */
export async function downloadLogFile(logFileName) {
    const base = stripSuffix(logFileName, ".log");
    const blob = await download("downloadLogFile", jsonBody({ log_file_name: base }), "application/zip");
    return { blob, filename: base + ".zip" };
}

/** @returns {Promise<Array<{iso_name: string, arch: string, iso_size: number, iso_sha256_value: string}>>} */
export function queryISO() {
    return list("queryISO", { method: "GET" });
}

/**
 * @param {{file: File, isoName: string, arch: string, onProgress?: (percent: number) => void}} options
 * @returns {{promise: Promise<ApiResult>, abort: () => void}}
 */
export function uploadISO({ file, isoName, arch, onProgress }) {
    const xhr = new XMLHttpRequest();
    const promise = new Promise((resolve, reject) => {
        const form = new FormData();
        form.append("file", file);
        form.append("iso_name", stripSuffix(isoName, ".iso"));
        form.append("arch", arch);
        xhr.upload.onprogress = event => {
            if (event.lengthComputable && event.total) {
                onProgress?.(Math.round(event.loaded * 100 / event.total));
            }
        };
        xhr.onerror = () => reject(new ApiError("镜像上传失败，请检查网络连接"));
        xhr.ontimeout = () => reject(new ApiError("镜像上传超时"));
        xhr.onabort = () => reject(new ApiError("镜像上传已取消"));
        xhr.onload = () => {
            try {
                resolve(checkEnvelope(xhr.status, JSON.parse(xhr.responseText)));
            } catch (error) {
                reject(error instanceof ApiError ? error : new ApiError("服务未返回 JSON", { status: xhr.status }));
            }
        };
        try {
            xhr.open("POST", "/cobbler/uploadISO");
            xhr.send(form);
        } catch {
            reject(new ApiError("无法上传镜像，请检查网络连接"));
        }
    });
    return { promise, abort: () => xhr.abort() };
}

/** @param {{isoName: string, arch: string}} options */
export function deleteISO({ isoName, arch }) {
    return result("deleteISO", jsonBody({ iso_name: stripSuffix(isoName, ".iso"), arch }));
}

/** @returns {Promise<Array<{ks_name: string, ks_content: string, ks_address: string}>>} */
export function queryKickstart(ksName = "") {
    return list("queryKickstart", jsonBody(ksName ? { ks_name: ksName } : {}));
}

/** @param {Kickstart} options */
export function addKickstart({ ksName, ksContent }) {
    return result("addKickstart", jsonBody({ ks_name: stripSuffix(ksName, ".ks"), ks_content: ksContent }));
}

/** @param {Kickstart} options */
export function updateKickstart({ ksName, ksContent }) {
    return result("updateKickstart", jsonBody({ ks_name: stripSuffix(ksName, ".ks"), ks_content: ksContent }));
}

/** @param {string} ksName */
export function deleteKickstart(ksName) {
    return result("deleteKickstart", jsonBody({ ks_name: stripSuffix(ksName, ".ks") }));
}

/** @returns {Promise<Array<{script_name: string, script_content: string}>>} */
export function queryScript(scriptName = "") {
    return list("queryScript", jsonBody(scriptName ? { script_name: scriptName } : {}));
}

/** @param {{file: File|Blob, scriptName: string}} options */
export function uploadScript({ file, scriptName }) {
    const base = stripSuffix(scriptName, ".sh");
    const form = new FormData();
    form.append("script_file", file, file.name || base + ".sh");
    form.append("script_name", base);
    return result("uploadScript", { method: "POST", body: form });
}

/** @param {string} scriptName */
export function deleteScript(scriptName) {
    return result("deleteScript", jsonBody({ script_name: stripSuffix(scriptName, ".sh") }));
}

function isHealthSnapshot(body) {
    const checks = body?.data?.checks;
    return checks != null && typeof checks === "object" && !Array.isArray(checks);
}

/** @param {{mode?: "full"|"live", refresh?: boolean}} options */
export async function getHealth({ mode = "full", refresh = false } = {}) {
    const query = new URLSearchParams();
    if (mode !== "full") query.set("mode", mode);
    if (refresh) query.set("refresh", "1");
    const qs = query.toString();
    const response = await request(qs ? "health?" + qs : "health", { method: "GET" });
    const body = await readJson(response);
    const hasChecks = isHealthSnapshot(body);
    if (response.status !== 503 || !hasChecks) checkResult(response.status, body);
    const { code, msg, data } = body;
    if (!hasChecks) throw new ApiError(msg || "自检响应缺少检查结果", { status: response.status, code, data });
    return { httpStatus: response.status, code, msg, data };
}

export function queryPowerStatus(hostIds) {
    return result("queryPowerStatus", jsonBody({ host_list: hostIds.map(host_id => ({ host_id })) }));
}

export function controlPower(hostIds, action) {
    return result("controlPower", jsonBody({ host_list: hostIds.map(host_id => ({ host_id })), action }));
}

export function queryInstallProgress(hostId, { signal } = {}) {
    return result("queryInstallProgress", { ...jsonBody({ host_id: hostId }), signal });
}

export function queryInstallLog({ host_id, expected_round_id, expected_file_token, offset, limit }, { signal } = {}) {
    const payload = { host_id };
    for (const [key, value] of Object.entries({ expected_round_id, expected_file_token, offset, limit })) {
        if (value != null) payload[key] = value;
    }
    return result("queryInstallLog", { ...jsonBody(payload), signal });
}
