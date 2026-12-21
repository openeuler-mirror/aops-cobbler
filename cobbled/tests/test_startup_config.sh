#!/bin/bash
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
# Load the parser without running the startup script's final create_config_file call.
eval "$(sed '$d' "$repo_root/aops-cobbler")"
declare -F get_config >/dev/null

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

fixture=$(mktemp)
trap 'rm -f "$fixture"' EXIT

printf '\357\273\277[cobbler_client]\n#ip=commented\nip = 127.0.0.1\nport = 8888\n[uwsgi] # settings\ninvalid line\ndaemonize = /tmp/a=b.log\n[mysql]\nip=10.10.192.213\n' > "$fixture"
[[ $(get_config "$fixture" cobbler_client ip) == 127.0.0.1 ]] || fail "line $LINENO"
[[ $(get_config "$fixture" uwsgi daemonize) == /tmp/a=b.log ]] || fail "line $LINENO"
[[ -z $(get_config "$fixture" uwsgi ip) ]] || fail "line $LINENO"

printf '[cobbler_client]\n[broken section\nport=9999\n' > "$fixture"
[[ -z $(get_config "$fixture" cobbler_client port) ]] || fail "line $LINENO"

work_dir=$(mktemp -d)
trap 'rm -f "$fixture"; rm -rf "$work_dir"' EXIT
SYS_PATH=$work_dir
OUT_PATH=$work_dir/uwsgi
UWSGI_LOG_DIR=$work_dir/log
find() { echo /usr/lib/python3/site-packages/cobbled; }
chown() { :; }
printf '[cobbler_client]\nip=127.0.0.1\nport=8888\n[uwsgi]\nwsgi-file=manage.py\ndaemonize=%s/log/a.log\nharakiri=600\nprocesses=2\ngevent=100\n' \
  "$work_dir" > "$SYS_PATH/aops-cobbler.ini"
output=$(create_config_file)
generated=$OUT_PATH/cobbled.ini
[[ $output == *"processes=2 is ignored"* ]] || fail "line $LINENO"
[[ $(get_config "$generated" uwsgi processes) == 1 ]] || fail "line $LINENO"
[[ $(get_config "$generated" uwsgi master) == true ]] || fail "line $LINENO"
[[ $(get_config "$generated" uwsgi lazy-apps) == true ]] || fail "line $LINENO"
[[ $(get_config "$generated" uwsgi gevent) == 100 ]] || fail "line $LINENO"

echo 'startup INI parser checks passed'
