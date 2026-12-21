const HOST_LABEL = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/;
const MAC = /^(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const BASE_NAME = /^[A-Za-z0-9_-]{1,128}$/;
const RPM_NAME = /^[A-Za-z0-9][A-Za-z0-9._+-]*$/;

export function validateHostName(value) {
    if (typeof value !== "string" || !value || value.length > 63) {
        return "主机名长度须为 1 至 63 个字符";
    }
    return value.split(".").every(label => HOST_LABEL.test(label))
        ? "" : "主机名各段只能含字母、数字和连字符，且须以字母或数字开头和结尾";
}

export function validateHostMac(value) {
    return typeof value === "string" && MAC.test(value)
        ? "" : "请输入 6 组两位十六进制数，用冒号或连字符分隔";
}

export function validateIpv4(value, { required = true, label = "IP 地址" } = {}) {
    if (value == null || value === "") {
        return required ? label + "不能为空" : "";
    }
    const parts = typeof value === "string" ? value.split(".") : [];
    const valid = parts.length === 4 && parts.every(part =>
        /^(0|[1-9][0-9]{0,2})$/.test(part) && Number(part) <= 255);
    return valid ? "" : label + "须为 IPv4 地址，不能含前导零、空格或掩码";
}

export function validateBmcIp(value) {
    return validateIpv4(value, { label: "BMC IP" });
}

export function validateOptionalHostIp(value) {
    return validateIpv4(value, { required: false, label: "主机 IP" });
}

export function validateGateway(value) {
    return validateIpv4(value, { required: false, label: "网关" });
}

function codePointLength(value) {
    return Array.from(value).length;
}

function validCredential(value) {
    return typeof value === "string" && value !== "" && codePointLength(value) <= 128;
}

export function validateBmcUserName(value) {
    return validCredential(value) ? "" : "BMC 用户名长度须为 1 至 128 个字符";
}

export function validateBmcPasswd(value, { isEdit = false } = {}) {
    if (isEdit && value === "") return "";
    return validCredential(value) ? "" : "BMC 密码长度须为 1 至 128 个字符";
}

export function validateHostStatus(value) {
    return Number.isInteger(value) && value >= 0 && value <= 4 ? "" : "主机状态须为 0 至 4 的整数";
}

export function validateUuid(value, { canonicalLowercase = false } = {}) {
    if (canonicalLowercase) {
        return typeof value === "string" && UUID.test(value) && value === value.toLowerCase()
            ? "" : "装机轮次须为带连字符的小写 UUID";
    }
    return typeof value === "string" && UUID.test(value.trim()) ? "" : "请输入带连字符的 UUID";
}

function validateBaseName(value, label) {
    return typeof value === "string" && BASE_NAME.test(value)
        ? "" : label + "只能含 1 至 128 个字母、数字、下划线或连字符";
}

export function validateIsoName(value) {
    const error = validateBaseName(value, "镜像名称");
    if (error) return error;
    return /[-_](x86|aarch64)/.test(value) ? "镜像名称不能包含 -x86、_x86、-aarch64 或 _aarch64" : "";
}

export function suggestIsoName(filename) {
    if (typeof filename !== "string") return "";
    return filename.replace(/\.iso$/i, "")
        .replace(/[^A-Za-z0-9_-]+/g, "-")
        .replace(/[-_](x86(?:_64)?|aarch64)/gi, "")
        .slice(0, 128);
}

function validateFile(file, suffix, maxBytes) {
    if (!file || typeof file.name !== "string" || !file.name) return "请选择文件";
    if (!file.name.endsWith(suffix) || !/[^.]/.test(file.name.slice(0, -suffix.length))) {
        return "文件名须以 " + suffix + " 结尾";
    }
    if (maxBytes != null && file.size > maxBytes) return "文件大小不能超过 " + maxBytes + " 字节";
    return "";
}

export function validateIsoFile(file, maxBytes) {
    return validateFile(file, ".iso", maxBytes);
}

export function validateKsName(value) {
    return validateBaseName(value, "模板名称");
}

export function validateKsContent(value) {
    return typeof value === "string" && value !== "" ? "" : "模板内容不能为空";
}

export function validateScriptName(value) {
    return validateBaseName(value, "脚本名称");
}

export function validateScriptFile(file, maxBytes = 10240) {
    return validateFile(file, ".sh", maxBytes);
}

export function validateInstallRpm(value) {
    if (value == null || value === "") return "";
    if (typeof value !== "string" || codePointLength(value) > 256) {
        return "软件包列表总长度不能超过 256 个字符";
    }
    const names = value.split(",").map(name => name.trim()).filter(Boolean);
    if (names.length > 10) return "最多指定 10 个软件包";
    return names.every(name => RPM_NAME.test(name))
        ? "" : "包名须以字母或数字开头，只能含字母、数字、点、下划线、加号和连字符";
}

export function findAutoInstallHostIpErrors(items) {
    if (!Array.isArray(items) || !items.length || items.length > 100) {
        return { batch: "请选择 1 至 100 台主机", rows: {} };
    }
    const rows = {};
    const seen = new Set();
    for (const [index, host] of items.entries()) {
        const error = validateBmcIp(host?.bmc_ip) || validateOptionalHostIp(host?.host_ip);
        if (error) {
            rows[index] = "第 " + (index + 1) + " 台主机的" + error;
            continue;
        }
        if (!host.host_ip) continue;
        if (seen.has(host.host_ip)) {
            rows[index] = "批内主机 IP 重复，请检查 " + host.host_ip;
            continue;
        }
        seen.add(host.host_ip);
    }
    return { batch: "", rows };
}

export function validateAutoInstallHostIps(items) {
    const { batch, rows } = findAutoInstallHostIpErrors(items);
    if (batch) return batch;
    const first = Object.values(rows)[0];
    return first || "";
}

const REQUIRED_COLUMNS = ["host_name", "host_mac", "bmc_ip", "bmc_user_name", "bmc_passwd"];
const CSV_FIELDS = {
    host_name: validateHostName,
    host_mac: validateHostMac,
    bmc_ip: validateBmcIp,
    bmc_user_name: validateBmcUserName,
    bmc_passwd: validateBmcPasswd,
    host_ip: validateOptionalHostIp,
    host_id: validateUuid,
    status: validateHostStatus,
};

function* csvRecords(text) {
    let line = 1;
    let start = 1;
    let cells = [];
    let field = "";
    let quoted = false;
    let closed = false;
    let error = "";
    for (let i = 0; i <= text.length; i++) {
        const ch = text[i];
        if (quoted && ch !== undefined) {
            if (ch === '"' && text[i + 1] === '"') {
                field += '"';
                i++;
            } else if (ch === '"') {
                quoted = false;
                closed = true;
            } else {
                field += ch;
                if (ch === "\n") line++;
            }
            continue;
        }

        if (ch === "," || ch === "\n" || ch === "\r" || ch === undefined) {
            if (quoted) error = "引号未闭合";
            if (cells.length || field.trim() || closed || error || ch === ",") {
                cells.push(field.trim());
            }
            field = "";
            closed = false;
            if (ch === ",") continue;
            if (cells.length) yield { line: start, cells, error };
            if (ch === "\r" && text[i + 1] === "\n") i++;
            start = ++line;
            cells = [];
            error = "";
        } else if (ch === '"' && !closed && !field.trim()) {
            quoted = true;
        } else {
            if (ch === '"' || (closed && ch.trim())) error = "引号位置不正确";
            field += ch;
        }
    }
}

function validateCsvRow({ line, cells, error }, header) {
    const host = {};
    const errors = {};
    if (error) errors.csv = error;
    else if (cells.length !== header.length) errors.csv = "列数与表头不一致";

    for (const [key, validate] of Object.entries(CSV_FIELDS)) {
        const value = cells[header.indexOf(key)] ?? "";
        if (!value && !REQUIRED_COLUMNS.includes(key)) continue;
        host[key] = key === "status" && /^[0-9]$/.test(value) ? Number(value) : value;
        const message = validate(host[key]);
        if (message) errors[key] = message;
    }
    return { line, host, errors };
}

function markDuplicates(rows, key, message) {
    const first = new Map();
    for (const row of rows) {
        if (row.errors[key]) continue;
        const value = row.host[key].toLowerCase();
        if (first.has(value)) {
            first.get(value).errors[key] = message;
            row.errors[key] = message;
        } else {
            first.set(value, row);
        }
    }
}

export function parseAndValidateHostCsv(csvText) {
    const rows = [];
    const errors = [];
    const records = csvRecords(typeof csvText === "string" ? csvText.replace(/^\uFEFF/, "") : "");
    const header = records.next().value;
    const columns = header?.cells ?? [];
    const missing = REQUIRED_COLUMNS.filter(key => !columns.includes(key));
    if (header?.error) errors.push(header.error);
    if (missing.length) errors.push("表头缺少必填列 " + missing.join(", "));
    if (new Set(columns).size !== columns.length) errors.push("表头存在重复列");
    if (errors.length) return { valid: false, errors, rows };

    for (const record of records) {
        if (rows.length === 100) {
            errors.push("CSV 数据不能超过 100 行");
            break;
        }
        rows.push(validateCsvRow(record, columns));
    }
    if (!rows.length) errors.push("CSV 至少需要 1 行主机数据");
    markDuplicates(rows, "host_mac", "批内 MAC 地址重复");
    markDuplicates(rows, "bmc_ip", "批内 BMC IP 重复");
    const valid = !errors.length && rows.every(row => !Object.keys(row.errors).length);
    return { valid, errors, rows };
}
