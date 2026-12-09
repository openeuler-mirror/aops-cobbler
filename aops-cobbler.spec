Name:		aops-cobbler
Version:	v1.0.0
Release:	1
Summary:	A cobbler manager service used for one click automatic installation of the operating system.
License:	MulanPSL2
URL:		https://atomgit.com/openeuler/%{name}
Source0:	%{name}-%{version}.tar.gz


BuildRequires:  python3-setuptools
Requires:   python3-flask python3-flask-restful python3-gevent python3-cryptography
Requires:   python3-uWSGI python3-werkzeug python3-Flask-APScheduler
Requires:   python3-PyMySQL python3-sqlalchemy python3-concurrent-log-handler
Provides:   aops-cobbler
Conflicts:  aops-manager


%description
A cobbler manager service used for one click automatic installation of the operating system.


%prep
%autosetup -n %{name}-%{version}


# build for aops-cobbler
%py3_build


# install for aops-cobbler
%py3_install
mkdir -p %{buildroot}/opt/aops/
cp -r script %{buildroot}/opt/aops/


%files
%doc README.*
%config(noreplace) %attr(0600,root,root) %{_sysconfdir}/aops/aops-cobbler.ini
%attr(0755,root,root) %{_bindir}/aops-cobbler
%attr(0755,root,root) %{_unitdir}/aops-cobbler.service
%{python3_sitelib}/aops_cobbler*.egg-info
%{python3_sitelib}/cobbled/*
%attr(0755, root, root) /opt/aops/script/*


%post
ini=%{_sysconfdir}/aops/aops-cobbler.ini
if [ -f "${ini}" ]; then
    # 只做权限收紧与缺失提示，绝不自动写入 key：
    # 卸载后重装复用旧数据库、强制重装等场景无法从包脚本判断是否已有加密数据，
    # 静默生成新 key 会让存量 bmc_passwd 全部无法解密。
    has_key=$(awk '
      /^[[:space:]]*\[/ { in_crypto = ($0 ~ /^[[:space:]]*\[crypto\][[:space:]]*$/); next }
      in_crypto && tolower($0) ~ /^[[:space:]]*key[[:space:]]*=.+/ { found=1 }
      END { print found ? 1 : 0 }
    ' "${ini}")
    if [ "${has_key}" -eq 0 ]; then
        echo "[WARN] ${ini} has no [crypto] key; configure an existing key or migrate bmc_passwd with the re-encryption tool before starting." >&2
    fi
    # INI 中含配置密码与 AES key，不允许组/其他用户读取。
    chmod 600 "${ini}" || exit 1
fi


%changelog
