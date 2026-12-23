English | [简体中文](./README.md)

# aops-cobbler

aops-cobbler is the automated OS installation service for the A-Ops platform. It calls the Cobbler API to manage ISO images, Kickstart configurations, bare-metal hosts, and installation tasks. It also manages installation scripts and tracks installation status. The service includes a built-in Web UI served at `/` alongside its REST API.

Quick links: [Prerequisites](#prerequisites) | [Local development and testing](#local-development-and-testing) | [Production deployment](#production-deployment) | [Configuration and path reference](#configuration-and-path-reference) | [REST API docs](./docs/api.md)

## Prerequisites

Base runtime requirements:

- Python 3.9.9 or later. [requirements.txt](./requirements.txt) lists all Python dependencies. Before using another Python version, check that those dependencies support it.
- MySQL 8.0 to store bare-metal host records and installation status.
- An accessible Cobbler service and API credentials.

The complete installation workflow also requires:

- Linux. The RPM and systemd deployment commands below target systems with `yum` or `dnf`. The container example uses openEuler 22.03 LTS SP1.
- Configured Cobbler, DHCP, TFTP, and HTTP services. Target hosts must boot through PXE and reach both the installation resources and this service's callback URL.
- BMC network access from this service to target hosts, `ipmitool`, and valid BMC credentials.
- The post-installation script at `/opt/aops/script/after_os_installed.sh`. The RPM package installs this file. If you run the complete workflow from source, copy `script/after_os_installed.sh` from this repository to that path.
- Permission to run `mount` and `umount` for ISO loop mounts, read and write access to the configured upload, script, log, and HTTP resource directories, and write access to `/var/lib/tftpboot/pxelinux.cfg`.
- Shared visibility of `/mnt/`. This service mounts ISO images under `/mnt/` on its own host and passes that path to Cobbler for import. Across separate hosts or containers, Cobbler must read the files at the same path. A remote API address alone is not enough.

For `$` escaping in scripts and Kickstart templates, upload standalone shell scripts through `script_name` as ordinary shell scripts because the service escapes them automatically. Cobbler and Cheetah still render user-provided Kickstart templates, so write `\$` for any `$` in the template that must remain literal for the shell.

<details>
<summary>Details on <code>$</code> escaping in Kickstart templates and scripts</summary>

- When appending scripts to Kickstart, the service escapes `$` in the built-in post-installation script and in shell scripts uploaded through `script_name`. If you added manual Cheetah escaping to standalone shell scripts in an older version, restore them to ordinary shell syntax after upgrading.
- Cobbler and Cheetah still render user-provided Kickstart templates. The service wraps literal password hashes in `rootpw --iscrypted` with `#raw`, and Cobbler still substitutes variables such as `$default_password_crypted`. Write `\$` for any other `$` in the template that must remain literal for the shell.

</details>

## Local development and testing

Unless stated otherwise, run all commands from the repository root.

### 1. Install dependencies

```bash
git clone https://atomgit.com/openeuler/aops-cobbler.git
cd aops-cobbler
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

`requirements.txt` includes packages with native extensions, such as uWSGI. To build them from source, install a C compiler and development headers matching your Python version. On `yum` systems, install `gcc` and `python3-devel`. To use a mirror, append `-i https://pypi.tuna.tsinghua.edu.cn/simple/` to the `pip` command.

### 2. Initialize the database

Prepare a MySQL instance, then run the initialization script. Replace the example host and administrator account with your actual values, and enter the password at the prompt:

```bash
mysql -h 127.0.0.1 -P 3306 -u root -p < database/aops-cobbler.sql
```

The script creates and selects the `aops` database, then creates the `raw_host`, `installation_cleanup` and `installation_event` tables. To use another database name, update both the SQL script and `database_name` in your configuration file. Grant the application account read and write permissions on all three tables, then put the connection settings under `[mysql]`.

### 3. Update local configuration

The configuration template is [conf/aops-cobbler.ini](./conf/aops-cobbler.ini). By default, the service loads `/etc/aops/aops-cobbler.ini`. For local development, edit `ConfigCons.BASE_CONFIG_PATH` in [cobbled/conf/constant.py](./cobbled/conf/constant.py) to point to the absolute path of the repository's `conf` directory:

```python
BASE_CONFIG_PATH = "/absolute/path/aops-cobbler/conf/"
```

Set a directory path. The code appends `aops-cobbler.ini` automatically. No environment variable selects the configuration file. If the file does not exist, the service falls back to built-in defaults. Check the path before starting so you do not connect to the example database by mistake.

Update the configuration file using [Configuration and path reference](#configuration-and-path-reference). For local development, set the upload, script, HTTP resource, and log directories to absolute paths writable by your user, and create them first. After changing configuration, restart the process. Do not commit local paths or real credentials.

### 4. Start and verify the service

With the virtual environment active, configuration updated, and database initialized, start the service:

```bash
python -m cobbled.manage
```

The service listens on `127.0.0.1:8888` by default. Startup also runs the background scheduler, which checks installation status, removes Cobbler system entries for finished rounds using `installation_cleanup`, and syncs DHCP. Connect to a development database rather than production.

After the service starts, call the read-only health check endpoint to verify the service and its dependencies. Replace the address and port with your configured values:

```bash
curl --fail-with-body --include \
  http://127.0.0.1:8888/cobbler/health
```

- **Full self-check.** The default `mode=full` checks process liveness, MySQL connectivity, the `raw_host` and `installation_cleanup` tables, Cobbler XML-RPC connectivity and credentials, permissions on the ISO, Kickstart, script, and install log directories, the `ipmitool` and `ksvalidator` tools, and background scheduler status. It returns HTTP `200` for `ok` or `degraded`, and HTTP `503` when a core dependency is `unhealthy`. Results stay cached in-process for 5 seconds. To force a live probe during troubleshooting, append `?refresh=1`.
- **Lightweight liveness probe.** Passing `?mode=live` checks only API process and routing without touching MySQL or Cobbler, which fits frequent systemd, Docker, or Kubernetes `livenessProbe` checks:

```bash
curl --fail --show-error --include \
  "http://127.0.0.1:8888/cobbler/health?mode=live"
```

After the service starts, open `http://127.0.0.1:8888/` (or `http://<cobbler_client.ip>:<cobbler_client.port>/`) in a browser to use the built-in Web UI covering hosts and installation, ISO images, Kickstart templates, post-installation scripts, and system health checks. The Web UI is served as static assets with no extra frontend build dependencies; it still provides no built-in authentication or TLS and should remain on an isolated management network. To download the host import CSV template directly, call `GET /cobbler/getHostTemplateFile`.

### 5. Run tests and inspect the layout

After completing local configuration, run the Python unit tests and the startup script test from the repository root:

```bash
python -m unittest discover -s cobbled/tests -p 'test_*.py' -v
bash cobbled/tests/test_startup_config.sh
```

Importing application modules in tests may initialize configuration, logs, upload directories, or the scheduler. Use development configuration and writable directories. Scripts in `cobbled/tests/server/` connect to a real Cobbler instance and modify remote configuration, so do not run them as read-only health checks.

Main directories:

| Path | Purpose |
| --- | --- |
| `cobbled/` | API entry point, business modules, built-in Web UI (`webui/`), database access, and utilities |
| `cobbled/tests/` | Unit tests, regression tests, startup script tests, and manual integration scripts |
| `conf/` | Application configuration template |
| `database/` | Database initialization SQL and upgrade scripts for existing databases in `migrations/` |
| `docs/` | REST API reference [api.md](./docs/api.md), design docs, and upgrade docs |
| `script/` | Post-installation scripts |
| `container/` | Container deployment example |

## Production deployment

### 1. Build and install the RPM

Build on a Linux host with `yum`, RPM build tools, and accessible package repositories. This example matches `Version: v1.0.0` in `aops-cobbler.spec`. If the version changes, update both the archive filename and the directory prefix:

```bash
sudo yum install -y rpmdevtools python3-setuptools
rpmdev-setuptree

git archive HEAD --format=tar.gz \
  --prefix=aops-cobbler-v1.0.0/ \
  --output="$HOME/rpmbuild/SOURCES/aops-cobbler-v1.0.0.tar.gz"
cp aops-cobbler.spec "$HOME/rpmbuild/SPECS/"
rpmbuild -ba "$HOME/rpmbuild/SPECS/aops-cobbler.spec"
```

`HEAD` packages the current committed revision and excludes uncommitted changes. To build another revision, replace `HEAD` with a tag or commit. The archive filename must match `Source0`, and its top-level directory must match `%autosetup -n` in `aops-cobbler.spec`. `rpmbuild` writes binary packages to `~/rpmbuild/RPMS/<architecture>/` and source packages to `~/rpmbuild/SRPMS/`. Keep LF line endings in source files and scripts, and run `dos2unix` only after confirming a CRLF issue.

Install the built RPM. Replace the architecture and path with your build output:

```bash
sudo yum localinstall -y "$HOME/rpmbuild/RPMS/x86_64/aops-cobbler-v1.0.0-1.x86_64.rpm"
```

`aops-cobbler.spec` declares `Conflicts: aops-manager`, so you cannot install `aops-cobbler` alongside `aops-manager`. For system tools and services needed by the complete installation workflow, see [Prerequisites](#prerequisites).

### 2. Configure, initialize the database, and start

For a new deployment, follow [Initialize the database](#2-initialize-the-database) to create the database and tables. When upgrading an existing database from an older version, run [database/migrations/001-installation-cleanup.sql](./database/migrations/001-installation-cleanup.sql) to add the new columns and cleanup table, then [database/migrations/002-host-unique-identities.sql](./database/migrations/002-host-unique-identities.sql) to add the unique identity indexes. Migration 002 uses window functions and requires MySQL 8.0+ or MariaDB 10.2+; stop writes before running it. Migration 002 copies deleted rows into `raw_host_002_backup`; after verifying the result, run `DROP TABLE raw_host_002_backup;` to remove it. The table contains encrypted `bmc_passwd` values and must not be kept permanently.

If migration 002 fails midway, do not simply rerun it:

1. Back up the current `raw_host` first (for example `mysqldump -u root -p aops raw_host > /root/raw_host.before-restore.sql`), then inspect the state.
2. Confirm **both** unique indexes exist with `SHOW INDEX FROM raw_host WHERE Key_name IN ('uk_raw_host_bmc_ip', 'uk_raw_host_host_mac');`. A missing index means a half-migrated state.
3. Inspect `raw_host_002_backup`. If the indexes are incomplete and rows were deleted, resolve the duplicate identities first, then restore only missing rows with `INSERT INTO raw_host SELECT b.* FROM raw_host_002_backup AS b WHERE NOT EXISTS (SELECT 1 FROM raw_host AS r WHERE r.host_id = b.host_id);`. Do not use `INSERT IGNORE`, which silently drops rows that were not inserted. Verify every backup row is back in `raw_host` before rerunning 002.

Edit `/etc/aops/aops-cobbler.ini` and prepare the required directories and permissions. Before the first start, configure an explicit Fernet key under `[crypto]`, or provide `AOPS_AES_KEY` through the service environment; service startup is refused without one. See [crypto-key.md](./docs/crypto-key.md) for generation and rotation. The startup script generates `/opt/aops/uwsgi/cobbled.ini` from `/etc/aops/aops-cobbler.ini`, so edit only `/etc/aops/aops-cobbler.ini` when changing service settings.

Start and check the service:

```bash
sudo systemctl daemon-reload
sudo systemctl start aops-cobbler
sudo systemctl status aops-cobbler
sudo journalctl -u aops-cobbler -n 100 --no-pager
sudo tail -n 100 /var/log/aops/uwsgi/aops-cobbler.log
sudo ss -lntp | grep ':8888'
```

If you changed the port or log path, adjust these commands accordingly. To start at boot, run `sudo systemctl enable aops-cobbler`. After changing configuration, run `sudo systemctl restart aops-cobbler`. Verify the API using the steps in [Start and verify the service](#4-start-and-verify-the-service).

### 3. Container deployment example

[container/](./container/) contains a Dockerfile, a Compose file, and an interactive script. Check these four points before running them:

- The Dockerfile installs the `aops-cobbler` RPM from a package repository. It does not package Python source from your working tree.
- [aops-cobbler-install.repo](./container/conf/aops-cobbler-install.repo) points to an internal network address. Replace it with an accessible repository that provides the required packages.
- The Dockerfile does not install `ipmitool`, and the container does not include MySQL. Before enabling `check_bmc_connection = 1` or running installations, install `ipmitool` and connect to an external MySQL database.
- Compose uses host networking, privileged mode, and host directory mounts, and runs systemd inside the container. `./container/run.sh` installs Docker tools and copies templates into `/etc/aops/`, `/etc/cobbler/`, and `/var/lib/cobbler/` on the host, potentially overwriting existing files of the same name. Back up or review existing host configuration before running it: `/etc/aops/aops-cobbler.ini` may be the only copy of the AES key, and losing it makes existing `bmc_passwd` values undecryptable. The script's exact handling of an existing INI, key initialization, and template copying follows its implementation. Before the first start, verify that the mounted `/etc/aops/aops-cobbler.ini` contains a non-legacy `[crypto] key`. For upgrades, migrate passwords as described in [crypto-key.md](./docs/crypto-key.md) first. `container/conf/aops-cobbler.ini` omits `subnet_mask`, so the service falls back to `24`.

When ready, run `sudo bash run.sh` from the `container` directory and enter `build`, `start-service`, or `stop-service` at the prompt. The script runs `docker-compose`, so confirm that the command is available and the Docker daemon is running.

### 4. Stop and uninstall

```bash
sudo systemctl stop aops-cobbler
sudo systemctl status aops-cobbler
sudo yum remove -y aops-cobbler
```

After stopping, the status should show `inactive`. A nonzero exit code from `systemctl status` is normal in that state. Removing the RPM does not delete the database, uploaded images, or runtime logs. Delete those manually if needed.

## Configuration and path reference

### Key settings

Review these settings before deployment. See [conf/aops-cobbler.ini](./conf/aops-cobbler.ini) for the full template. Addresses and credentials in the template are examples and must be replaced for your environment.

| Setting | Template or default value | Description |
| --- | --- | --- |
| `[cobbler_client] ip / port` | `127.0.0.1` / `8888` | Listen address and port. During installation, `ip` is also used to build callback and resource URLs, so set an IP reachable by target hosts. |
| `[cobbler_server] server / user / passwd` | Example API address and credentials | Actual Cobbler API address and credentials. |
| `[mysql] ip / port / database_name` | Example IP / `3306` / `aops` | Actual database host, port, and database name. |
| `[mysql] engine_format` | `mysql+pymysql://root:@%s:%s/%s` | Application database username and password. Keep the three `%s` placeholders for host, port, and database name. URL-encode special characters in credentials, and write each encoded `%` as `%%` because the template uses Python `%` formatting, for example write `@` as `%%40`. |
| `[log] LOG_DIR` | `/var/log/aops/cobbler/` | Application log directory. Must be writable by the service user. |
| `[iso] upload_dir / max_content_length` | `/opt/aops/cobbler/iso/upload` / `5 * 1024 * 1024 * 1024` | ISO upload directory and request body limit in bytes. Startup checks that the limit is a positive integer. The directory must be writable and have enough disk space. |
| `[iso] arch` | `x86_64,aarch64` | Comma-separated allowlist of image architectures for upload and installation. |
| `[ks] http_dir` | `/var/www/html/` | HTTP resource root. The service stores Kickstart files under `<http_dir>/ks/`, which must be writable and served over HTTP. |
| `[script] script_dir / max_content_length` | `/opt/aops/cobbler/script/upload` / `10240` | Script upload directory and per-file size limit in bytes. |
| `[crypto] key` | No default | **Required.** Fernet key used to encrypt BMC passwords; it can also be supplied through `AOPS_AES_KEY`. Run `chmod 600 /etc/aops/aops-cobbler.ini` after writing the key. The service refuses to start when the key is missing or still the built-in public key. See [crypto-key.md](./docs/crypto-key.md) for upgrade and rotation steps. |
| `[host] os_start_ip / os_end_ip / subnet_mask` | Example address range / `24` | Allocatable installation IP range and subnet mask matching the installation network. Installation requests can also assign a static `host_ip` per host or reuse an existing address. |
| `[host] gateway` | Empty | Optional static gateway. When empty, the service uses the installation interface's current default route. If none exists, it keeps any gateway already in the interface profile, or writes no gateway if none is set. A `gateway` field in the installation request overrides this setting. |
| `[host] check_bmc_connection` | `1` | Enables BMC connectivity checks when set to `1`. Requires `ipmitool` and BMC network access. |
| `[host] scheduler_interval_time / os_installed_time` | `5` / `30` | Scheduled check interval (1 to 59 minutes) and total installation timeout (at least 1 minute). |
| `[host] rpm_search_timeout` | `30` | Timeout in seconds for each `yum search` query. Startup validates that the value is from 1 to 30. `install_rpm` accepts at most 10 packages and 256 characters total. |
| `[host] os_install_log_dir` | `/var/log/osinstall/` | Installation log directory. Match this path with your installation log receiver. |
| `[host] enable_install_log_view` | `false` | Enable live log reads independently of log timeout checks. Restart after changing this setting. |
| `[host] enable_install_log_check` | `false` | By default, only the total timeout applies. With an external log receiver and a readable log directory, set this to `true` and restart the service to enable log checks. |
| `[host] install_log_startup_timeout` | `300` | Grace period after reboot for the first log entry of this installation, in seconds (minimum 1). Log checks start when this period ends. |
| `[host] install_log_stall_timeout` | `120` | After the grace period, the installation times out if its log stops updating for longer than this many seconds (minimum 1). |
| `[uwsgi]` | See template | Read by the startup script to generate uWSGI configuration under RPM and systemd. Local `python -m cobbled.manage` does not use uWSGI. |

> Changing the AES key without migrating existing data makes `bmc_passwd` unreadable. Stop the service, generate `/root/aops-aes-key.new` as described in [crypto-key.md](./docs/crypto-key.md), and run `python3 -m cobbled.tools.reencrypt_bmc_passwords --new-key-file /root/aops-aes-key.new` before upgrading or rotating the key. Add `--old-key-file /root/aops-old-aes-key` when the old key is not the current effective key. After migration, configure the new key in `[crypto] key` (or the service `AOPS_AES_KEY` environment variable) before starting the service; otherwise it will use the old or missing key and fail to decrypt passwords. If `--skip-invalid` is used, only exit code `3` from a non-dry-run means a partial migration was committed: already-migrated rows use the new key, so write the new key and start the service immediately while keeping the old key to retry the skipped hosts. Exit code `4` from `--dry-run` only reports that skipped hosts would be found; no data was written, so it must not be treated as a completed migration.

### Installation progress and live logs

Before upgrading, apply `database/migrations/004-installation-progress-events.sql`. Open **详情 → 装机进度与日志** for a host. During installation this tab opens automatically. The stage timeline works with log viewing disabled. The viewer keeps the latest 5,000 lines. Search and clear affect only the local display. Scroll up to pause following. ZIP downloads remain available independently of live viewing.

The following example assumes an isolated installation network. Verify the protocol, port and HOSTNAME with your ISO before production use. On the openEuler receiver, install rsyslog and create the directory. Adjust the group throughout if the service runs outside the root group.

```bash
dnf install -y rsyslog
mkdir -p /var/log/osinstall
chmod 750 /var/log/osinstall
```

Save this as `/etc/rsyslog.d/aops-cobbler.conf`. Replace the source prefix with your installation network. The sender supplies HOSTNAME, so another machine on the same network could impersonate a host.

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

Allow TCP 514 only from the installation subnet. Replace the example CIDR and restart rsyslog.

```bash
firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="172.30.240.0/24" port protocol="tcp" port="514" accept'
firewall-cmd --reload
systemctl enable --now rsyslog
systemctl restart rsyslog
```

Use `create` in `/etc/logrotate.d/aops-cobbler-osinstall` so rotation changes the inode and the reader can detect replacement.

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

Update `/etc/aops/aops-cobbler.ini` and restart the service.

```ini
[host]
os_install_log_dir = /var/log/osinstall/
enable_install_log_view = true
```

```bash
systemctl restart aops-cobbler
```

For containers, run rsyslog on the host. Add this read-only mount to the service in `container/docker-compose.yml`, set the same options in the container configuration and recreate the container.

```yaml
    volumes:
      - /var/log/osinstall:/var/log/osinstall:ro
```

From a machine on the installation subnet, send a test message to the receiver (replace the example IP).

```bash
logger -n 172.30.240.2 -P 514 -T -t anaconda "aops-cobbler rsyslog test"
```

On the receiver, run `ls -la /var/log/osinstall/` and check the sender's file for the message. Then run a real PXE installation and verify that Anaconda messages reach `<host_name>-<host_id>.log`.

### Common file paths

| File | Purpose |
| --- | --- |
| `/etc/aops/aops-cobbler.ini` | Application configuration |
| `/var/log/aops/cobbler/aops-cobbler.log` | Default application log |
| `/opt/aops/uwsgi/cobbled.ini` | uWSGI configuration generated by the startup script |
| `/var/log/aops/uwsgi/aops-cobbler.log` | Default uWSGI log |

## Troubleshooting

- If module imports fail or systemd reports that `cobbled` cannot be found, verify that the service uses the Python environment where you installed the dependencies. The startup script `/usr/bin/aops-cobbler` searches only `/usr/lib/python*/site-packages` for `cobbled`, so installing the package elsewhere causes startup to fail.
- If database connections or queries fail, check the host, credentials, `engine_format` escaping, database name, and whether `raw_host`, `installation_cleanup` and `installation_event` exist.
- If directory permissions, ISO mounts, or PXE writes fail, check service user write permissions on the upload, script, log, and HTTP directories and on `/var/lib/tftpboot/pxelinux.cfg`, check disk space, and verify container privileges and mount permissions.
- If Cobbler imports fail, check API credentials and confirm that Cobbler can read the `/mnt/` mount path passed by this service.

## Related docs and contributing

- Endpoint parameters, response schemas, and status definitions: [docs/api.md](./docs/api.md), written in Chinese
- Route constants and registrations: [cobbled/conf/constant.py](./cobbled/conf/constant.py), [cobbled/url.py](./cobbled/url.py)
- Full configuration template: [conf/aops-cobbler.ini](./conf/aops-cobbler.ini)

Contributing:

1. Fork this repository and create a feature or fix branch.
2. Make your changes and run relevant tests.
3. If your changes affect usage, update both the Chinese and English README files.
4. Submit a pull request describing the purpose and verification results.

This project uses the [Mulan Permissive Software License, Version 2 (Mulan PSL v2)](./LICENSE).
