# aops-cobbler REST API 参考文档

## 1. 概述与通用约定

- **基础地址**：`http://<cobbler_client.ip>:<cobbler_client.port>`（本地开发默认 `http://127.0.0.1:8888`）。
- **路由与鉴权**：所有接口均挂载在 `/cobbler/` 路径下，无版本前缀，无内置身份认证或 TLS；生产环境应部署在隔离的管理网段内。
- **配置依赖**：本页提及的 `[iso]`、`[ks]`、`[script]`、`[host]` 等配置项均位于服务配置文件（默认 `/etc/aops/aops-cobbler.ini`），详见 [README.md](../README.md)。

### 请求体格式差异

1. **`application/json`（JSON 对象）**：除下方明确标注为 `multipart/form-data` 或 `GET` 之外的 18 个 `POST` 接口均要求请求体为 JSON 对象。若请求体不是合法 JSON 对象（例如数组、纯字符串或空 body），服务直接返回 HTTP `400`：
   ```json
   {
     "code": 400,
     "msg": "Request body must be a JSON object."
   }
   ```
2. **`multipart/form-data`（表单文件上传）**：
   - `POST /cobbler/uploadISO`：文件字段名为 `file`。
   - `POST /cobbler/uploadScript`：文件字段名为 `script_file`。
3. **无请求体（`GET`）**：`GET /cobbler/queryISO`、`GET /cobbler/getHostTemplateFile`、`GET /cobbler/health`。

### 响应格式差异

> [!IMPORTANT]
> 本服务的响应结构随接口类型而不同，调用方不可假设所有接口都返回 `{"code", "msg", "data"}`。

1. **标准 JSON 包裹格式**（绝大多数写接口、`queryHosts`、`queryInstallProgress`、`queryInstallLog`、`precheckInstall`、`autoInstall`、`cancelInstall`、`notify`、`queryPowerStatus`、`controlPower`、`health`）：
   - HTTP 状态码与响应体中的 `code` 字段保持一致（`200` / `400` / `500` / `503`）。
   - 成功/失败结构：`{"code": <int>, "msg": "<str>"}`，部分接口附带 `"data"` 字段：`{"code": <int>, "msg": "<str>", "data": ...}`。
   - **注意**：若服务启动前置门禁（AES 密钥或 `host_id` 规范化检查）未通过，任意 API 请求都会被拦截并返回 HTTP `503`：`{"code": 503, "msg": "Service prerequisites are not satisfied."}`。
2. **裸 JSON 数组（失败返回标准 JSON）**：
   - `GET /cobbler/queryISO`：成功返回 HTTP `200` 裸数组；连接或查询 Cobbler 失败时返回 HTTP `500` 标准 JSON。
   - `POST /cobbler/queryKickstart`：成功返回 HTTP `200` 裸数组；请求体或 `ks_name` 类型非法时返回 HTTP `400` 标准 JSON。
   - `POST /cobbler/queryScript`：成功返回 HTTP `200` 裸数组；请求体或 `script_name` 类型非法时返回 HTTP `400` 标准 JSON。
3. **二进制文件流**：
   - `GET /cobbler/getHostTemplateFile`：返回 CSV 附件流（`template.csv`）。
   - `POST /cobbler/downloadLogFile`：成功时返回 `.zip` 附件流；参数校验失败或文件不存在时返回 HTTP `400` 标准 JSON。

### 状态枚举

#### 主机状态 `status`

| 值 | 含义 | 说明 |
| --- | --- | --- |
| `0` | 裸机 | 新增主机的默认状态，尚未发起或完成装机。 |
| `1` | 已安装 | 已收到对应轮次的安装成功回调。 |
| `2` | 已纳管 | 主机处于已纳管状态。 |
| `3` | 装机中 | 已受理装机并预留安装轮次，正在安装或等待结果。 |
| `4` | 安装失败 | 装机启动异常、安装后脚本主动上报失败、人工取消装机或调度超时判失败。 |

#### 清理任务状态 `cleanup.state`

| 值 | 含义 | 说明 |
| --- | --- | --- |
| `none` | 无任务 | 尚无安装清理记录。 |
| `pending` | 待清理 | 已有安装结果，但远端 Cobbler system 清理及 DHCP 同步尚未完成；期间禁止对该主机再次装机、编辑或删除。 |
| `done` | 已完成 | 最近一轮次的 Cobbler system 已删除且 DHCP 已同步。 |

### 通用命名与校验规则

| 字段 | 校验规则 | 补充说明 |
| --- | --- | --- |
| `host_id` / `installation_round` | 合法 UUID 字符串（`8-4-4-4-12` 十六进制格式） | 写入与操作接口（`addHost`、`batchAddHost`、`updateHost`、`deleteHost`、`precheckInstall`、`autoInstall`、`cancelInstall`、`queryPowerStatus`、`controlPower`）会对 `host_id` 去除首尾空白并归一化为小写规范 UUID；`queryHosts` 仅对合法 UUID 归一化。`/cobbler/notify` 与 `/cobbler/cancelInstall` 的 `installation_round` 严格要求标准小写带连字符格式（`str(UUID(v)) == v`）。 |
| `host_name` | 1–63 个字符；按 `.` 分段后每段仅含 `[A-Za-z0-9-]`，且每段首尾不得为 `-` | 与数据库 `raw_host.host_name` 列宽一致。 |
| `host_mac` | 48 位 MAC 地址，冒号 `:` 或连字符 `-` 分隔 | 入库与查重时统一转为小写。 |
| `bmc_ip` / `host_ip` / `gateway` | 点分十进制 IPv4 地址（不含 CIDR 掩码） | — |
| `bmc_user_name` / `bmc_passwd` | 非空字符串，长度 1–128 | 仅做字符串长度限制；库内存储加密后的 `bmc_passwd`。 |
| `iso_name` | 仅含 `[A-Za-z0-9_-]`，长度 1–128 | **不得包含** `-x86`、`_x86`、`-aarch64`、`_aarch64`；调用时**不带**架构后缀与 `.iso`。 |
| `arch` | 必须包含在配置项 `[iso] arch` 中 | 默认允许 `x86_64` 或 `aarch64`。 |
| `ks_name` | 仅含 `[A-Za-z0-9_-]`，长度 1–128 | 增删改与装机时**不带** `.ks` 后缀；`queryKickstart` 返回值带 `.ks`。 |
| `script_name` | 仅含 `[A-Za-z0-9_-]`，长度 1–128 | 上传/删除/装机时**不带** `.sh` 后缀；`queryScript` 返回值带 `.sh`。 |

---

## 2. 接口总览

| 分类 | 方法 | 路径 | 请求类型 | 响应类型 | 用途 |
| --- | --- | --- | --- | --- | --- |
| 镜像管理 | `POST` | `/cobbler/uploadISO` | `multipart/form-data` | 标准 JSON | 上传并异步导入 ISO 镜像 |
| 镜像管理 | `GET` | `/cobbler/queryISO` | 无 | 裸 JSON 数组 / JSON | 查询已导入的 ISO 镜像列表 |
| 镜像管理 | `POST` | `/cobbler/deleteISO` | `application/json` | 标准 JSON | 删除 Cobbler 中的镜像及本地文件 |
| Kickstart 管理 | `POST` | `/cobbler/addKickstart` | `application/json` | 标准 JSON | 新增 Kickstart 模板 |
| Kickstart 管理 | `POST` | `/cobbler/queryKickstart` | `application/json` | 裸 JSON 数组 / JSON | 查询 Kickstart 模板列表 |
| Kickstart 管理 | `POST` | `/cobbler/updateKickstart` | `application/json` | 标准 JSON | 更新 Kickstart 模板 |
| Kickstart 管理 | `POST` | `/cobbler/deleteKickstart` | `application/json` | 标准 JSON | 删除 Kickstart 模板 |
| 脚本管理 | `POST` | `/cobbler/uploadScript` | `multipart/form-data` | 标准 JSON | 上传安装后自定义 Shell 脚本 |
| 脚本管理 | `POST` | `/cobbler/queryScript` | `application/json` | 裸 JSON 数组 / JSON | 查询自定义脚本列表 |
| 脚本管理 | `POST` | `/cobbler/deleteScript` | `application/json` | 标准 JSON | 删除自定义脚本 |
| 主机管理 | `POST` | `/cobbler/addHost` | `application/json` | 标准 JSON | 添加单台裸机 |
| 主机管理 | `POST` | `/cobbler/batchAddHost` | `application/json` | 标准 JSON（含明细） | 批量添加裸机 |
| 主机管理 | `POST` | `/cobbler/updateHost` | `application/json` | 标准 JSON | 更新裸机信息 |
| 主机管理 | `POST` | `/cobbler/deleteHost` | `application/json` | 标准 JSON | 批量删除裸机 |
| 主机管理 | `POST` | `/cobbler/queryHosts` | `application/json` | 标准 JSON（分页） | 分页查询裸机及清理状态 |
| 主机管理 | `GET` | `/cobbler/getHostTemplateFile` | 无 | CSV 文件流 | 下载主机批量导入 CSV 模板 |
| 装机前检查 | `POST` | `/cobbler/precheckInstall` | `application/json` | 标准 JSON | 只读检查共享配置、地址池和逐机装机条件 |
| 自动装机 | `POST` | `/cobbler/autoInstall` | `application/json` | 标准 JSON（部分成功） | 为一批主机发起自动装机 |
| 自动装机 | `POST` | `/cobbler/cancelInstall` | `application/json` | 标准 JSON（部分成功） | 批量取消/强制终止装机中主机 |
| 自动装机 | `POST` | `/cobbler/notify` | `application/json` | 标准 JSON | 接收装机完成/失败回调通知 |
| 自动装机 | `POST` | `/cobbler/queryInstallProgress` | `application/json` | 标准 JSON | 查询装机阶段与日志状态 |
| 自动装机 | `POST` | `/cobbler/queryInstallLog` | `application/json` | 标准 JSON | 按字节偏移增量读取本轮日志 |
| 自动装机 | `POST` | `/cobbler/downloadLogFile` | `application/json` | ZIP 文件流 / JSON | 打包下载单台主机的安装日志 |
| 电源管理 | `POST` | `/cobbler/queryPowerStatus` | `application/json` | 标准 JSON（逐机结果） | 主动探测 BMC 连通性并查询实时电源状态 |
| 电源管理 | `POST` | `/cobbler/controlPower` | `application/json` | 标准 JSON（逐机结果） | 对整批主机执行同一 IPMI 电源控制动作 |
| 系统运维 | `GET` | `/cobbler/health` | 无 | 标准 JSON | 服务存活检查与运行环境自检 |

---

## 3. 分模块详细说明

### 一、镜像管理（ISO）

#### 1. 上传并导入镜像：`POST /cobbler/uploadISO`

将 `.iso` 文件上传到 `[iso] upload_dir`（保存为 `<iso_name>-<arch>.iso` 及对应的 `.txt` SHA-256 校验文件），只读 loop 挂载到 `/mnt/<iso_name>-<arch>`，并调用 Cobbler `background_import` 异步导入（distro 名称为 `<iso_name>-<arch>`）。

- **请求类型**：`multipart/form-data`（请求体大小受 `[iso] max_content_length` 限制，默认 5 GiB）。
- **表单字段**：
  - `file`（文件，必填）：上传的镜像文件，文件名后缀必须为 `.iso`。
  - `iso_name`（文本，必填）：镜像基础名称，满足 `iso_name` 校验规则。
  - `arch`（文本，必填）：镜像架构，必须在 `[iso] arch` 允许列表中（默认 `x86_64` 或 `aarch64`）。
- **响应**：
  - `200`：`{"code": 200, "msg": "The iso background import in progress, please refresh the query list later."}`
  - `400`：参数缺失/校验失败，或 Cobbler 中已存在 `<iso_name>-<arch>` distro。
  - `500`：挂载失败（`Failed to mount the iso file.`）、Cobbler `background_import` 显式返回 `False`（`Failed to import the iso file into Cobbler.`，返回 `None` 视为成功）或远端 Cobbler 异常；导入失败时会尝试卸载挂载点以便重试。

```bash
curl --fail-with-body \
  -F "file=@/path/to/openEuler-24.03-LTS-x86_64-dvd.iso" \
  -F "iso_name=openEuler-24.03-LTS" \
  -F "arch=x86_64" \
  http://127.0.0.1:8888/cobbler/uploadISO
```

#### 2. 查询镜像列表：`GET /cobbler/queryISO`

从远端 Cobbler 查询已导入的 distro 列表，按创建时间（`ctime`）降序返回。

- **请求参数**：无。
- **响应**：
  - `200`：直接返回 **JSON 数组**：
    - `iso_name`（string）：补全 `.iso` 后缀的名称（如 `"openEuler-24.03-LTS.iso"`）。
    - `arch`（string）：架构（如 `"x86_64"`）。
    - `iso_size`（int）：本地镜像文件大小（字节）；本地文件不存在时为 `0`。
    - `iso_sha256_value`（string）：上传时计算的 SHA-256 摘要；校验文件不存在时为 `""`。
  - `500`：连接或查询 Cobbler 失败时返回标准 JSON：`{"code": 500, "msg": "Failed to query the iso files from Cobbler."}`。
- **说明**：
  - `ctime` 缺失或为 `null` 的条目排在有 `ctime` 的条目之后；单条记录在读取本地元数据失败时会记录告警日志并跳过，不会导致整个列表返回 `500`。
  - 本地大小与 SHA-256 优先读取 `<iso_name>-<arch>.iso`/`.txt`，不存在时回退读取旧版 `<iso_name>.iso`/`.txt`。

```bash
curl -s http://127.0.0.1:8888/cobbler/queryISO
```

```json
[
  {
    "iso_name": "openEuler-24.03-LTS.iso",
    "arch": "x86_64",
    "iso_size": 4380917760,
    "iso_sha256_value": "e3b0c44298fc1c149afbf4c8996fb924..."
  }
]
```

#### 3. 删除镜像：`POST /cobbler/deleteISO`

卸载 `/mnt/<iso_name>-<arch>`，从 Cobbler 删除对应的 profile 和 distro 并执行 `sync`，最后删除本地 `.iso`、`.txt` 及挂载点目录（同基础名无其他架构共用时一并清理旧版无架构后缀文件）。

- **请求体**（JSON）：
  - `iso_name`（string，必填）：镜像基础名称（不含架构和 `.iso`）。
  - `arch`（string，必填）：镜像架构。
- **响应**：
  - `200`：`{"code": 200, "msg": "The iso delete successfully."}`
  - `400`：参数非法，或 Cobbler、挂载点及本地目录中均不存在该镜像（`The iso file not exists in remote cobbler server.`）。
  - `500`：卸载、删除或同步过程中出现异常（远端删除/同步返回 `False` 或失败时返回 `Failed to delete the iso file from Cobbler.`，并保留本地文件以便重试）。
- **说明**：`remove_profile` / `remove_distro` 遇到对象不存在的 Cobbler `Fault` 或返回 `False` 且复查确认已不存在时按幂等成功处理；即使远端 distro 已不存在，仍会执行 `sync`（独立 300s 超时）以收敛配置，仅在 `sync` 成功后才清理本地文件。

```bash
curl -s -X POST -H "Content-Type: application/json" \
  -d '{"iso_name":"openEuler-24.03-LTS","arch":"x86_64"}' \
  http://127.0.0.1:8888/cobbler/deleteISO
```

---

### 二、Kickstart 模板管理

#### 4. 新增 Kickstart 模板：`POST /cobbler/addKickstart`

使用本机 `ksvalidator` 校验 Kickstart 语法后，保存到 `[ks] http_dir` 下的 `ks/<ks_name>.ks`。

- **请求体**（JSON）：
  - `ks_name`（string，必填）：模板名称（不含 `.ks`）。
  - `ks_content`（string，必填）：非空的 Kickstart 文本内容。
- **响应**：
  - `200`：`{"code": 200, "msg": "The kickstart add successfully."}`
  - `400`：参数校验失败或 `ksvalidator` 校验报错（`msg` 为 `ksvalidator` 的标准错误输出）。
- **注意**：若同名 `<ks_name>.ks` 文件已存在，该接口会直接覆盖原文件。

```bash
curl -s -X POST -H "Content-Type: application/json" \
  -d '{"ks_name":"oe2403-default","ks_content":"lang en_US.UTF-8\n..."}' \
  http://127.0.0.1:8888/cobbler/addKickstart
```

#### 5. 查询 Kickstart 模板：`POST /cobbler/queryKickstart`

按文件修改时间降序返回 `[ks] http_dir/ks/` 目录下的 `.ks` 文件列表（忽略非 `.ks` 文件及子目录）。

- **请求体**（JSON）：
  - `ks_name`（string，可选）：按子串模糊过滤文件名；省略、为 `null` 或 `""` 时返回全部模板。至少需传入 `{}`。
- **响应**：
  - `200`：直接返回 **JSON 数组**：
    - `ks_name`（string）：含 `.ks` 后缀的文件名。
    - `ks_content`（string）：模板文件原始内容。
    - `ks_address`（string）：拼接自 `[cobbler_client] ip`，格式为 `http://<ip>/ks/<ks_name>`。
  - `400`：`ks_name` 非空且不是字符串（`{"code": 400, "msg": "The ks name can not be none and must be [A-Za-z0-9_-] and length less than 128."}`），或请求体不是 JSON 对象。

```bash
curl -s -X POST -H "Content-Type: application/json" \
  -d '{"ks_name":"oe2403"}' \
  http://127.0.0.1:8888/cobbler/queryKickstart
```

```json
[
  {
    "ks_name": "oe2403-default.ks",
    "ks_content": "lang en_US.UTF-8\n...",
    "ks_address": "http://127.0.0.1/ks/oe2403-default.ks"
  }
]
```

#### 6. 更新 Kickstart 模板：`POST /cobbler/updateKickstart`

校验目标 `<ks_name>.ks` 已存在，通过 `ksvalidator` 语法检查后覆盖写入。

- **请求体**（JSON）：`ks_name`（string，必填）、`ks_content`（string，必填）。
- **响应**：
  - `200`：`{"code": 200, "msg": "The kickstart update successfully."}`
  - `400`：模板不存在（`The kickstart file not exist.`）、参数非法或语法校验失败。

#### 7. 删除 Kickstart 模板：`POST /cobbler/deleteKickstart`

删除 `[ks] http_dir/ks/<ks_name>.ks`。

- **请求体**（JSON）：`ks_name`（string，必填，不含 `.ks`）。
- **响应**：
  - `200`：`{"code": 200, "msg": "The kickstart delete successfully."}`
  - `400`：参数非法或模板不存在。

---

### 三、装机脚本管理

#### 8. 上传安装后脚本：`POST /cobbler/uploadScript`

上传自定义 Shell 脚本至 `[script] script_dir`（保存为 `<script_name>.sh`），用于后续 `/cobbler/autoInstall` 时追加到 Kickstart 的 `%post` 段执行。

- **请求类型**：`multipart/form-data`。
- **表单字段**：
  - `script_file`（文件，必填）：文件后缀必须为 `.sh`，大小不得超过 `[script] max_content_length`（默认 `10240` 字节），上传前会执行 `bash -n` 语法检查。
  - `script_name`（文本，必填）：脚本名称（不含 `.sh`）。
- **说明**：
  - 应直接上传普通 Shell 脚本，无需手工为 Cobbler/Cheetah 转义 `$`（装机流程在拼接时会自动转义）。
  - 若同名 `<script_name>.sh` 已存在会直接覆盖。
- **响应**：
  - `200`：`{"code": 200, "msg": "The script file upload successfully."}`
  - `400`：参数非法、文件超限或 `bash -n` 语法检查失败。
  - `500`：文件写入异常。

```bash
curl --fail-with-body \
  -F "script_file=@./post_init.sh" \
  -F "script_name=post_init" \
  http://127.0.0.1:8888/cobbler/uploadScript
```

#### 9. 查询脚本列表：`POST /cobbler/queryScript`

按文件修改时间降序返回 `[script] script_dir` 中的 `.sh` 脚本文件列表（忽略非 `.sh` 文件及子目录）。

- **请求体**（JSON）：
  - `script_name`（string，可选）：按子串过滤文件名；省略、为 `null` 或 `""` 时返回全部。至少需传入 `{}`。
- **响应**：
  - `200`：直接返回 **JSON 数组**：
    - `script_name`（string）：含 `.sh` 后缀的文件名。
    - `script_content`（string）：脚本文件内容。
  - `400`：`script_name` 非空且不是字符串（`{"code": 400, "msg": "The script name can not be none and must be [A-Za-z0-9_-] and length less than 128."}`），或请求体不是 JSON 对象。

#### 10. 删除脚本：`POST /cobbler/deleteScript`

删除 `[script] script_dir/<script_name>.sh`。

- **请求体**（JSON）：`script_name`（string，必填，不含 `.sh`）。
- **响应**：
  - `200`：`{"code": 200, "msg": "The script file delete successfully."}`
  - `400`：参数非法或脚本不存在（`The script file not exist.`）。

---

### 四、主机管理

#### 11. 添加单台主机：`POST /cobbler/addHost`

向 `raw_host` 表录入一台裸机信息；当 `[host] check_bmc_connection` 非 `0` 时，入库前会执行 `ipmitool ... power status` 验证 BMC 连通性。

- **请求体**（JSON）：
  - `host_name`（string，必填）：主机名。
  - `host_mac`（string，必填）：PXE 网卡 MAC 地址（入库转小写）。
  - `bmc_ip`（string，必填）：BMC IPv4 地址。
  - `bmc_user_name`（string，必填）：BMC 用户名。
  - `bmc_passwd`（string，必填）：BMC 密码（入库时加密）。
  - `host_id`（string，可选）：UUID；省略、`null` 或 `""` 时由服务端自动生成；传入时去除首尾空白并归一化为小写规范 UUID。
  - `host_ip`（string，可选）：业务/装机 IPv4；省略、`null` 或 `""` 时置空。
  - `status`（int，可选）：`0`–`4` 整数（省略或 `null` 时数据库默认 `0`；传入 `""` 或布尔值会校验失败）。
  - 其余未列出的字段会被静默忽略（不会写入数据库）。
- **校验与查重**：`bmc_ip` 与 `host_mac`（大小写不敏感）在库中均不能重复。
- **响应**：
  - `200`：`{"code": 200, "msg": "The host add successfully."}`
  - `400`：字段校验失败、BMC 连通性检查失败、IP/MAC 重复或入库失败。

```bash
curl -s -X POST -H "Content-Type: application/json" \
  -d '{
    "host_name": "node-01",
    "host_mac": "52:54:00:ab:cd:10",
    "bmc_ip": "10.10.10.1",
    "bmc_user_name": "admin",
    "bmc_passwd": "Password123"
  }' \
  http://127.0.0.1:8888/cobbler/addHost
```

#### 12. 批量添加主机：`POST /cobbler/batchAddHost`

一次提交最多 100 台主机；逐条执行字段校验、BMC 连通性检查以及批内和库内的 `host_id`（归一化为小写 UUID 后）、`host_mac`、`bmc_ip` 查重，仅将校验通过的主机批量写入数据库。

- **请求体**（JSON）：
  - `host_list`（array\<object\>，必填）：长度 1–100，每个元素字段规范同 `/cobbler/addHost`。
- **响应**：
  - `200`（全部或部分校验通过并成功批量入库时；即使存在单条校验失败也返回 `200`）：
    ```json
    {
      "code": 200,
      "msg": "Batch add hosts successfully.",
      "data": {
        "result": [
          {
            "host_name": "bad-node",
            "host_mac": "invalid",
            "bmc_ip": "10.10.10.2",
            "bmc_user_name": "admin",
            "bmc_passwd": "Password123",
            "result": "failed",
            "reason": "The host_mac can not be none and must comply with mac rules."
          },
          {
            "host_name": "node-01",
            "host_mac": "52:54:00:ab:cd:10",
            "bmc_ip": "10.10.10.1",
            "bmc_user_name": "admin",
            "bmc_passwd": "Password123",
            "result": "succeed",
            "reason": ""
          }
        ]
      }
    }
    ```
  - `400`：`host_list` 本身格式/长度非法，或 `host_id`/`host_mac`/`bmc_ip` 预查询或批量入库数据库操作失败（返回 `data.result` 明细）。
- **注意**：
  - `data.result` 中**失败项排在前面**（保留原始顺序），**校验成功项排在后面**；批内或库内 `host_id` 重复项的 `reason` 为 `"The host_id is duplicated."`。
  - 返回明细中成功项的 `bmc_passwd` 会回显请求原文，数据库内存储加密后的密文。

#### 13. 更新主机信息：`POST /cobbler/updateHost`

按 `host_id` 更新主机全量可编辑字段（该接口对必填字段要求完整传入）。

- **请求体**（JSON）：
  - `host_id`（string，必填）：目标主机 UUID（校验前会去除首尾空白并归一化为小写规范 UUID）。
  - `status`（int，必填）：目标状态，必须为 `0`–`4` 的整数。
  - `host_name`、`host_mac`、`bmc_ip`、`bmc_user_name`、`bmc_passwd`（string，均必填）。
  - `host_ip`（string，可选）。
- **业务限制与细节**：
  - 若请求中的 `bmc_passwd` 与数据库现有密文一致（例如前端回传 `queryHosts` 拿到的密文），则保留原值不重复加密；否则当作明文重新加密保存。
  - **并发与生命周期保护**：当主机正在装机中（已有 `installation_round` 且 `status == 3`）或存在未完成的清理任务（`cleanup.state != "done"`）时，拒绝更新并返回 `400`；此外，已有 `installation_round` 的主机不允许通过此接口更改 `status`。
  - 会检查与其他主机的 `bmc_ip`、`host_mac` 是否冲突。
- **响应**：
  - `200`：`{"code": 200, "msg": "The host update successfully."}`
  - `400`：校验失败、主机不存在、冲突或处于装机/待清理状态。

#### 14. 删除主机：`POST /cobbler/deleteHost`

按 `host_id` 列表批量删除主机及关联的清理任务记录。

- **请求体**（JSON）：
  - `host_list`（array\<string\>，必填）：1–100 个主机 UUID 字符串（校验后统一归一化为小写规范 UUID）。
- **原子性与限制**：
  - 若 `host_list` 中**任一**主机处于装机中或清理未完成（`cleanup.state != "done"`），整个事务回滚，所有主机均不删除，返回 HTTP `400`（`The host delete failed.`）。
- **响应**：
  - `200`：`{"code": 200, "msg": "The host delete successfully."}`
  - `400`：参数非法或删除失败。

#### 15. 分页查询主机：`POST /cobbler/queryHosts`

分页查询主机信息及最近一轮次的安装收尾状态，按 `update_time` 降序返回。

- **请求体**（JSON）：
  - `page_no`（int，必填）：页码，正整数（`>= 1`）。
  - `page_size`（int，必填）：每页数量，正整数（`1`–`100`）。
  - `host_id`（string，可选）：精确匹配 `host_id`（合法 UUID 会先归一化为小写规范形式；非空且非 UUID 的字符串原样查询并返回空结果，不报错 `400`；空字符串 `""` 按下方通用空值规则忽略）。
  - `host_name`（string，可选）：精确匹配 `host_name`。
  - `bmc_ip`（string，可选）：精确匹配 `bmc_ip`。
  - `host_ip`（string，可选）：精确匹配 `host_ip`。
  - `host_mac`（string，可选）：大小写不敏感精确匹配 `host_mac`（不自动转换 `:` 与 `-` 分隔符）。
  - `status`（int | array\<int\>，可选）：按主机状态精确过滤，允许值为 `0`–`4`（单值或列表；列表最多 `100` 项，列表内取 `OR`）。
  - `cleanup_state`（string | array\<string\>，可选）：按安装收尾清理状态过滤（对应响应中的 `cleanup.state` 字段），允许值为 `"none"`、`"pending"`、`"done"`（单值或列表；列表最多 `100` 项，列表内取 `OR`）。
  - `keyword`（string，可选）：统一模糊搜索关键词；去除首尾空白后长度不超过 `128` 字符，在 `host_name`、`bmc_ip`、`host_ip`、`host_mac` 四个字段上执行大小写不敏感子串 `OR` 匹配（自动转义 LIKE 通配符）。
  - **组合与空值语义**：多个过滤字段之间取 `AND`。任一过滤字段缺失、为 `null`、`""` 或 `[]` 时均视为忽略该过滤项；`keyword` 为纯空白字符串时也视为忽略。空值豁免仅作用于整个字段，列表元素必须逐项合法。
- **响应**：
  - `200`：`data` 包含 `host_infos`（array）、`total_count`（int）、`total_page`（int）。其中 `host_infos` 每项包含以下字段：
    - `host_id`（string）
    - `installation_round`（string | null）：当前或最近一次装机轮次 UUID。
    - `cleanup`（object）：
      - `state`（string）：`"none"` / `"pending"` / `"done"`。
      - `failures`（int）：连续清理失败次数。
      - `next_attempt_at`（string | null）：下次重试的 ISO-8601 本地时间字符串。
      - `last_error`（string | null）：最近一次清理失败摘要（已剥离远端凭证等敏感信息）。
    - `host_name`（string）
    - `bmc_ip`（string）
    - `bmc_user_name`（string）
    - `bmc_passwd`（string）：数据库存储的加密密文。
    - `host_ip`（string | null）
    - `created_time`（string | null）：ISO-8601 时间字符串。
    - `status`（int）：`0`–`4`。
    - `host_mac`（string）
  - `400`：分页参数非法、过滤参数类型/枚举/长度非法（如非法 `status`/`cleanup_state`、`keyword` 超长、列表超过 100 项或含非法元素）或数据库查询失败。

```bash
# 基础分页查询
curl -s -X POST -H "Content-Type: application/json" \
  -d '{"page_no":1,"page_size":10}' \
  http://127.0.0.1:8888/cobbler/queryHosts

# 组合条件过滤（按状态、清理状态与模糊关键词）
curl -s -X POST -H "Content-Type: application/json" \
  -d '{"page_no":1,"page_size":20,"status":[0,4],"cleanup_state":["none","pending"],"keyword":"node"}' \
  http://127.0.0.1:8888/cobbler/queryHosts
```

```json
{
  "code": 200,
  "msg": "Query host successfully.",
  "data": {
    "host_infos": [
      {
        "host_id": "d201d50c-f9cc-40d6-912c-1e62d8ffbcb8",
        "installation_round": "38642f8d-e9c5-4357-b241-89e73ce1e510",
        "cleanup": {
          "state": "done",
          "failures": 0,
          "next_attempt_at": null,
          "last_error": null
        },
        "host_name": "node-01",
        "bmc_ip": "10.10.10.1",
        "bmc_user_name": "admin",
        "bmc_passwd": "gAAAAAB...",
        "host_ip": "10.10.192.210",
        "created_time": "2026-10-20T12:00:00",
        "status": 1,
        "host_mac": "52:54:00:ab:cd:10"
      }
    ],
    "total_count": 1,
    "total_page": 1
  }
}
```

#### 16. 下载主机导入 CSV 模板：`GET /cobbler/getHostTemplateFile`

- **请求参数**：无。
- **响应**：HTTP `200`，`Content-Type: application/octet-stream`，`Content-Disposition: attachment; filename=template.csv`，首行表头为：
  ```text
  host_name,host_mac,bmc_ip,bmc_user_name,bmc_passwd
  ```

---

### 五、自动装机、回调与日志

#### 装机前检查：`POST /cobbler/precheckInstall`

只读检查共享配置、主机状态、BMC 连通性及业务 IP 分配。预检不会预留地址、写入装机配置或重启主机。正式装机以 `autoInstall` 返回的逐机回执为准。

**请求体**沿用下节 `autoInstall` 的字段类型、命名规则及默认值，并增加以下限制。

- 顶层必填 `host_list`、`iso_name`、`arch`、`ks_name`，可选 `script_name`、`install_rpm`、`gateway`、`reuse_host_ip`。若提供 `gateway`，仅接受 `null`、空字符串或合法 IPv4 字符串。
- `host_list` 包含 1–100 个对象。每项必填 `bmc_ip`，可选 `host_id`（UUID）和 `host_ip`（IPv4，留空自动选择）。同时提供两个标识时必须指向同一主机。
- 顶层及主机对象均拒绝未知字段。批内 `bmc_ip`、归一化后的非空 `host_id`、非空显式 `host_ip` 各自必须唯一。

```json
{
  "host_list": [
    {
      "host_id": "550e8400-e29b-41d4-a716-446655440000",
      "bmc_ip": "172.30.240.11"
    },
    {
      "host_id": "550e8400-e29b-41d4-a716-446655440001",
      "bmc_ip": "172.30.240.12",
      "host_ip": "192.168.1.120"
    }
  ],
  "iso_name": "openEuler-24.03-LTS-SP4",
  "arch": "x86_64",
  "ks_name": "server-standard",
  "script_name": "",
  "install_rpm": "vim,tar",
  "reuse_host_ip": true
}
```

**响应**中 HTTP `200` 表示预检已完成。调用方应读取以下字段判断能否装机。

- `shared_checks` 中任一项为 `failed` 时 `shared_ok=false`，整批禁止装机，仍返回可独立完成的单机检查。`passed`、`warning`、`skipped` 均不阻断。关闭日志活性检查或 BMC 探测会产生配置告警。
- `ip_pool.available` 表示可用地址数。余量为零或不足时仅告警，耗尽时需要动态地址的主机返回 `NO_AVAILABLE_IP`。网络检查失败时 `ip_pool=null`，地址池检查跳过，进入地址分配阶段的主机返回 `NETWORK_CONFIG_INVALID`。
- `hosts[].result` 为 `passed`、`failed` 或 `skipped`（批次时间不足）。`bmc_check` 为 `passed`、`failed`、`unknown` 或 `skipped`。`planned_host_ip` 的来源 `ip_source` 为 `explicit`（指定）、`reused`（复用）或 `pool`（地址池），未分配时两者均为 `null`。失败或跳过时查看 `reason_code` 与 `reason`。主机不存在或标识不匹配时仅回显请求标识，主机名和 MAC 留空。
- 仅当 `shared_ok=true` 且所有主机通过时 `ready=true`。共享检查通过后可仅提交通过的主机。如果排除的主机指定了静态 IP，应将通过主机的地址池规划值显式填入 `host_ip`，避免重新分配时占用该静态 IP。

格式、字段或重复值错误返回 HTTP `400`，进程内并发预检名额已满返回 `503`，数据库批量查询失败或内部异常返回 `500`。

```json
{
  "code": 200,
  "msg": "预检完成",
  "data": {
    "ready": false,
    "shared_ok": true,
    "summary": {"total": 2, "passed": 1, "failed": 1, "skipped": 0},
    "shared_checks": [
      {"key": "kickstart", "status": "passed", "message": "Kickstart 模板可读", "detail": null},
      {"key": "script", "status": "skipped", "message": "未指定安装后自定义脚本", "detail": null},
      {"key": "install_rpm", "status": "passed", "message": "额外软件包检查通过", "detail": {"checked": ["vim", "tar"], "missing": []}},
      {"key": "iso_profile", "status": "passed", "message": "ISO 镜像及 Cobbler Profile 存在", "detail": {"distro_name": "openEuler-24.03-LTS-SP4-x86_64"}},
      {"key": "network", "status": "passed", "message": "装机网段与网关配置有效", "detail": null},
      {"key": "after_install_script", "status": "passed", "message": "安装完成回调脚本模板有效", "detail": null},
      {"key": "pxe_dir", "status": "passed", "message": "PXE 配置目录可读写", "detail": null},
      {"key": "ip_pool", "status": "passed", "message": "地址池可用 86 个 IP", "detail": null},
      {"key": "install_log_check", "status": "warning", "message": "服务端未启用安装日志活性检查", "detail": null}
    ],
    "ip_pool": {"start_ip": "192.168.1.100", "end_ip": "192.168.1.200", "subnet_mask": "24", "gateway": "192.168.1.1", "total": 101, "occupied": 14, "reserved": 1, "available": 86},
    "hosts": [
      {
        "host_id": "550e8400-e29b-41d4-a716-446655440000",
        "host_name": "server-01",
        "bmc_ip": "172.30.240.11",
        "host_mac": "52:54:00:11:22:01",
        "result": "passed",
        "bmc_check": "passed",
        "planned_host_ip": "192.168.1.101",
        "ip_source": "pool",
        "reason_code": null,
        "reason": null
      },
      {
        "host_id": "550e8400-e29b-41d4-a716-446655440001",
        "host_name": "server-02",
        "bmc_ip": "172.30.240.12",
        "host_mac": "52:54:00:11:22:02",
        "result": "failed",
        "bmc_check": "failed",
        "planned_host_ip": null,
        "ip_source": null,
        "reason_code": "BMC_UNREACHABLE",
        "reason": "BMC 连通性探测失败或凭据无效"
      }
    ]
  }
}
```

#### 17. 发起自动装机：`POST /cobbler/autoInstall`

为指定裸机列表准备 Kickstart 模板、Cobbler system 配置及 PXE 引导，并逐台通过 `ipmitool` 设置下次 PXE 启动后重启机器。

- **请求体**（JSON）：
  - `host_list`（array\<object\>，必填）：1–100 项，每项至少包含 `bmc_ip`（IPv4 字符串），可选包含 `host_ip`（静态 IPv4 字符串，不含 CIDR；省略、`null` 或 `""` 时按 `reuse_host_ip` 策略决定）以及可选的 `host_id`（省略、`null` 或 `""` 时忽略；传入时校验为合法 UUID 并归一化为小写，但主机定位仍以 `bmc_ip` 为准）。同一请求内多个主机显式指定的非空 `host_ip` 不得重复。例如 `[{"bmc_ip": "10.10.10.1", "host_ip": "10.10.192.210"}]`。
  - `ks_name`（string，必填）：Kickstart 模板名（不含 `.ks`）。
  - `iso_name`（string，必填）：镜像基础名（不含架构后缀与 `.iso`）。
  - `arch`（string，必填）：镜像架构（默认 `x86_64` 或 `aarch64`）。
  - `script_name`（string，可选）：装机后追加执行的自定义脚本名（不含 `.sh`）。省略或 `""` 时不追加。
  - `install_rpm`（string，可选）：需要额外安装的 RPM 包名，多个包以逗号 `,` 分隔（总长度 `<= 256` 字符，最多 `10` 个包，包名匹配 `[A-Za-z0-9][A-Za-z0-9._+-]*`）。非空时服务端会先逐一在本机执行 `yum search` 检查包是否存在。
  - `gateway`（string，可选）：安装后静态网络配置的默认网关 IPv4 地址，用于覆盖 `[host] gateway` 配置；传 `""` 可显式清空配置的静态网关（改为沿用装机网卡默认路由或原有配置）。若传入非空网关，必须位于 `os_start_ip` 与 `[host] subnet_mask` 定义的网段内、不能是网段网络地址或广播地址，且不得落在 `os_start_ip`–`os_end_ip` 分配池内。
  - `reuse_host_ip`（boolean，可选，默认 `true`）：当 `host_list` 单项未显式传入 `host_ip` 时，是否优先复用该主机在数据库中已有的 `host_ip`。传 `false` 时忽略原 `host_ip` 并从 `os_start_ip`–`os_end_ip` 分配新 IP。
- **IP 分配与失败保留/释放策略**：
  - **分配优先级**：① 单机显式指定 `host_ip`（允许位于装机网段 `os_start_ip/subnet_mask` 内且不在 `[os_start_ip, os_end_ip]` 池内的静态地址，但不得为网段/广播地址、当前选定 `gateway` 或 `[cobbler_client] ip`，且不能与其他主机冲突）；② 未指定且 `reuse_host_ip=true` 时复用主机已有 `host_ip`（同样执行网段与冲突校验，校验或冲突失败时直接将该主机标记 `failed`，不静默漂移）；③ 从 `[os_start_ip, os_end_ip]` 分配未占用且未与本批显式指定 IP、网关或服务端 IP 冲突的新地址。
  - **失败策略**：启动前失败（BMC/配置/冲突等）不改动数据库 `host_ip`；IPMI 重启失败（`power.start` 失败，未开始安装）会将 `host_ip` 精确恢复为本轮前的值（首次裸机释放为 `null`，重装机保留原值）；重启发出后的异步失败（`/cobbler/notify` 上报失败或调度超时判 `status=4`）保留已分配 `host_ip`，避免晚到成功回调前地址被其他主机抢占并支持同机重装直接复用。
- **部分成功语义与响应说明**：
  - **请求级失败（返回 HTTP `400`）**：参数格式错误（含非法 `host_id`、`host_ip` 格式非法、批内显式 `host_ip` 重复、`reuse_host_ip` 非布尔值）、Kickstart/脚本/镜像（含 Cobbler profile）不存在、`install_rpm` 校验或 `yum search` 失败、网关配置无效、共享配置准备（写入 Kickstart 模板、设置 PXE 菜单、Cobbler `sync`）失败，或修改本地 PXE 默认配置失败。
  - **逐主机处理结果（通常返回 HTTP `200`）**：进入主机循环后，单台主机失败（如数据库无该 `bmc_ip`、`host_ip` 越界/冲突、IP 池耗尽、BMC 不通、主机仍在装机中或清理未 `done`、单机 Cobbler system 创建/保存或 DHCP 同步失败、IPMI 重启失败）**不会**中断同批其他主机；失败原因写入该主机对象的 `result: "failed"` 和 `reason`，整体仍返回 HTTP `200` 与 `data` 结果数组（即使所有主机都因各自前置校验失败而跳过，亦返回 `200`）。
  - **结果含义**：单台返回 `result: "succeed"` 并附带 `installation_round`（UUID）及实际生效的 `host_ip`，仅表示已成功下发 PXE 重启指令，不代表操作系统已安装完成；启动前或重启失败的主机不会额外回填 `host_ip`。

```bash
curl -s -X POST -H "Content-Type: application/json" \
  -d '{
    "host_list": [{"bmc_ip": "10.10.10.1", "host_ip": "10.10.192.210"}],
    "ks_name": "oe2403-default",
    "iso_name": "openEuler-24.03-LTS",
    "arch": "x86_64",
    "script_name": "post_init",
    "install_rpm": "vim,jq",
    "gateway": "10.10.192.1",
    "reuse_host_ip": true
  }' \
  http://127.0.0.1:8888/cobbler/autoInstall
```

```json
{
  "code": 200,
  "msg": "The os installation command have been successfully announced.",
  "data": [
    {
      "bmc_ip": "10.10.10.1",
      "host_ip": "10.10.192.210",
      "result": "succeed",
      "reason": "",
      "installation_round": "38642f8d-e9c5-4357-b241-89e73ce1e510",
      "host_name": "node-01",
      "host_mac": "52:54:00:ab:cd:10"
    }
  ]
}
```

#### 18. 取消/强制终止装机：`POST /cobbler/cancelInstall`

主动终止处于 `status=3`（装机中）的主机安装流程。服务端先在数据库事务中将主机状态置为 `4`（安装失败，保留原有 `host_ip`）并写入待清理任务（`next_attempt_at` 设为当前时间加 60 秒宽限），随后按需在主机与清理记录行锁内复核轮次与 `pending` 状态后执行可选 IPMI 硬件止损（单次 IPMI 调用超时上限 15 秒；若轮次已变化或清理已完成则跳过并在 `warning` 提示），最后无论电源动作成功与否均立即尝试清理该主机的 Cobbler system 并同步 DHCP。

- **请求体**（JSON）：
  - `host_list`（array\<object\>，必填）：1–100 项，每项至少包含 `host_id`（UUID 字符串）或 `bmc_ip`（IPv4 字符串）之一；若两者同时传入，必须指向数据库中的同一主机。可选包含 `installation_round`（标准小写带连字符 UUID 字符串），用于在并发重装场景下校验当前轮次，防止误取消新轮次。
  - `power_action`（string，可选，默认 `"none"`）：取消后的可选 IPMI 硬件止损动作：
    - `"none"`：不执行 IPMI 指令（`power_action_result="skipped"`）。
    - `"boot_disk"`：通过 `ipmitool chassis bootdev disk` 将下次启动项切回本地磁盘。
    - `"power_off"`：先执行 `chassis bootdev disk`，成功后执行 `power off`（第一步失败即短路返回失败）。
- **部分成功与容错语义**：
  - **请求级失败（HTTP `400`）**：`host_list` 为空或超长、单项缺少 `host_id`/`bmc_ip`、字段类型或格式非法、或 `power_action` 不在允许枚举内。
  - **逐主机结果（HTTP `200`）**：单台主机不存在、`host_id` 与 `bmc_ip` 不一致、主机非 `status=3`、遗留无 `installation_round` 记录或 `installation_round` 不匹配时，仅该项记 `result="failed"` 与 `reason`，不中断同批其他主机。
  - **立即清理 + 后台兜底**：数据库取消事务提交后立即尝试清理 Cobbler 配置。成功时 `cleanup_state="done"`，操作员可立即重新调用 `/cobbler/autoInstall`；若 Cobbler 暂不可达，取消仍成功且 `cleanup_state="pending"`，由后台定时任务重试清理。
  - **IPMI 尽力执行与响应脱敏**：IPMI 失败或抛异常不回滚数据库状态与清理任务，而是返回 `power_action_result="failed"` 并在 `warning` 中提示人工介入。每台主机结果均**不包含** `bmc_user_name`、`bmc_passwd` 等凭据字段。

```bash
curl -s -X POST -H "Content-Type: application/json" \
  -d '{
    "host_list": [
      {
        "host_id": "d201d50c-f9cc-40d6-912c-1e62d8ffbcb8",
        "bmc_ip": "10.10.10.1",
        "installation_round": "38642f8d-e9c5-4357-b241-89e73ce1e510"
      }
    ],
    "power_action": "boot_disk"
  }' \
  http://127.0.0.1:8888/cobbler/cancelInstall
```

```json
{
  "code": 200,
  "msg": "The os installation cancel command has been processed.",
  "data": [
    {
      "host_id": "d201d50c-f9cc-40d6-912c-1e62d8ffbcb8",
      "bmc_ip": "10.10.10.1",
      "host_name": "node-01",
      "host_ip": "10.10.192.210",
      "installation_round": "38642f8d-e9c5-4357-b241-89e73ce1e510",
      "result": "succeed",
      "reason": "",
      "cleanup_state": "done",
      "power_action": "boot_disk",
      "power_action_result": "succeed",
      "warning": ""
    }
  ]
}
```

#### 19. 装机完成/失败回调：`POST /cobbler/notify`

由目标主机安装后脚本（`/opt/aops/script/after_os_installed.sh`）在 Kickstart `%post` 阶段调用，通知本服务该安装轮次的最终结果。

- **请求体**（JSON）：
  - `installation_round`（string，必填）：当前安装轮次 UUID（须为标准小写连字符格式），安装脚本从 `/proc/cmdline` 的 `aops_installation_round` 读取。
  - `bmc_ip`（string，可选）：目标主机 BMC IPv4 地址；若省略或为 `null`，服务端按 `installation_round` 定位主机（并校验请求来源 IP 与预分配 IP 是否一致，不一致仅记告警日志）。
  - `result`（string，可选）：`"success"` 或 `"failed"`，默认为 `"success"`。
- **状态流转与清理行为**：
  - 服务端取客户端来源地址 `REMOTE_ADDR` 作为最终 `host_ip`。
  - 当 `result="success"` 时，主机 `status` 置为 `1`（已安装）并更新 `host_ip`；当 `result="failed"` 时，仅在当前 `status == 3`（装机中）时置为 `4`（安装失败），不会覆盖已确认的完成结果。
  - 结果与待清理任务（`installation_cleanup`）在同一数据库事务中提交；返回 `200` 仅表示结果已持久化，Cobbler system 删除与 DHCP 同步由后台定时任务异步完成。
- **响应**：
  - `200`：`{"code": 200, "msg": "Notify aops-cobbler to update host info successfully."}`
  - `400`：`bmc_ip` 非法、`installation_round` 缺失或格式错误、`result` 无效，或主机不存在/轮次不匹配。
  - `500`：`{"code": 500, "msg": "安装结果保存失败，请重试"}`

> 轮次隔离、并发加锁与后台清理重试的实现见 [cobbled/install_manager/lifecycle.py](../cobbled/install_manager/lifecycle.py)；存量数据库的升级脚本见 [database/migrations/001-installation-cleanup.sql](../database/migrations/001-installation-cleanup.sql)。

```bash
curl -s -X POST -H "Content-Type: application/json" \
  -d '{"installation_round":"38642f8d-e9c5-4357-b241-89e73ce1e510","bmc_ip":"10.10.10.1","result":"success"}' \
  http://127.0.0.1:8888/cobbler/notify
```

#### 20. 下载装机日志：`POST /cobbler/downloadLogFile`

从 `[host] os_install_log_dir` 读取指定主机的安装日志，在内存中打包为 `.zip` 后下载。

- **请求体**（JSON）：
  - `log_file_name`（string，必填）：日志基础文件名（**不含** `.log` 后缀），命名格式为 `<host_name>-<host_id>`。禁止包含 `/`、`\`、`..` 等路径穿越字符。
- **响应**：
  - `200`：二进制流（`application/octet-stream`），响应头 `Content-Disposition: attachment; filename=<log_file_name>.zip`，压缩包内包含 `<log_file_name>.log`。
  - `400`：文件名为空、包含非法路径字符或日志文件不存在（`The os install log file not exists.`）。

```bash
curl --fail-with-body -X POST -H "Content-Type: application/json" \
  -d '{"log_file_name":"node-01-d201d50c-f9cc-40d6-912c-1e62d8ffbcb8"}' \
  -o node-01.zip \
  http://127.0.0.1:8888/cobbler/downloadLogFile
```

---

#### 20.1 查询装机阶段进度：`POST /cobbler/queryInstallProgress`

**请求体：**

```json
{
  "host_id": "550e8400-e29b-41d4-a716-446655440000"
}
```

- `host_id` 必填，传入主机 UUID，服务端校验并归一化。

**响应体（200）：**

```json
{
  "code": 200,
  "msg": "Query install progress successfully.",
  "data": {
    "host_id": "550e8400-e29b-41d4-a716-446655440000",
    "host_name": "server-01",
    "status": 3,
    "installation_round": "b3e7c2b0-4f7c-4f9e-9c12-1b8f0a2c3d4e",
    "installation_started_at": "2026-12-22 14:00:10",
    "elapsed_seconds": 382,
    "log_view_enabled": true,
    "current_phase_hint": "等待完成回调",
    "stages": [
      {
        "stage": "params_validated",
        "label": "装机参数校验完成",
        "state": "done",
        "timestamp": "2026-12-22 14:00:01",
        "message": ""
      },
      {
        "stage": "bmc_connected",
        "label": "BMC 连接成功",
        "state": "done",
        "timestamp": "2026-12-22 14:00:03",
        "message": ""
      },
      {
        "stage": "cobbler_system_created",
        "label": "Cobbler System 创建完成",
        "state": "done",
        "timestamp": "2026-12-22 14:00:05",
        "message": ""
      },
      {
        "stage": "dhcp_synced",
        "label": "DHCP 同步完成",
        "state": "done",
        "timestamp": "2026-12-22 14:00:08",
        "message": ""
      },
      {
        "stage": "pxe_reboot_sent",
        "label": "PXE 重启指令已下发",
        "state": "done",
        "timestamp": "2026-12-22 14:00:10",
        "message": ""
      },
      {
        "stage": "install_finished",
        "label": "等待完成回调",
        "state": "active",
        "timestamp": null,
        "message": ""
      },
      {
        "stage": "cleanup_completed",
        "label": "清理装机配置",
        "state": "pending",
        "timestamp": null,
        "message": ""
      }
    ],
    "cleanup": {
      "state": "none",
      "failures": 0,
      "next_attempt_at": null,
      "last_error": null
    },
    "log_meta": {
      "state": "active",
      "last_modified": "2026-12-22 14:06:32",
      "file_size": 184320
    }
  }
}
```

**响应字段**

- `host_id`、`host_name` 标识主机，`status` 沿用主机状态枚举。`installation_round` 为当前或最近轮次 UUID，`installation_started_at` 为启动时间，`elapsed_seconds` 为耗时秒数。
- `current_phase_hint` 为阶段提示。按顺序展示 `stages`，每项包含阶段标识 `stage`、名称 `label`、状态 `state`、时间 `timestamp` 和说明或失败原因 `message`。
- `cleanup` 包含清理状态、失败次数、下次尝试时间和最近错误。装机结束后若仍为 `pending`，每 5 秒刷新进度直至清理完成。
- `log_view_enabled` 控制是否允许增量读取，独立于日志超时检查。`log_meta` 提供日志状态、最后修改时间和文件大小（字节）。

- `stages[].state` 取值为 `done`、`skipped`、`active`、`pending` 或 `failed`。
- `log_meta.state` 取值及含义如下：
  - `disabled`：`ENABLE_INSTALL_LOG_VIEW` 为 `False`，后端不探测日志磁盘。
  - `not_started`：存在装机轮次但 `installation_started_at is None`（准备中或准备期失败），或主机从未装机。
  - `waiting`：开关已开启且本轮已启动，但日志文件不存在，或文件未替换且 `file_size <= effective_start`。
  - `stale`：开关已开启且处于装机中（`status == 3`），文件存在但 `mtime < installation_started_at`（仅为上一轮旧日志）。
  - `active`：开关已开启，且本轮已产生新日志（`mtime >= installation_started_at` 且存在本轮内容）。
  - `error`：日志目录不可读、目标文件为非普通文件（含符号链接/FIFO）或打开异常。
- 当主机从未发起过装机（`installation_round` 为空且无事件记录）时，`stages` 返回空数组，`elapsed_seconds` 返回 `null`。

#### 20.2 增量读取装机日志：`POST /cobbler/queryInstallLog`

**请求体：**

```json
{
  "host_id": "550e8400-e29b-41d4-a716-446655440000",
  "expected_round_id": "b3e7c2b0-4f7c-4f9e-9c12-1b8f0a2c3d4e",
  "expected_file_token": "64768:1048576",
  "offset": 184320,
  "limit": 65536
}
```

- `host_id` 必填，后端查库获取 `installation_round`、`installation_started_at`、`installation_log_basename`、`installation_log_start_offset`、`installation_log_file_id`，不接受客户端传文件名。
- `expected_round_id` 可选，UUID 字符串。当客户端已绑定当前轮次时必传；若与数据库当前 `installation_round` 不一致，后端直接返回 `round_mismatch = true` 与最新 `installation_round`，不返回旧/新混合内容。
- `expected_file_token` 可选，上次响应返回的 `file_token`（`<st_dev>:<st_ino>`），用于检测日志轮转替换。
- `offset` 可选，非负整数。首次打开详情页可不传（`null`）。
- `limit` 可选，整数，默认值 `65536`（64 KB），下限 `4` 字节，上限 `262144`（256 KB）。

**响应体（200）：**

```json
{
  "code": 200,
  "msg": "Query install log successfully.",
  "data": {
    "installation_round": "b3e7c2b0-4f7c-4f9e-9c12-1b8f0a2c3d4e",
    "round_mismatch": false,
    "log_view_enabled": true,
    "log_state": "active",
    "file_token": "64768:1048576",
    "content": "14:06:29 Installing kernel...\n14:06:30 Installing systemd...\n",
    "offset": 184320,
    "next_offset": 184382,
    "file_size": 184382,
    "has_more": false,
    "truncated": false,
    "last_modified": "2026-12-22 14:06:32",
    "error_message": ""
  }
}
```

**增量读取规则**

- 首次只传 `host_id` 和已知的 `expected_round_id`，默认读取本轮末尾最多 65536 字节。响应中 `offset` 为实际起点，`file_size` 为文件字节数，`last_modified` 为最后修改时间。任何偏移均不能越过本轮起点读取旧日志。
- `content` 为 UTF-8 文本。下次原样回传 `file_token` 和 `next_offset` 到 `expected_file_token` 和 `offset`。末尾未完整写入的字符留待下次读取，请勿按字符数推算偏移。装机结束后若 `has_more` 为真，继续补读至尾部。
- `installation_round` 为服务端轮次。若 `round_mismatch` 为真，响应不含日志内容。若文件被替换或偏移超出文件大小，`truncated` 为真并重新尾读。两种情况下均应清空旧显示和游标，确认轮次后重新开始读取。
- `log_state` 含义同进度接口的 `log_meta.state`。关闭查看时返回 HTTP 200、`log_view_enabled=false`、`disabled` 和空内容，不访问日志文件，也不影响 ZIP 下载。`not_started`、`waiting`、`stale` 均无可读内容。`error` 时查看 `error_message`，检查目录权限后手动重试。

### 六、健康检查与自检

#### 21. 健康检查与运行环境自检：`GET /cobbler/health`

只读检查服务存活状态及关键运行依赖健康度，供 systemd、Docker/K8s 探针及运维排障使用。接口不写入临时文件，且响应内容严格脱敏（不返回账号密码、连接串、配置 URL、文件系统绝对路径或异常堆栈）。

- **查询参数**：
  - `mode`（string，可选，默认 `full`）：
    - `full`：执行全量自检（MySQL、Cobbler XML-RPC、关键目录、外部工具、后台定时调度器）。
    - `live`：仅验证进程与路由存活，不访问外部依赖，始终返回 HTTP `200`。
  - `refresh`（string，可选，默认 `false`）：仅在 `mode=full` 时生效；传 `1` 或 `true` 时绕过 5 秒进程内缓存，强制立即探测并刷新缓存（传 `0`/`false`/留空则优先命中 5 秒缓存及并发合并）。
- **检查项与分级规则**：
  - `mysql`（必需）：连通性校验 + `raw_host` / `installation_cleanup` 表可读性校验（`LIMIT 0`），连接、读写及连接池获取超时均为 3 秒；异常判 `unhealthy`。
  - `cobbler`（必需）：超时 3 秒执行 XML-RPC 连接与凭据登录；异常判 `unhealthy`。
  - `directories`（纯只读元数据校验 `isdir`、`R/W/X` 权限及只读挂载标记）：
    - `iso`（`[iso] upload_dir`）、`ks`（`[ks] http_dir/ks`）、`script`（`[script] script_dir`）为必需，异常判 `unhealthy`。
    - `install_log`（`[host] os_install_log_dir`）为非必需，异常判 `degraded`。
  - `tools`（`PATH` 查找）：
    - `ipmitool`：当 `[host] check_bmc_connection` 为 `1` 时缺失判 `unhealthy`；为 `0` 时缺失判 `degraded`。
    - `ksvalidator`：缺失判 `degraded`。
  - `scheduler`（必需）：校验当前进程内 `APScheduler` 已初始化、处于运行状态且周期任务 `id="1000"` 存在且未暂停；异常判 `unhealthy`。
- **附加配置状态**：`live` 与 `full` 模式（含并发等待超时降级响应）均在 `data` 中返回 `bmc_power_mode`（`"off"` / `"query"` / `"control"`，配置非法时降级输出 `"off"`），供 Web 管理台联动显隐电源管理入口。
- **响应状态码**：
  - `200`：`data.status` 为 `ok`（`Service is healthy.`）或 `degraded`（`Service is degraded.`）。
  - `503`：`data.status` 为 `unhealthy`（`Service is unhealthy.`）。
  - `400`：`mode` 或 `refresh` 参数值非法。

```bash
# 全量自检（默认 5 秒缓存，排障可追加 ?refresh=1）
curl --fail-with-body http://127.0.0.1:8888/cobbler/health

# 轻量存活探针（适合高频 livenessProbe）
curl -s "http://127.0.0.1:8888/cobbler/health?mode=live"
```

```json
{
  "code": 200,
  "msg": "Service is healthy.",
  "data": {
    "status": "ok",
    "mode": "full",
    "bmc_power_mode": "control",
    "timestamp": "2026-11-27T02:20:00Z",
    "cached": false,
    "checks": {
      "mysql": {
        "status": "ok",
        "required": true,
        "latency_ms": 4,
        "tables": {
          "raw_host": true,
          "installation_cleanup": true
        }
      },
      "cobbler": {
        "status": "ok",
        "required": true,
        "latency_ms": 18
      },
      "directories": {
        "status": "ok",
        "items": {
          "iso": {"status": "ok", "required": true},
          "ks": {"status": "ok", "required": true},
          "script": {"status": "ok", "required": true},
          "install_log": {"status": "ok", "required": false}
        }
      },
      "tools": {
        "status": "ok",
        "items": {
          "ipmitool": {"status": "ok", "required": true, "available": true},
          "ksvalidator": {"status": "ok", "required": false, "available": true}
        }
      },
      "scheduler": {
        "status": "ok",
        "required": true,
        "running": true,
        "job_id": "1000",
        "job_present": true,
        "next_run_time": "2026-11-27T10:25:00+08:00"
      }
    }
  }
}
```

---

### 七、电源管理（BMC / IPMI）

通过 IPMI 2.0 over LAN（`ipmitool -I lanplus`）对已登记裸机执行只读连通性探测、实时电源状态查询及电源控制。受 `[host] bmc_power_mode` 开关控制（默认 `control`，仅允许 `off`、`query`、`control`，非法或留空按 `off` 拒绝并返回 HTTP `503`）。日常电源操作不修改启动设备（不执行 `chassis bootdev`）、装机轮次、业务 IP 或 Cobbler/DHCP 配置。

进程内使用 `Semaphore(2)` 限制并发 BMC 批次请求，超限时直接返回 HTTP `503`。单次 IPMI 调用超时 5 秒，整批总预算 30 秒；写控制请求在启动下一台或发起控制调用前，若剩余预算不足 5 秒则停止下发并标记 `BATCH_DEADLINE`。

#### 22. 查询 BMC 连通性与电源状态：`POST /cobbler/queryPowerStatus`

在 `[host] bmc_power_mode` 为 `query` 或 `control` 时开放。即使 `[host] check_bmc_connection = 0`，本接口仍会实际执行 `ipmitool power status` 探测，且探测期间不持有数据库锁或连接。

- **请求体**（JSON，禁止任何额外字段）：
  - `host_list`（array\<object\>，必填）：1–10 项，每项仅允许 `host_id`（UUID 字符串，归一化后不得重复）。
- **响应**：
  - `200`：按请求顺序逐机返回 `data` 数组，每项含 `host_id`、`result`（`succeed` / `skipped` / `failed`）、`bmc_check`（`passed` / `failed` / `unknown`）、`power_state`（`on` / `off` / `unknown`）、`reason_code` 与 `reason`。
  - `400`：请求结构、字段、数量或 UUID 非法，或归一化后存在重复 `host_id`。
  - `503`：启动门禁未通过、`bmc_power_mode` 为 `off`/非法值，或并发名额已满。
  - `500`：未预期内部错误。

```bash
curl -s -X POST -H "Content-Type: application/json" \
  -d '{"host_list":[{"host_id":"550e8400-e29b-41d4-a716-446655440000"}]}' \
  http://127.0.0.1:8888/cobbler/queryPowerStatus
```

```json
{
  "code": 200,
  "msg": "处理完成",
  "data": [
    {
      "host_id": "550e8400-e29b-41d4-a716-446655440000",
      "result": "succeed",
      "bmc_check": "passed",
      "power_state": "on",
      "reason_code": null,
      "reason": null
    }
  ]
}
```

#### 23. 执行电源控制：`POST /cobbler/controlPower`

仅在 `[host] bmc_power_mode` 为 `control` 时开放。逐机在独立短事务内按“先 `raw_host`、后 `installation_cleanup`”顺序执行 `SELECT ... FOR UPDATE NOWAIT`，复核装机与清理互斥并先查询当前电源状态，满足前置条件后至多下发一次控制命令。

- **请求体**（JSON，禁止任何额外字段）：
  - `host_list`（array\<object\>，必填）：1–10 项，每项仅允许 `host_id`（UUID 字符串，归一化后不得重复）。
  - `action`（string，必填）：`power_on`（开机）、`power_soft`（ACPI 正常关机，超时不自动补发强制关机）、`power_off`（强制断电）、`power_reset`（强制硬复位）。
- **响应**：
  - `200`：按请求顺序逐机返回 `data` 数组，每项含 `host_id`、`result`（`accepted` / `skipped` / `failed` / `unknown`）、`power_state`（**下发前**实测状态，未查询为 `unknown`）、`reason_code` 与 `reason`。对 `failed`、`unknown` 或响应丢失情况禁止自动重放写请求，应调用 `/cobbler/queryPowerStatus` 核实。
  - `400`：请求结构、字段、枚举或 UUID 非法，或归一化后存在重复 `host_id`。
  - `503`：启动门禁未通过、`bmc_power_mode` 非 `control`、配置非法，或并发名额已满。
  - `500`：未预期内部错误。

```bash
curl -s -X POST -H "Content-Type: application/json" \
  -d '{
    "host_list": [
      {"host_id": "550e8400-e29b-41d4-a716-446655440000"},
      {"host_id": "550e8400-e29b-41d4-a716-446655440001"}
    ],
    "action": "power_soft"
  }' \
  http://127.0.0.1:8888/cobbler/controlPower
```

```json
{
  "code": 200,
  "msg": "处理完成",
  "data": [
    {
      "host_id": "550e8400-e29b-41d4-a716-446655440000",
      "result": "accepted",
      "power_state": "on",
      "reason_code": null,
      "reason": null
    },
    {
      "host_id": "550e8400-e29b-41d4-a716-446655440001",
      "result": "skipped",
      "power_state": "unknown",
      "reason_code": "INSTALLING",
      "reason": "主机正在装机"
    }
  ]
}
```

#### 电源管理统一 `reason_code`

| `reason_code` | `result` | 适用接口 | 说明 |
| --- | --- | --- | --- |
| `HOST_NOT_FOUND` | `failed` | 两者 | 主机不存在 |
| `CREDENTIAL_ERROR` | `failed` | 两者 | `bmc_passwd` 解密失败或凭据字段无效 |
| `TOOL_UNAVAILABLE` | `failed` | 两者 | 运行环境缺少 `ipmitool` |
| `UNRECOGNIZED_OUTPUT` | `failed` | 两者 | 命令返回零退出码但无法识别电源状态 |
| `QUERY_FAILED` | `failed` | 两者 | 查询超时、认证拒绝、网络不可达或其他查询失败 |
| `INSTALLING` | `skipped` | 控制 | `raw_host.status == 3` |
| `CLEANUP_PENDING` | `skipped` | 控制 | 存在非 `done` 的 `installation_cleanup` 记录 |
| `BUSY` | `skipped` | 控制 | `FOR UPDATE NOWAIT` 命中 MySQL `3572` 锁冲突 |
| `ALREADY_ON` | `skipped` | 控制 | `power_on` 前实测已开机 |
| `ALREADY_OFF` | `skipped` | 控制 | `power_soft` / `power_off` 前实测已关机 |
| `RESET_REQUIRES_ON` | `skipped` | 控制 | `power_reset` 前实测为关机，禁止自动改为开机 |
| `BATCH_DEADLINE` | `skipped` | 两者 | 批次剩余预算不足 |
| `CONTROL_REJECTED` | `failed` | 控制 | 控制命令被 BMC 拒绝或返回非零退出码 |
| `CONTROL_UNCERTAIN` | `unknown` | 控制 | 控制命令发出后超时、断线或无法判定是否生效 |
| `DB_ERROR` | `failed` | 两者 | 除锁冲突外的单机数据库访问异常 |
