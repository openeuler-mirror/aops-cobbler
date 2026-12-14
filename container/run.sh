#!/bin/bash
set -o pipefail

LEGACY_AES_KEY="Pvopc-H5pspQVa0kRNzXEo3LntLpICjnRDbGIiHC59g="

generate_aes_key(){
    if command -v python3 >/dev/null 2>&1 && \
            python3 -c 'import cryptography' >/dev/null 2>&1; then
        aes_key=$(python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())') || return 1
    elif command -v openssl >/dev/null 2>&1; then
        aes_key=$(openssl rand -base64 32 | tr '+/' '-_') || return 1
    else
        echo "[ERROR] python3-cryptography or openssl is required to generate the AES key." >&2
        return 1
    fi
    if [ -z "${aes_key}" ]; then
        echo "[ERROR] Generated AES key is empty." >&2
        return 1
    fi
    printf '%s\n' "${aes_key}"
}

validate_fernet_key(){
    local key=$1
    [ -n "${key}" ] || return 1
    if command -v python3 >/dev/null 2>&1; then
        printf '%s' "${key}" | python3 -c '
import base64
import sys

try:
    raw = base64.b64decode(sys.stdin.read().strip().encode("ascii"), altchars=b"-_", validate=True)
except Exception:
    sys.exit(1)
sys.exit(0 if len(raw) == 32 else 1)
'
    elif command -v openssl >/dev/null 2>&1; then
        local decoded_len
        decoded_len=$(printf '%s' "${key}" | tr '_-' '/+' | openssl base64 -d -A 2>/dev/null | wc -c | tr -d ' ')
        [ "${decoded_len}" -eq 32 ]
    else
        echo "[ERROR] python3 or openssl is required to validate the AES key." >&2
        return 1
    fi
}

read_crypto_key(){
    if command -v python3 >/dev/null 2>&1; then
        python3 - "$1" <<'PY'
import configparser
import sys

parser = configparser.RawConfigParser(strict=False)
try:
    parser.read(sys.argv[1])
    if parser.has_section("crypto"):
        print((parser.get("crypto", "key", raw=True) or "").strip())
except (configparser.Error, OSError):
    pass
PY
    else
        awk '
function trim(s){ sub(/^[ \t]+/,"",s); sub(/[ \t]+$/,"",s); return s }
{
    line = trim($0)
    if (line ~ /^\[.*\]$/) {
        section = tolower(line)
        gsub(/[ \t]/, "", section)
        next
    }
    if (section == "[crypto]" && tolower(line) ~ /^key[ \t]*=/) {
        sub(/^[^=]*=[ \t]*/, "", line)
        sub(/[ \t]+$/, "", line)
        print line
        exit
    }
}' "$1"
    fi
}

persist_key_to_ini(){
    local ini=$1
    local key=$2
    local tmp
    local verified=0
    local line
    local ini_dir

    ini_dir=$(dirname "${ini}")
    tmp=$(mktemp "${ini_dir}/.aops-key.XXXXXX") || return 1
    if ! inject_aes_key "${ini}" "${tmp}" "${key}"; then
        rm -f "${tmp}"
        return 1
    fi
    # 写入密钥前先收紧目标文件权限，避免 ini 在原有权限下短暂暴露新 key。
    if ! chmod 600 "${ini}"; then
        rm -f "${tmp}"
        return 1
    fi
    if ! cat "${tmp}" > "${ini}"; then
        rm -f "${tmp}"
        return 1
    fi
    rm -f "${tmp}"
    while IFS= read -r line || [ -n "${line}" ]; do
        if [ "${line}" = "key=${key}" ]; then
            verified=1
            break
        fi
    done < "${ini}"
    [ "${verified}" -eq 1 ]
}

require_crypto_key(){
    local aops_ini=/etc/aops/aops-cobbler.ini
    local existing_key=""

    if [ -f "${aops_ini}" ]; then
        existing_key=$(read_crypto_key "${aops_ini}")
    fi

    # 容器内服务只读取挂载的 INI；AOPS_AES_KEY 仅用于本脚本校验与首次写入 INI。
    if [ -n "${AOPS_AES_KEY:-}" ]; then
        if [ "${AOPS_AES_KEY}" = "${LEGACY_AES_KEY}" ]; then
            echo "[ERROR] AOPS_AES_KEY is the public legacy key; migrate passwords and configure a new key before starting." >&2
            return 1
        fi
        if ! validate_fernet_key "${AOPS_AES_KEY}"; then
            echo "[ERROR] AOPS_AES_KEY is not a valid Fernet key." >&2
            return 1
        fi
        if [ ! -f "${aops_ini}" ]; then
            echo "[ERROR] ${aops_ini} is missing; create it before using AOPS_AES_KEY." >&2
            return 1
        fi
        if [ -n "${existing_key}" ] && [ "${existing_key}" != "${LEGACY_AES_KEY}" ]; then
            # compose 不再向容器注入 key，运行时唯一来源是挂载的 INI；两边不一致
            # 时实际生效 key 不确定，必须拒绝启动，不能只告警放行。
            if [ "${existing_key}" != "${AOPS_AES_KEY}" ]; then
                echo "[ERROR] AOPS_AES_KEY differs from the [crypto] key in ${aops_ini}; the effective key would be ambiguous. Align them before starting." >&2
                return 1
            fi
            return 0
        fi
        if [ "${existing_key}" = "${LEGACY_AES_KEY}" ]; then
            echo "[ERROR] ${aops_ini} still uses the public legacy AES key; re-encrypt existing bmc_passwd and update the INI before starting with AOPS_AES_KEY." >&2
            return 1
        fi
        # INI 缺少 key：写入 env key，保证容器可用。
        if ! persist_key_to_ini "${aops_ini}" "${AOPS_AES_KEY}"; then
            echo "[ERROR] Failed to persist AOPS_AES_KEY into ${aops_ini}." >&2
            return 1
        fi
        echo "[INFO] Persisted AOPS_AES_KEY into ${aops_ini} for the container."
        return 0
    fi
    if [ -n "${existing_key}" ] && [ "${existing_key}" != "${LEGACY_AES_KEY}" ]; then
        if ! validate_fernet_key "${existing_key}"; then
            echo "[ERROR] ${aops_ini} contains an invalid Fernet key; configure a valid key before starting." >&2
            return 1
        fi
        return 0
    fi
    if [ -n "${existing_key}" ]; then
        echo "[ERROR] ${aops_ini} still uses the public legacy AES key; migrate passwords and configure a new key before starting." >&2
        return 1
    fi
    if [ ! -f "${aops_ini}" ]; then
        echo "[ERROR] ${aops_ini} is missing; configure the AES key before starting." >&2
        return 1
    fi
    echo "[ERROR] ${aops_ini} has no non-empty [crypto] key; migrate existing passwords and configure the key before starting." >&2
    return 1
}

inject_aes_key(){
    local source=$1
    local target=$2
    local aes_key=$3

    # 只重写 [crypto] 段内的 key / # key（兼容 KEY=/Key=）；其它段同名选项不动。
    awk -v key="key=${aes_key}" '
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
        if (!wrote) exit 1
      }
    ' "${source}" > "${target}" || return 1

    awk -v expected="key=${aes_key}" '
      /^[[:space:]]*\[/ { in_crypto = ($0 ~ /^[[:space:]]*\[crypto\][[:space:]]*$/); next }
      in_crypto && tolower($0) ~ /^[[:space:]]*key[[:space:]]*=/ {
        count++
        ok = ($0 == expected)
      }
      END { exit !(count == 1 && ok) }
    ' "${target}" || return 1
}

copy_aops_conf(){
    echo "[INFO] Create the /etc/aops/ folder and copy conf to the aops directory."
    mkdir -p /etc/aops/
    aops_ini=/etc/aops/aops-cobbler.ini
    if [ -d "${aops_ini}" ]; then
        echo "[ERROR] ${aops_ini} is a directory, expected a configuration file." >&2
        exit 1
    fi
    if [ -f "${aops_ini}" ]; then
        echo "[WARN] ${aops_ini} already exists; keeping it unchanged."
        existing_key=$(read_crypto_key "${aops_ini}")
        if [ -z "${existing_key}" ]; then
            echo "[WARN] ${aops_ini} has no non-empty [crypto] key; image build can continue, but start-service will refuse until migration and key configuration are complete." >&2
        fi
        if ! chmod 600 "${aops_ini}"; then
            echo "[ERROR] Failed to restrict ${aops_ini} permissions." >&2
            exit 1
        fi
    else
        if [ -n "${AOPS_AES_KEY:-}" ]; then
            # 用 env key 生成 INI，避免构建与运行时出现两把不同的 key。
            if [ "${AOPS_AES_KEY}" = "${LEGACY_AES_KEY}" ]; then
                echo "[ERROR] AOPS_AES_KEY is the public legacy key; configure a new key before building." >&2
                exit 1
            fi
            if ! validate_fernet_key "${AOPS_AES_KEY}"; then
                echo "[ERROR] AOPS_AES_KEY is not a valid Fernet key." >&2
                exit 1
            fi
            aes_key="${AOPS_AES_KEY}"
            echo "[INFO] Use AOPS_AES_KEY for the generated ${aops_ini}."
        else
            if ! aes_key=$(generate_aes_key); then
                echo "[ERROR] Failed to generate the AES key." >&2
                exit 1
            fi
            if ! validate_fernet_key "${aes_key}"; then
                echo "[ERROR] Generated AES key is not a valid Fernet key." >&2
                exit 1
            fi
        fi
        tmp_ini=$(mktemp /etc/aops/.aops-cobbler.ini.XXXXXX) || exit 1
        if ! inject_aes_key ./conf/aops-cobbler.ini "${tmp_ini}" "${aes_key}"; then
            rm -f "${tmp_ini}"
            echo "[ERROR] Failed to write the AES key to the configuration." >&2
            exit 1
        fi
        if ! chmod 600 "${tmp_ini}"; then
            rm -f "${tmp_ini}"
            echo "[ERROR] Failed to restrict configuration permissions." >&2
            exit 1
        fi
        verified_key=0
        while IFS= read -r current_line || [ -n "${current_line}" ]; do
            if [ "${current_line}" = "key=${aes_key}" ]; then
                verified_key=1
                break
            fi
        done < "${tmp_ini}"
        if [ "${verified_key}" -ne 1 ]; then
            rm -f "${tmp_ini}"
            echo "[ERROR] Failed to write the AES key to the configuration." >&2
            exit 1
        fi
        if ! mv "${tmp_ini}" "${aops_ini}"; then
            rm -f "${tmp_ini}"
            echo "[ERROR] Failed to install ${aops_ini}." >&2
            exit 1
        fi
        echo "[INFO] Generated a unique AES key in ${aops_ini}."
    fi

    mkdir -p /etc/cobbler/
    cp ./conf/dhcp.template /etc/cobbler/
    cp ./conf/settings /etc/cobbler/

    mkdir -p /etc/cobbler/boot_loader_conf/
    cp ./conf/pxedefault.template /etc/cobbler/boot_loader_conf/

    mkdir -p /var/lib/cobbler/
    cp ./conf/distro_signatures.json /var/lib/cobbler/
}

prepare_dockerfile_repo(){
    echo "[INFO] Create the repo file for the dockerfile folder."
    cp ./conf/*.repo ./aops-cobbler/
}

docker_build(){
    copy_aops_conf
    prepare_dockerfile_repo
    docker-compose build --no-cache
    rm ./aops-cobbler/*.repo
}

install_docker_compose(){
    docker_compose_installed=`rpm -q docker-compose`
    if [ $? -ne 0 ] ; then
        dnf install docker-compose -y
    else
        echo "docker-compose is already installed."
    fi
    docker_installed=`rpm -q docker`
    if [ $? -ne 0 ] ; then
        dnf install docker -y
    else
        echo "docker is already installed."
    fi
}

main(){
    install_docker_compose
    while :
    do
        echo "===========================Container arrangement==========================="
        echo "1. Build the docker container (build)."
        echo "2. Start the container orchestration service (start-service)."
        echo "3. Stop all container services (stop-service)."
        echo "Enter to exit the operation (Q/q)."
        read -p "Select an operation procedure to continue: " operation
        case $operation in
            "build")
                docker_build
                docker image prune
            ;;
            "start-service")
                if ! require_crypto_key; then
                    echo "[ERROR] AES key validation failed; refusing to start the service." >&2
                    exit 1
                fi
                docker-compose up -d
            ;;
            "stop-service")
                docker-compose down
            ;;
            "Q")
                break
            ;;
            "q")
                break
            ;;
        esac
    done
}

main
