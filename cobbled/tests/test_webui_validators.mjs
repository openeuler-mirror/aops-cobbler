import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
    findAutoInstallHostIpErrors, parseAndValidateHostCsv, suggestIsoName, validateAutoInstallHostIps,
    validateBmcIp, validateBmcPasswd, validateBmcUserName, validateGateway,
    validateHostMac, validateHostName, validateHostStatus, validateInstallRpm,
    validateIpv4, validateIsoFile, validateIsoName, validateKsContent,
    validateKsName, validateOptionalHostIp, validateScriptFile, validateScriptName, validateUuid,
} from "../webui/js/validators.js";

const uuid = "d201d50c-f9cc-40d6-912c-1e62d8ffbcb8";
const mac = "52:54:00:ab:cd:10";
const header = "host_name,host_mac,bmc_ip,bmc_user_name,bmc_passwd";
const row = "node," + mac + ",10.0.0.1,admin,pass";

function check(validate, valid, invalid) {
    for (const input of valid) assert.equal(validate(input), "", JSON.stringify(input));
    for (const input of invalid) assert.match(validate(input), /[\u4e00-\u9fff]/, JSON.stringify(input));
}

test("host names enforce the total length and every DNS label boundary", () => {
    check(validateHostName, ["a", "7", "A-1.b.3", "a".repeat(63), "a.".repeat(31) + "z"],
        ["", null, 1, "a".repeat(64), "x.".repeat(31) + "ab", "bad_name", "foo.",
            ".foo", "a..b", "a.-b", "a-.b", "-a", "a-", " a", "a\n", "主机"]);
});

test("MAC accepts either separator at each boundary and exactly six octets", () => {
    check(validateHostMac, [mac, mac.toUpperCase(), "FF-00-01-aa-bb-cc", "00:01-02:03-04:05"],
        [null, "", "123456789abc", "00:11:22:33:44", mac + ":01", "0:00:00:00:00:00",
            "zz:00:00:00:00:00", "00.11.22.33.44.55", mac + "\n"]);
});

test("IPv4 is a strict ASCII dotted quad without implicit trimming or CIDR", () => {
    const valid = ["0.0.0.0", "1.12.123.254", "255.255.255.255"];
    const invalid = ["01.1.1.1", "0.00.0.0", "1.2.3.004", "256.0.0.0", "0.0.0.999",
        "127.1", "1.2.3.4.5", "1..3.4", "1.2.3.4/24", " 1.2.3.4", "1.2.3.4\n",
        "1. 2.3.4", "1.2.3.+4", "-1.2.3.4", "１.2.3.4", "::1", " ", 0, false, []];
    for (const validate of [validateIpv4, validateBmcIp]) {
        check(validate, valid, [...invalid, "", null, undefined]);
    }
    for (const validate of [validateOptionalHostIp, validateGateway]) {
        check(validate, [...valid, "", null, undefined], invalid);
    }
    assert.match(validateIpv4("", { required: true, label: "业务地址" }), /业务地址/);
    assert.equal(validateIpv4("", { required: false }), "");
});

test("BMC credentials use raw Unicode length and only edit permits an empty password", () => {
    const valid = ["a", " ", " a ", "x".repeat(128), "🔑".repeat(128)];
    const invalid = [null, 123, undefined, "x".repeat(128) + " ", "🔑".repeat(129)];
    check(validateBmcUserName, valid, ["", ...invalid]);
    check(validateBmcPasswd, valid, ["", ...invalid]);
    check(value => validateBmcPasswd(value, { isEdit: true }), ["", ...valid], invalid);
});

test("status rejects booleans, numeric strings and values outside the enum", () => {
    check(validateHostStatus, [0, 1, 2, 3, 4], [true, false, "0", "", null, 1.5, -1, 5, NaN]);
});

test("host UUIDs allow normalization, installation rounds require canonical lowercase", () => {
    const invalid = ["", null, false, uuid.replaceAll("-", ""), "{" + uuid + "}", uuid + "1",
        uuid.slice(1), "g" + uuid.slice(1)];
    const normalize = [uuid.toUpperCase(), " " + uuid, uuid + "\n"];
    check(validateUuid, [uuid, ...normalize], invalid);
    check(value => validateUuid(value, { canonicalLowercase: true }), [uuid], [...normalize, ...invalid]);
});

test("resource base names use the same alphabet and 1..128 limit", () => {
    for (const validate of [validateIsoName, validateKsName, validateScriptName]) {
        check(validate, ["a", "_", "-", "OE_24-LTS", "Z".repeat(128)],
            ["", null, 1, "a".repeat(129), "a.b", "a b", "a\n", "../a", "主机", "a.sh", "a.ks", "a.iso"]);
    }
    check(validateKsContent, [" ", "\n", "lang en_US.UTF-8"], ["", false, 1, null]);
});

test("only ISO names forbid the four case-sensitive architecture fragments", () => {
    const fragments = ["a-x86", "a_x86_64", "a-aarch64", "a_aarch64-dvd"];
    check(validateIsoName, ["x86", "aarch64", "a-X86", "myx86_64"], fragments);
    check(validateKsName, fragments, []);
    check(validateScriptName, fragments, []);
});

test("ISO suggestions remove extensions and architecture and produce safe base names", () => {
    assert.equal(suggestIsoName("oe-x86_64.iso"), "oe");
    assert.equal(suggestIsoName("oe_aarch64-dvd.iso"), "oe-dvd");
    assert.equal(suggestIsoName("openEuler-24.03-LTS-x86_64-dvd.iso"), "openEuler-24-03-LTS-dvd");
    assert.equal(suggestIsoName("a".repeat(129) + ".iso"), "a".repeat(128));
    assert.equal(suggestIsoName(null), "");
});

test("ISO and script files require exact suffixes and respect inclusive size limits", () => {
    for (const [validate, suffix] of [[validateIsoFile, ".iso"], [validateScriptFile, ".sh"]]) {
        const file = { name: "test" + suffix, size: 10 };
        check(value => validate(value, 10), [file], [null, {}, { name: "" }, { name: suffix },
            { name: file.name.toUpperCase() }, { name: file.name + ".txt" }, { ...file, size: 11 }]);
    }
    assert.equal(validateIsoFile({ name: "test.iso", size: 6 * 1024 ** 3 }), "");
    assert.equal(validateScriptFile({ name: "test.sh", size: 10240 }), "");
    assert.match(validateScriptFile({ name: "test.sh", size: 10241 }), /10240/);
});

test("RPM validation counts raw length before trimming and ignores empty entries", () => {
    check(validateInstallRpm, [undefined, null, "", ", ,", "  vim, ,C++,lib.a_b-3,  ", "1",
        "a".repeat(256), "x,".repeat(10)], [false, 42, [], "a".repeat(257), " ".repeat(256) + "a",
        "x,".repeat(11), ".a", "-a", "_a", "+a", "a b", "a/b", "a,foo;bar", "包", "a*"]);
});

test("autoInstall validates all addresses and rejects repeated explicit host IPs only", () => {
    const a = { bmc_ip: "10.1.0.1", host_ip: "10.2.0.1" };
    const b = { bmc_ip: "10.1.0.2" };
    check(validateAutoInstallHostIps,
        [[a], [a, b, { ...b, host_ip: "" }, { ...b, host_ip: null }], Array(100).fill(b)],
        [null, [], {}, [null], [a, {}], [a, { bmc_ip: "01.2.3.4" }], [{ ...b, host_ip: "bad" }],
            Array(101).fill(b)]);
    assert.match(validateAutoInstallHostIps([a, b, { ...b, host_ip: a.host_ip }]), /重复/);
    const indexed = findAutoInstallHostIpErrors([a, { bmc_ip: "10.1.0.2", host_ip: "bad" }, { ...b, host_ip: a.host_ip }]);
    assert.equal(indexed.batch, "");
    assert.deepEqual(Object.keys(indexed.rows), ["1", "2"]);
    assert.match(indexed.rows[2], /重复/);
});

test("the actual HostCons template accepts indentation and a final blank line", () => {
    const source = readFileSync(new URL("../conf/constant.py", import.meta.url), "utf8");
    const template = source.match(/HOST_TEMPLATE_FILE_CONTENT = """([\s\S]*?)"""/)[1];
    const result = parseAndValidateHostCsv(template);
    assert.equal(result.valid, true);
    assert.deepEqual(result.errors, []);
    assert.deepEqual(result.rows.map(r => r.host.host_name), ["test-host1", "test-host2"]);
    assert.equal(result.rows[1].line, 3);
});

test("CSV handles BOM, CRLF, whitespace, escaped quotes, commas and quoted newlines", () => {
    const csv = '\uFEFF\r\n  "host_name", host_mac,bmc_ip, bmc_user_name, bmc_passwd \r\n' +
        ' " node " , ' + mac + ', 10.0.0.1, "a,b", "pa""ss\nword" \r\n  \r\n' +
        "other,52:54:00:ab:cd:12,10.0.0.2,u,p";
    const result = parseAndValidateHostCsv(csv);
    assert.equal(result.valid, true);
    assert.deepEqual(result.rows[0], {
        line: 3, errors: {}, host: {
            host_name: "node", host_mac: mac, bmc_ip: "10.0.0.1",
            bmc_user_name: "a,b", bmc_passwd: 'pa"ss\nword',
        },
    });
    assert.equal(result.rows[1].line, 6);
});

test("CSV recognizes reordered optional fields, drops empty ones and ignores unknown columns", () => {
    const columns = "status,host_ip,host_id,extra," + header;
    const result = parseAndValidateHostCsv(columns + "\n0,10.1.0.2," + uuid + ",ignored," + row);
    assert.equal(result.valid, true);
    assert.deepEqual(result.rows[0].host, {
        status: 0, host_ip: "10.1.0.2", host_id: uuid, host_name: "node", host_mac: mac,
        bmc_ip: "10.0.0.1", bmc_user_name: "admin", bmc_passwd: "pass",
    });
    assert.deepEqual(parseAndValidateHostCsv(columns + "\n,,,," + row).rows,
        parseAndValidateHostCsv(header + "\n" + row).rows);
});

test("CSV rejects missing or ambiguous headers and zero data rows", () => {
    for (const input of ["", null, header, header + "\n \n", row, header + ",host_mac\n" + row + "," + mac]) {
        const result = parseAndValidateHostCsv(input);
        assert.equal(result.valid, false);
        assert.ok(result.errors.length);
    }
    for (const key of header.split(",")) {
        const result = parseAndValidateHostCsv(header.replace(key, "other") + "\n" + row);
        assert.ok(result.errors.some(message => message.includes(key)));
    }
});

test("CSV caps imports at 100 nonblank rows including invalid records", () => {
    const lines = Array.from({ length: 100 }, (_, i) =>
        "node,52:54:00:ab:cd:" + i.toString(16).padStart(2, "0") + ",10.0.0." + i + ",u,p");
    const csv = [header, ...lines].join("\n\n");
    assert.equal(parseAndValidateHostCsv(csv).valid, true);
    for (const extra of [",,,,", "node,52:54:00:ab:cd:ff,10.0.0.101,u,p"]) {
        const result = parseAndValidateHostCsv(csv + "\n" + extra);
        assert.equal(result.valid, false);
        assert.match(result.errors[0], /100/);
    }
});

test("CSV flags every participant in case-insensitive MAC and exact BMC IP duplicates", () => {
    const result = parseAndValidateHostCsv([header, row,
        row.replace(mac, mac.toUpperCase()).replace("10.0.0.1", "10.0.0.2"),
        row.replace(mac, mac.replaceAll(":", "-"))].join("\n"));
    assert.equal(result.valid, false);
    assert.deepEqual(result.rows.map(r => Object.keys(r.errors)), [["host_mac", "bmc_ip"], ["host_mac"], ["bmc_ip"]]);
});

test("CSV reports all invalid fields without dropping the row", () => {
    const result = parseAndValidateHostCsv(header + ",host_ip,status,host_id\n-bad,xx,01.2.3.4,,,a,5,no");
    assert.equal(result.valid, false);
    assert.deepEqual(Object.keys(result.rows[0].errors).sort(),
        [...header.split(","), "host_ip", "status", "host_id"].sort());
    for (const status of ["true", "1.0", "01", "-1"]) {
        assert.ok(parseAndValidateHostCsv(header + ",status\n" + row + "," + status).rows[0].errors.status);
    }
});

test("CSV rejects broken quoting and mismatched column counts", () => {
    for (const bad of [row + '"', row + ",extra", row.slice(0, -5), row.replace("pass", '"pass'),
        row.replace("pass", '"p"ass')]) {
        const result = parseAndValidateHostCsv(header + "\n" + bad);
        assert.equal(result.valid, false);
        assert.ok(result.rows[0].errors.csv);
    }
});
