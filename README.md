简体中文 | [English](./README_EN.md)

# aops-cobbler

aops-cobbler 是 A-Ops 平台的操作系统自动安装服务，通过 Cobbler API 管理 ISO 镜像、Kickstart 配置、裸机主机和安装任务，并负责安装脚本管理与状态跟踪。服务内置同源 Web 管理台，启动后访问根路径 `/` 即可使用，同时提供完整的 REST API。

快速跳转：[前置条件](#前置条件) | [本地开发与测试](#本地开发与测试) | [生产部署](#生产部署) | [配置与路径参考](#配置与路径参考) | [REST API 文档](./docs/api.md)

## 前置条件

基础运行依赖：

- Python 3.9.9 及以上版本，依赖列表见 [requirements.txt](./requirements.txt)。换用其他 Python 版本前，先确认这些依赖兼容。
- MySQL 8.0，用来保存裸机信息和安装状态。
- 可访问的 Cobbler 服务和 API 账号。

运行完整装机流程还需准备：

- Linux 环境（RPM/systemd 部署命令适用于 yum/dnf 系统；容器示例基于 openEuler 22.03 LTS SP1）。
- 已配置 Cobbler、DHCP、TFTP 和 HTTP 服务，目标主机能通过 PXE 启动，并能访问安装资源和本服务的回调地址。
- 服务所在主机能访问目标主机的 BMC，已安装 `ipmitool`，并配置有效的 BMC 账号。
- `/opt/aops/script/after_os_installed.sh` 存在。RPM 包会自动安装该文件；从源码运行完整装机流程时，把仓库里的 `script/after_os_installed.sh` 复制到该路径。
- 服务进程有权执行 `mount` 和 `umount` 挂载 ISO loop 设备，能读写配置的上传、脚本、日志和 HTTP 资源目录，并且对 `/var/lib/tftpboot/pxelinux.cfg` 有写权限。
- 本服务把 ISO 挂载到本机 `/mnt/` 下再传给 Cobbler 导入。跨主机或容器部署时，Cobbler 必须在相同路径读到这些文件，只填远程 API 地址无法完成导入。

脚本与 Kickstart 模板中的 `$` 处理规则：通过 `script_name` 上传的独立 shell 脚本按普通 shell 写法提交，应用会自动转义；用户提交的 Kickstart 模板仍由 Cobbler/Cheetah 渲染，模板里要留给 shell 的 `$` 需写成 `\$`。

<details>
<summary>Kickstart 模板与脚本中的 <code>$</code> 转义细则</summary>

- 拼接 Kickstart 时，应用会自动转义内置安装后脚本和通过 `script_name` 上传的 shell 脚本中的 `$`。旧版本里如果曾为 Cheetah 手工转义过独立 shell 脚本，升级后应改回普通 shell 写法。
- 用户提交的 Kickstart 模板仍由 Cobbler/Cheetah 渲染：`rootpw --iscrypted` 中直接填写的密码散列会自动加上 `#raw` 保护，`$default_password_crypted` 等 Cobbler 变量照常替换；模板里其他需要留给 shell 的 `$` 仍需写成 `\$`。

</details>

## 本地开发与测试

除非另有说明，以下命令都在仓库根目录执行。

### 1. 安装依赖

```bash
git clone https://atomgit.com/openeuler/aops-cobbler.git
cd aops-cobbler
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

`requirements.txt` 包含 uWSGI 等带原生扩展的包。如需从源码编译，先安装 C 编译器和匹配当前 Python 的开发头文件（yum 系统通常安装 `gcc` 和 `python3-devel`）。如需镜像源，在 pip 命令末尾加上 `-i https://pypi.tuna.tsinghua.edu.cn/simple/`。

### 2. 初始化数据库

准备好 MySQL 实例后执行初始化脚本。把示例地址和管理员账号替换成实际值，按提示输入密码：

```bash
mysql -h 127.0.0.1 -P 3306 -u root -p < database/aops-cobbler.sql
```

脚本会创建并切换到 `aops` 数据库，新建 `raw_host`、`installation_cleanup` 和 `installation_event` 三张表。如果改用其他库名，同步修改 SQL 脚本和配置里的 `database_name`。随后给应用账号授予这三张表的读写权限，并把连接信息写入 `[mysql]`。

### 3. 修改本地配置

配置模板在 [conf/aops-cobbler.ini](./conf/aops-cobbler.ini)，服务默认读取 `/etc/aops/aops-cobbler.ini`。本地开发时，修改 [cobbled/conf/constant.py](./cobbled/conf/constant.py) 中的 `ConfigCons.BASE_CONFIG_PATH`，指向仓库 `conf` 目录的绝对路径：

```python
BASE_CONFIG_PATH = "/absolute/path/aops-cobbler/conf/"
```

这里填写目录路径，代码会自动拼接 `aops-cobbler.ini`。目前没有通过环境变量指定配置文件的入口。文件不存在时服务会回退到代码内置默认值，启动前先核对路径，避免误连示例数据库。

参照[配置与路径参考](#配置与路径参考)修改 INI 文件。本地开发时，把上传、脚本、HTTP 资源和日志目录设为当前用户可写的绝对路径并提前创建目录。修改配置后需要重启进程，不要把本机路径和真实账号密码提交到仓库。

### 4. 启动与验证

激活虚拟环境、完成配置和建库后启动服务：

```bash
python -m cobbled.manage
```

服务默认监听 `127.0.0.1:8888`。启动时会同时开启后台定时任务，定时检查装机状态，并根据 `installation_cleanup` 表清理已结束轮次的 Cobbler system 配置及同步 DHCP，因此开发调试应连接开发库，不要直连生产环境。

启动后，调用只读健康检查接口验证服务和依赖状态（把地址和端口换成实际配置）：

```bash
curl --fail-with-body --include \
  http://127.0.0.1:8888/cobbler/health
```

- **全量自检**（默认 `mode=full`）：校验进程存活、MySQL 连通与核心表（`raw_host`、`installation_cleanup`）、Cobbler XML-RPC 连通与凭据、关键目录（ISO、Kickstart、脚本、安装日志）权限、外部工具（`ipmitool`、`ksvalidator`）以及后台定时调度器状态。状态为 `ok` 或 `degraded` 时返回 HTTP `200`，核心依赖异常（`unhealthy`）时返回 HTTP `503`。结果默认在进程内缓存 5 秒，排障时追加 `?refresh=1` 强制实时探测。
- **轻量存活探针**（`?mode=live`）：只验证 API 进程和路由存活，不访问数据库或 Cobbler，适合 systemd、Docker 或 Kubernetes `livenessProbe` 高频调用：

```bash
curl --fail --show-error --include \
  "http://127.0.0.1:8888/cobbler/health?mode=live"
```

服务启动后，在浏览器访问根路径 `http://127.0.0.1:8888/`（或 `http://<cobbler_client.ip>:<cobbler_client.port>/`）即可打开内置 Web 管理台，包含主机与装机、ISO 镜像、Kickstart 模板、装机脚本与系统自检五个视图。管理台由纯静态资源直接提供，无额外前端构建依赖，仍不内置身份认证或 TLS，仅应在隔离管理网段内访问。如需直接下载主机批量导入 CSV 模板，也可调用 `GET /cobbler/getHostTemplateFile`。

### 5. 运行测试与目录说明

完成本地配置后，在仓库根目录运行 Python 单元测试和启动脚本测试：

```bash
python -m unittest discover -s cobbled/tests -p 'test_*.py' -v
bash cobbled/tests/test_startup_config.sh
```

测试导入业务模块时可能会初始化配置、日志、上传目录或调度器，应使用开发配置和可写目录。`cobbled/tests/server/` 下的脚本连接真实 Cobbler 并包含修改远端配置的操作，不要当作只读健康检查运行。

主要目录：

| 路径 | 用途 |
| --- | --- |
| `cobbled/` | API 入口、业务模块、内置 Web 管理台（`webui/`）、数据库访问与工具函数 |
| `cobbled/tests/` | 单元测试、回归测试、启动脚本测试与手动联调脚本 |
| `conf/` | 业务配置模板 |
| `database/` | 数据库初始化 SQL 与存量库升级脚本（`migrations/`） |
| `docs/` | REST API 参考文档（[api.md](./docs/api.md)）及专题设计、升级文档 |
| `script/` | 操作系统安装后执行的脚本 |
| `container/` | 容器部署示例 |

## 生产部署

### 1. 构建并安装 RPM

在有 yum、RPM 构建工具且软件源可用的 Linux 环境中构建。下面示例对应 spec 中的 `Version: v1.0.0`，版本号变动时同步调整归档文件名和目录前缀：

```bash
sudo yum install -y rpmdevtools python3-setuptools
rpmdev-setuptree

git archive HEAD --format=tar.gz \
  --prefix=aops-cobbler-v1.0.0/ \
  --output="$HOME/rpmbuild/SOURCES/aops-cobbler-v1.0.0.tar.gz"
cp aops-cobbler.spec "$HOME/rpmbuild/SPECS/"
rpmbuild -ba "$HOME/rpmbuild/SPECS/aops-cobbler.spec"
```

`HEAD` 只打包当前已提交内容，不含未提交改动；构建其他版本时换成对应的 tag 或 commit。归档文件名必须与 spec 中的 `Source0` 一致，包内顶层目录必须与 `%autosetup -n` 一致。二进制包输出到 `~/rpmbuild/RPMS/<架构>/`，源码包输出到 `~/rpmbuild/SRPMS/`。源码和脚本保持 LF 换行符，仅在确认存在 CRLF 问题时用 `dos2unix` 转换。

安装构建出的 RPM（按实际架构和路径调整）：

```bash
sudo yum localinstall -y "$HOME/rpmbuild/RPMS/x86_64/aops-cobbler-v1.0.0-1.x86_64.rpm"
```

注意 `aops-cobbler.spec` 声明了 `Conflicts: aops-manager`，不能与 `aops-manager` 同时安装。完整装机所需的系统工具和服务见[前置条件](#前置条件)。

### 2. 配置、建库与启动

新部署按[初始化数据库](#2-初始化数据库)创建库表；从旧版本升级存量库时，依次执行 [database/migrations/001-installation-cleanup.sql](./database/migrations/001-installation-cleanup.sql) 补齐字段与清理表、[database/migrations/002-host-unique-identities.sql](./database/migrations/002-host-unique-identities.sql) 建立唯一身份索引。002 使用窗口函数，要求 MySQL 8.0+ 或 MariaDB 10.2+，且执行前必须停止写入。002 会把被删行写入 `raw_host_002_backup`；核对迁移结果后执行 `DROP TABLE raw_host_002_backup;` 清理，该表含 `bmc_passwd` 密文，不要长期保留。

若 002 中途失败，不要直接反复重跑：

1. 先单独备份当前 `raw_host`（例如 `mysqldump -u root -p aops raw_host > /root/raw_host.before-restore.sql`），再核对状态。
2. 用 `SHOW INDEX FROM raw_host WHERE Key_name IN ('uk_raw_host_bmc_ip', 'uk_raw_host_host_mac');` 确认**两个**唯一索引都存在；只缺一个也属于半迁移态。
3. 核对 `raw_host_002_backup`。若索引不齐且备份含被删行，先处理重复身份，再用 `INSERT INTO raw_host SELECT b.* FROM raw_host_002_backup AS b WHERE NOT EXISTS (SELECT 1 FROM raw_host AS r WHERE r.host_id = b.host_id);` 只补回缺失行（`INSERT IGNORE` 会静默丢弃未插入的行，不要使用），并确认备份中的每一行都已回到 `raw_host` 后再重跑 002。

编辑 `/etc/aops/aops-cobbler.ini` 完成配置，并准备所需目录及权限。首次启动前必须在 `[crypto]` 中配置独立 Fernet key，或通过服务环境变量提供 `AOPS_AES_KEY`；未配置时服务启动会被拒绝。生成和轮转方式见 [crypto-key.md](./docs/crypto-key.md)。启动脚本会根据业务配置生成 `/opt/aops/uwsgi/cobbled.ini`，修改服务参数只需编辑 `/etc/aops/aops-cobbler.ini`。

启动并检查服务：

```bash
sudo systemctl daemon-reload
sudo systemctl start aops-cobbler
sudo systemctl status aops-cobbler
sudo journalctl -u aops-cobbler -n 100 --no-pager
sudo tail -n 100 /var/log/aops/uwsgi/aops-cobbler.log
sudo ss -lntp | grep ':8888'
```

修改过端口或日志路径时，同步调整检查命令。需要开机自启执行 `sudo systemctl enable aops-cobbler`，改动配置后执行 `sudo systemctl restart aops-cobbler`。接口验证方法同[启动与验证](#4-启动与验证)。

### 3. 容器部署示例

[container/](./container/) 提供 Dockerfile、Compose 文件和交互脚本。使用前注意以下四点：

- Dockerfile 从软件源安装 `aops-cobbler` RPM，不会打包当前工作区的 Python 源码。
- [软件源模板](./container/conf/aops-cobbler-install.repo) 写的是内网地址，需要替换成可访问且包含所需软件包的源。
- Dockerfile 未安装 `ipmitool`，容器也不包含 MySQL；开启 `check_bmc_connection = 1` 或执行装机前需补装 `ipmitool` 并连接外部数据库。
- Compose 使用 host 网络、特权模式和宿主机目录挂载，容器内运行 systemd。`./container/run.sh` 会安装 Docker 相关工具，并将模板复制到宿主机 `/etc/aops/`、`/etc/cobbler/` 和 `/var/lib/cobbler/`，可能覆盖同名文件；运行前务必备份或核对现有配置。尤其 `/etc/aops/aops-cobbler.ini` 可能是 AES key 的唯一副本，一旦被覆盖丢失，存量 `bmc_passwd` 将无法解密。脚本对已有 INI、key 初始化和模板复制的具体处理以其实现为准，首次启动前必须确认挂载的 `/etc/aops/aops-cobbler.ini` 中包含非 legacy 的 `[crypto] key`；升级已有部署需先按 [crypto-key.md](./docs/crypto-key.md) 迁移密码（`container/conf/aops-cobbler.ini` 省略了 `subnet_mask`，默认回退为 `24`）。

准备好之后，在 `container` 目录执行 `sudo bash run.sh`，按提示输入 `build`、`start-service` 或 `stop-service`。脚本调用 `docker-compose`，需保证该命令可用且 Docker 服务已启动。

### 4. 停止与卸载

```bash
sudo systemctl stop aops-cobbler
sudo systemctl status aops-cobbler
sudo yum remove -y aops-cobbler
```

停止后状态变为 `inactive`，此时 `systemctl status` 返回非零退出码属于正常现象。卸载 RPM 不会清理数据库、已上传镜像和运行日志，按需手动删除。

## 配置与路径参考

### 关键配置项

下表列出部署前需要核对的配置项，完整内容见 [conf/aops-cobbler.ini](./conf/aops-cobbler.ini)。模板里的地址和账号均为示例，按实际环境替换。

| 配置项 | 模板值或默认值 | 说明 |
| --- | --- | --- |
| `[cobbler_client] ip / port` | `127.0.0.1` / `8888` | 服务监听地址与端口。完整装机时 `ip` 也用来生成回调和资源地址，应填目标主机可达的实际 IP。 |
| `[cobbler_server] server / user / passwd` | 示例 API 地址与账号 | 填实际 Cobbler API 地址与凭据。 |
| `[mysql] ip / port / database_name` | 示例 IP / `3306` / `aops` | 填实际数据库地址、端口和库名。 |
| `[mysql] engine_format` | `mysql+pymysql://root:@%s:%s/%s` | 填应用数据库账号和密码，保留三个 `%s` 分别对应主机、端口和库名。账号密码里的 URL 特殊字符需要编码，且因模板使用 Python `%` 格式化，编码里的 `%` 要写成 `%%`（例如 `@` 写成 `%%40`）。 |
| `[log] LOG_DIR` | `/var/log/aops/cobbler/` | 业务日志目录，服务用户需可写。 |
| `[iso] upload_dir / max_content_length` | `/opt/aops/cobbler/iso/upload` / `5 * 1024 * 1024 * 1024` | ISO 上传目录和请求体上限（字节）。启动会校验上限为正整数；目录需可写且空间充足。 |
| `[iso] arch` | `x86_64,aarch64` | 允许上传和安装的镜像架构白名单，逗号分隔。 |
| `[ks] http_dir` | `/var/www/html/` | HTTP 资源根目录，Kickstart 文件实际保存在 `<http_dir>/ks/`，需可写且能通过 HTTP 访问。 |
| `[script] script_dir / max_content_length` | `/opt/aops/cobbler/script/upload` / `10240` | 脚本上传目录和单文件大小上限（字节）。 |
| `[crypto] key` | 无默认值 | **必填**。BMC 密码加密用的 Fernet key，也可用 `AOPS_AES_KEY` 环境变量提供。写入 INI 后执行 `chmod 600 /etc/aops/aops-cobbler.ini`。未配置或仍使用内置公开 key 时服务拒绝启动；升级与轮转步骤见 [crypto-key.md](./docs/crypto-key.md)。 |
| `[host] os_start_ip / os_end_ip / subnet_mask` | 示例地址范围 / `24` | 可分配的装机 IP 范围与掩码，与实际装机网段一致；装机请求也可按主机指定静态 `host_ip` 或复用已有地址。 |
| `[host] gateway` | 空 | 可选静态网关。留空时沿用装机网卡当前默认路由；无默认路由则保留网卡原有网关配置；原有配置也没有时不写网关。装机请求中的 `gateway` 会覆盖此项。 |
| `[host] check_bmc_connection` | `1` | 是否检查 BMC 连通性，开启后需要 `ipmitool` 和可用 BMC 网络。 |
| `[host] scheduler_interval_time / os_installed_time` | `5` / `30` | 定时检查间隔（1 至 59 分钟）和装机总超时（至少 1 分钟）。 |
| `[host] rpm_search_timeout` | `30` | 单次 `yum search` 超时时间（秒），启动会校验范围为 1 到 30；`install_rpm` 最多 10 个包、总长不超过 256 字符。 |
| `[host] os_install_log_dir` | `/var/log/osinstall/` | 装机日志目录，配合装机日志接收服务配置。 |
| `[host] enable_install_log_view` | `false` | 开启实时日志查看，独立于日志超时检查。修改后重启服务。 |
| `[host] enable_install_log_check` | `false` | 默认仅检查装机总超时。已配置外部日志接收服务且日志目录可读时，可设为 `true` 并重启服务，启用日志检查。 |
| `[host] install_log_startup_timeout` | `300` | 重启装机后等待本轮首条日志的宽限时间（秒，至少 1）。宽限期内不检查日志。 |
| `[host] install_log_stall_timeout` | `120` | 宽限期结束后，若本轮日志停止更新超过此时长（秒，至少 1），调度器判定装机超时。 |
| `[uwsgi]` | 见模板 | RPM/systemd 启动时由启动脚本读取并生成 uWSGI 配置；本地 `python -m cobbled.manage` 不使用 uWSGI。 |

> 从旧版本升级或轮转 AES key 时，直接改 key 会导致存量 `bmc_passwd` 无法解密。先停止服务并按 [crypto-key.md](./docs/crypto-key.md) 生成 `/root/aops-aes-key.new`，再执行 `python3 -m cobbled.tools.reencrypt_bmc_passwords --new-key-file /root/aops-aes-key.new` 迁移；旧 key 不是当前生效 key 时追加 `--old-key-file /root/aops-old-aes-key`。迁移成功后必须把新 key 写入 `[crypto] key`（或服务环境变量 `AOPS_AES_KEY`）再启动服务，否则服务会使用旧 key/无 key 并导致解密失败。若使用 `--skip-invalid`：非 dry-run 返回退出码 `3` 才表示已提交部分迁移，已迁移行已使用新 key，必须立即写入新 key 并启动服务，同时保留旧 key 处理被跳过的主机；`--dry-run` 返回退出码 `4` 只表示预演会发现被跳过的主机，未写入任何数据，不能据此认为已迁移。

### 装机进度与实时日志

存量环境升级前请执行 `database/migrations/004-installation-progress-events.sql`。在主机列表点击**详情 → 装机进度与日志**，装机中的主机默认打开此页。关闭实时日志仍可查看阶段时间线和下载已有日志压缩包。页面保留最近 5000 行，上滚可暂停自动滚动，搜索和清空仅作用于本地显示。

以下示例适用于隔离装机网段，生产使用前请结合实际 ISO 验证协议、端口及 HOSTNAME。在 openEuler 接收端安装 rsyslog 并创建目录。示例假设服务运行组为 root，使用专用组时请同步调整目录、文件和轮转配置的组权限。

```bash
dnf install -y rsyslog
mkdir -p /var/log/osinstall
chmod 750 /var/log/osinstall
```

新建 `/etc/rsyslog.d/aops-cobbler.conf`，将来源 IP 前缀替换为实际装机网段。分文件依据是报文中的 HOSTNAME，同网段不可信主机可能伪造该字段。

```text
module(load="imtcp")

template(name="AopsOsInstallLog" type="string" string="/var/log/osinstall/%HOSTNAME:::secpath-replace%.log")

ruleset(name="aops_osinstall") {
	if ($fromhost-ip startswith '172.30.240.') then {
		action(
			type="omfile"
			dynaFile="AopsOsInstallLog"
			dirCreateMode="0750"
			fileCreateMode="0640"
			createDirs="on"
		)
		stop
	}
}

input(type="imtcp" port="514" ruleset="aops_osinstall")
```

仅对装机子网放行 TCP 514，替换示例网段并重启 rsyslog。

```bash
firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="172.30.240.0/24" port protocol="tcp" port="514" accept'
firewall-cmd --reload
systemctl enable --now rsyslog
systemctl restart rsyslog
```

在 `/etc/logrotate.d/aops-cobbler-osinstall` 使用 `create` 轮转，使 inode 变化，便于识别文件替换。

```text
/var/log/osinstall/*.log {
	weekly
	rotate 4
	maxsize 50M
	missingok
	notifempty
	compress
	create 0640 root root
	sharedscripts
	postrotate
		/usr/bin/systemctl kill -s HUP rsyslog.service >/dev/null 2>&1 || true
	endscript
}
```

修改 `/etc/aops/aops-cobbler.ini` 并重启服务。

```ini
[host]
os_install_log_dir = /var/log/osinstall/
enable_install_log_view = true
```

```bash
systemctl restart aops-cobbler
```

容器部署时在宿主机运行 rsyslog，在 `container/docker-compose.yml` 对应服务下加入只读挂载，在容器配置中启用相同选项并重建容器。

```yaml
    volumes:
      - /var/log/osinstall:/var/log/osinstall:ro
```

从装机子网内的主机发送测试消息，将示例 IP 替换为接收端地址。

```bash
logger -n 172.30.240.2 -P 514 -T -t anaconda "aops-cobbler rsyslog test"
```

在接收端运行 `ls -la /var/log/osinstall/`，检查发送主机对应文件中是否有测试消息。再执行一次真实 PXE 装机，确认 Anaconda 日志实时写入 `<host_name>-<host_id>.log`。

### 常用文件路径

| 文件 | 用途 |
| --- | --- |
| `/etc/aops/aops-cobbler.ini` | 业务配置 |
| `/var/log/aops/cobbler/aops-cobbler.log` | 业务日志（默认路径） |
| `/opt/aops/uwsgi/cobbled.ini` | 启动脚本生成的 uWSGI 配置 |
| `/var/log/aops/uwsgi/aops-cobbler.log` | uWSGI 日志（默认路径） |

## 常见问题排查

- 模块导入失败，或 systemd 报找不到 `cobbled`：确认运行环境的 Python 与安装依赖的环境一致。systemd 启动脚本 `/usr/bin/aops-cobbler` 只在 `/usr/lib/python*/site-packages` 下查找 `cobbled`，装在其他路径会导致启动失败。
- 数据库连接或查询失败：核对地址、账号、`engine_format` 转义、库名，并确认 `raw_host`、`installation_cleanup` 和 `installation_event` 三张表已创建。
- 目录权限、ISO 挂载或 PXE 写入失败：检查服务用户对上传/脚本/日志/HTTP 目录及 `/var/lib/tftpboot/pxelinux.cfg` 的写权限、磁盘空间，以及容器特权与挂载权限。
- Cobbler 导入失败：检查 API 凭据，并确认 Cobbler 能读取本服务传入的 `/mnt/` 挂载路径。

## 相关文档与贡献

- 接口参数、响应格式与状态说明：[docs/api.md](./docs/api.md)
- 路由常量与注册关系：[cobbled/conf/constant.py](./cobbled/conf/constant.py)、[cobbled/url.py](./cobbled/url.py)
- 完整配置模板：[conf/aops-cobbler.ini](./conf/aops-cobbler.ini)

参与贡献：

1. Fork 本仓库并创建功能或修复分支。
2. 完成修改并运行相关测试。
3. 改动涉及使用方式时，同步更新中英文 README。
4. 提交 Pull Request，说明变更目的和验证结果。

本项目采用 [木兰宽松许可证第 2 版（Mulan PSL v2）](./LICENSE)。
