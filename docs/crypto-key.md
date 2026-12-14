# BMC 密码加密密钥配置、升级与轮转

aops-cobbler 使用 Fernet key 加密 `raw_host.bmc_passwd`。该 key 必须由部署方提供，不能再使用仓库内置的公开默认值。

## 1. 生成密钥

生成 key 并保存到仅 root 可读的文件，避免直接打印到终端或写入命令历史：

```bash
(umask 077; python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" \
  > /root/aops-aes-key.new)
chmod 600 /root/aops-aes-key.new
```

把文件内容写入 `/etc/aops/aops-cobbler.ini`：

```ini
[crypto]
key=<文件内容>
```

并通过命令收紧配置文件权限：

```bash
chmod 600 /etc/aops/aops-cobbler.ini
```

如果不使用 INI，可临时通过环境变量提供：

```bash
export AOPS_AES_KEY="$(cat /root/aops-aes-key.new)"
```

但环境变量只对当前进程有效，生产部署仍应把 key 持久化到 INI 或由服务管理器注入。

密钥来源优先级如下：

1. 非空 `AOPS_AES_KEY` 优先；
2. 否则使用 `[crypto] key`；
3. 两者都为空或仍为内置公开 key 时，服务拒绝启动。

## 2. 新部署

生成独立 key，写入 INI 或环境变量后启动服务即可。RPM 安装/升级**都不会**自动生成或替换 key，`%post` 只把 `/etc/aops/aops-cobbler.ini` 收紧为 `0600`，缺 key 时给出警告；这样可以避免卸载重装复用旧库、强制重装等场景下静默换 key 导致存量 `bmc_passwd` 全部无法解密。存量数据必须先按第 3 节迁移后再配置新 key。容器首次构建由 `container/run.sh` 生成。配置模板中的 `key=` 是待填写占位项，手工复制后必须替换。不要多个环境共用同一个 key，也不要保留 `/root/aops-aes-key.new` 之类临时文件。

启动拒绝由 uWSGI 导入 `cobbled.manage` 时校验；`python -m cobbled.manage` 也会在启动服务器前校验。仍建议统一通过 systemd 入口启动。

## 3. 旧版本升级或 key 轮转

升级机器可能仍在使用内置公开 key。直接换成新 key 会导致存量 `bmc_passwd` 无法解密，因此必须先停止服务并重新加密数据。

1. 备份数据库，并限制备份文件权限：

   ```bash
   backup=/root/raw_host.before-key-rotation.sql
   (umask 077; mysqldump -u root -p aops raw_host > "${backup}") || {
       rm -f "${backup}"
       echo "mysqldump failed; aborting key rotation" >&2
       exit 1
   }
   [ -s "${backup}" ] || { rm -f "${backup}"; echo "empty backup; aborting key rotation" >&2; exit 1; }
   chmod 600 "${backup}"
   ```

2. 停止服务：

   ```bash
   systemctl stop aops-cobbler
   ```

3. 生成新 key 并保存到临时文件（仅 root 可读）：

   ```bash
   (umask 077; python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" \
     > /root/aops-aes-key.new)
   chmod 600 /root/aops-aes-key.new
   ```

   如果旧 key 不是内置遗留 key，用同样方式保存旧 key，避免直接把 key 写在命令行：

   ```bash
   read -rsp 'Old AES key: ' old_aes_key
   (umask 077; printf '%s\n' "${old_aes_key}" > /root/aops-old-aes-key)
   unset old_aes_key
   chmod 600 /root/aops-old-aes-key
   ```

   然后做 dry-run 检查（未提供 `--old-key-file` 时默认选用与新 key 不同的当前配置 key：优先 `AOPS_OLD_AES_KEY`，其次 `AOPS_AES_KEY`，再次 INI；若 `AOPS_AES_KEY` 已指向新 key 会自动改用 INI；找不到旧 key 时直接报错，必须显式提供 `--old-key`/`--old-key-file` 或设置 `AOPS_OLD_AES_KEY`，只有存量数据确由内置公开 key 加密时才追加 `--legacy-old-key`）：

   ```bash
   python3 -m cobbled.tools.reencrypt_bmc_passwords \
     --new-key-file /root/aops-aes-key.new --dry-run || exit 1
   ```

   旧 key 不是遗留 key 时追加 `--old-key-file /root/aops-old-aes-key`。dry-run 只统计会迁移的行数，不写数据库；失败时不要继续后续步骤。

4. 正式迁移：

   ```bash
   python3 -m cobbled.tools.reencrypt_bmc_passwords \
     --new-key-file /root/aops-aes-key.new
   ```

   旧 key 不是遗留 key 时同样追加 `--old-key-file /root/aops-old-aes-key`。

   工具会事务性更新 `raw_host.bmc_passwd`。如果任一 Fernet 密文无法用旧 key 解密，默认整体回滚并列出主机 ID；确认这些主机需要人工处理后，可加 `--skip-invalid` 跳过并继续迁移其余主机。使用 `--skip-invalid` 且确实跳过了主机时，工具返回退出码 `3`，表示部分成功（参数用法错误仍由 argparse 返回 `2`）。

   - 退出码 `0`：全部迁移成功，继续步骤 5。
   - 退出码 `1`：整体回滚，本次没有迁移成功；不要写新 key，处理后重跑。
   - 退出码 `3`：已提交部分迁移。已迁移行当前使用新 key，必须立即把新 key 写入 INI/环境变量后再启动服务；同时保留旧 key 文件，处理被跳过的主机后重跑迁移工具。
   - 退出码 `4`：dry-run 且会跳过部分主机，未写入任何数据；先处理这些主机，再正式迁移。

5. 在步骤 4 退出码为 `0` 或 `3` 后，把新 key 写入 `/etc/aops/aops-cobbler.ini`。退出码 `3` 时写入新 key 后应立即启动服务以恢复已迁移主机，但被跳过的主机仍会解密失败，直到再次迁移完成。这一步只写文件，不启动服务。

   绑定挂载的单文件不能用 `sed -i` 或 `mv` 覆盖，否则会替换 inode，运行中的容器仍会读到旧内容。下面写临时文件后用 `cat >` 覆盖原文件，并且**只重写 `[crypto]` 段内的 key**，其它段的同名选项保持不动：

   ```bash
   [ -s /root/aops-aes-key.new ] || { echo "missing or empty new key file" >&2; exit 1; }
   ini=/etc/aops/aops-cobbler.ini
   [ -f "${ini}" ] || { echo "missing ${ini}" >&2; exit 1; }
   key_value=$(cat /root/aops-aes-key.new)
   tmp=$(mktemp)
   awk -v key="key=${key_value}" '
     BEGIN { in_crypto=0; wrote=0 }
     /^[[:space:]]*\[/ {
       if (in_crypto && !wrote) { print key; wrote=1 }
       in_crypto = ($0 ~ /^[[:space:]]*\[crypto\][[:space:]]*$/)
       print
       next
     }
     in_crypto && tolower($0) ~ /^[[:space:]]*#?[[:space:]]*key[[:space:]]*=/ {
       if (!wrote) { print key; wrote=1 }
       next
     }
     { print }
     END {
       if (in_crypto && !wrote) { print key; wrote=1 }
       else if (!wrote) { print ""; print "[crypto]"; print key; wrote=1 }
     }
   ' "${ini}" > "${tmp}" || { rm -f "${tmp}"; exit 1; }
   chmod 600 "${ini}" || { rm -f "${tmp}"; echo "chmod failed" >&2; exit 1; }
   cat "${tmp}" > "${ini}" || { rm -f "${tmp}"; exit 1; }
   rm -f "${tmp}"
   awk -v expected="key=${key_value}" '
     /^[[:space:]]*\[/ { in_crypto = ($0 ~ /^[[:space:]]*\[crypto\][[:space:]]*$/); next }
     in_crypto && tolower($0) ~ /^[[:space:]]*key[[:space:]]*=/ { count++; ok = ($0 == expected) }
     END { exit !(count == 1 && ok) }
   ' "${ini}" || { echo "key verification failed" >&2; exit 1; }
   unset key_value
   ```

   如果写入或校验失败，临时 key 文件会保留，便于排查后重试。写入成功后先执行第 6 步，暂时不要删除新旧 key 文件。

6. 启动并验证服务：

   ```bash
   systemctl start aops-cobbler
   ```

7. 验证服务健康和部分主机的 BMC 连通性。确认健康且迁移工具输出中没有 `invalid_host_ids` 后，再删除临时 key 和数据库备份：

   ```bash
   rm -f /root/aops-aes-key.new /root/aops-old-aes-key
   rm -f /root/raw_host.before-key-rotation.sql
   ```

   如果仍有 `invalid_host_ids`，保留 `/root/aops-old-aes-key` 和数据库备份，处理这些主机后可以再次运行迁移工具。

## 4. 容器部署

容器通过 `/etc/aops/aops-cobbler.ini` 挂载使用宿主机配置，且容器内由 systemd 管理服务。请在挂载的 INI 中配置 `[crypto] key`；`run.sh build` 在 INI 不存在时，若提供了合法 `AOPS_AES_KEY` 会直接用它生成 INI，避免构建与运行时出现两套不同的 key（未提供时才随机生成）。`run.sh start-service` 同样校验非空 `AOPS_AES_KEY`：仅在 INI 缺少 key 时用它生成 INI；若 INI 已有有效 key 但与之不一致，则拒绝启动，必须先统一两者（迁移期间保留旧 key 以便回滚/重试，迁移完成后再把新 key 写入 INI）；若 INI 仍是内置 legacy key 则直接拒绝启动并要求先迁移存量密码。compose 不再向容器注入 `AOPS_AES_KEY`，服务进程以挂载 INI 中的 `[crypto] key` 为唯一来源；不要把 key 写进 uWSGI ini，以免形成第二份高优先级副本并在轮转时静默覆盖 INI。迁移前先停止容器内服务，不要在服务运行期间迁移：

```bash
docker-compose up -d
docker exec aops-cobbler systemctl stop aops-cobbler
docker cp /root/aops-aes-key.new aops-cobbler:/root/aops-aes-key.new
docker exec aops-cobbler chmod 600 /root/aops-aes-key.new
# 旧 key 不是遗留 key 时追加：
# docker cp /root/aops-old-aes-key aops-cobbler:/root/aops-old-aes-key
# docker exec aops-cobbler chmod 600 /root/aops-old-aes-key

docker exec aops-cobbler python3 -m cobbled.tools.reencrypt_bmc_passwords \
  --new-key-file /root/aops-aes-key.new --dry-run
docker exec aops-cobbler python3 -m cobbled.tools.reencrypt_bmc_passwords \
  --new-key-file /root/aops-aes-key.new
```

旧 key 不是遗留 key 时追加 `--old-key-file /root/aops-old-aes-key`。退出码 `0` 表示全部成功；`1` 表示整体回滚，不要写新 key；`3` 表示已提交部分迁移，必须写入新 key 并启动服务，同时保留旧 key 处理被跳过的主机；`4` 表示 dry-run 会跳过部分主机且未写入数据。

迁移完成后，在宿主机执行第 3 节步骤 5 的写入命令块，把新 key 写入已挂载的 `/etc/aops/aops-cobbler.ini`。只执行步骤 5，不要执行步骤 6 的 `systemctl start aops-cobbler`。步骤 5 使用 `cat >` 覆盖原文件以保持 inode；不要改成 `sed -i` 或 `mv`，否则运行中的容器会继续读到旧 key。

写入并校验成功后，启动容器内服务：

```bash
docker exec aops-cobbler systemctl start aops-cobbler
```

确认服务健康且迁移工具输出中没有 `invalid_host_ids` 后，再删除容器内的临时 key：

```bash
docker exec aops-cobbler rm -f /root/aops-aes-key.new /root/aops-old-aes-key
```

如果仍有 `invalid_host_ids`，保留旧 key 文件，处理相关主机后再次执行迁移。

注意：`docker-compose down` 会停止容器，届时无法使用 `docker exec`；先用 `docker-compose up -d` 启动容器，再停止容器内的 `aops-cobbler` 服务进行迁移。

## 5. 注意事项

- 不要把 key 字面量写入命令行历史或提交到仓库；上面的命令从临时文件或 `read -s` 读取 key，`--old-key` / `--new-key` 参数也应传变量而不是明文。
- 迁移工具必须在服务停止时运行，避免迁移过程中仍有新密码写入。
- `old key` 与 `new key` 不能相同。
- 如果数据库中仍有历史明文密码，工具会自动用新 key 加密。
- 轮转后如果仍有旧密文，BMC 连接会明确返回“AES key may have changed”，不会再拿密文当密码使用。
