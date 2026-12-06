#!/bin/sh
# Test the geneos_netprobe role WITHOUT a real Netprobe or RHEL:
#  - builds a fake netprobe tarball, installs into tests/out/geneos/ (not /opt)
#  - two instances: 'main' (creates user geneos) and 'tomcat' (existing user tomcat)
#  - TLS + Self-Announcing setup file; service start disabled (no systemd needed)
#  - run 1 (install), run 2 (must report changed=0), then --check on a clean tree
# Needs root (creates users and writes /etc/systemd/system/geneos-netprobe-*.service).
#
#   sudo sh tests/geneos/run.sh
set -eu
HERE=$(cd "$(dirname "$0")" && pwd); REPO=$(cd "$HERE/../.." && pwd)
W="$(cd "$HERE/.." && pwd)/out/geneos"; rm -rf "$W"; mkdir -p "$W/pkg/lib64"
printf '#!/bin/sh\necho "fake netprobe $@"\n' > "$W/pkg/netprobe.linux_64"; chmod +x "$W/pkg/netprobe.linux_64"
echo lib > "$W/pkg/lib64/libfake.so"
tar -C "$W/pkg" -czf "$W/geneos-netprobe-9.9.9.linux-x64.tar.gz" .
id tomcat >/dev/null 2>&1 || useradd -r -s /sbin/nologin tomcat
. /etc/os-release
FAMILY=$(python3 -c "import platform; print('RedHat' if '${ID_LIKE:-$ID}'.find('rhel')>=0 or '$ID'=='rhel' else 'Debian')")
cat > "$W/vars.yml" <<VARS
jgeneos_allowed_os_families: [$FAMILY]
jgeneos_allowed_major_versions: ["${VERSION_ID%%.*}"]
jgeneos_os_packages: []
jgeneos_install_method: tarball
jgeneos_tarball: $W/geneos-netprobe-9.9.9.linux-x64.tar.gz
jgeneos_tarball_dir: $W/opt/itrs/netprobe
jgeneos_state_root: $W/var/lib/geneos/netprobe
jgeneos_config_root: $W/etc/geneos/netprobe
jgeneos_setup_template: $HERE/setup.xml.j2
jgeneos_tls: true
jgeneos_tls_cert: /etc/pki/geneos/np.pem
jgeneos_tls_key: /etc/pki/geneos/np.key
jgeneos_cpu_quota: "50%"
jgeneos_manage_service: false
jgeneos_instances:
  - {name: main, user: geneos, group: geneos, create_user: true, port: 7036}
  - {name: tomcat, user: tomcat, group: tomcat, create_user: false, port: 7037, extra_args: "-listenip 127.0.0.1"}
VARS
export ANSIBLE_ROLES_PATH="$REPO/roles"
run() { ansible-playbook -i localhost, "$HERE/play.yml" -e @"$W/vars.yml" "$@" | tail -3 | grep -E "ok=" ; }
echo "== run 1 (install)";       run
echo "== run 2 (idempotency)";   R2=$(run); echo "$R2"; echo "$R2" | grep -q "changed=0" || { echo "FAIL: not idempotent"; exit 1; }
echo "== permissions";           ls -ld "$W/var/lib/geneos/netprobe" "$W/var/lib/geneos/netprobe/"*
su -s /bin/sh tomcat -c "test -w '$W/var/lib/geneos/netprobe/tomcat'" && echo "tomcat can write its own dir"
su -s /bin/sh tomcat -c "ls '$W/var/lib/geneos/netprobe/main'" >/dev/null 2>&1 && { echo "FAIL: tomcat can read main"; exit 1; } || echo "tomcat cannot read main's dir (expected)"
echo "== unit (tomcat)";         grep -E "^(User|ExecStart|CPUQuota)=" /etc/systemd/system/geneos-netprobe-tomcat.service
rm -rf "$W/opt" "$W/var" "$W/etc" /etc/systemd/system/geneos-netprobe-main.service /etc/systemd/system/geneos-netprobe-tomcat.service
echo "== --check on a clean tree (must not create anything)"; run --check
test ! -e "$W/opt" && test ! -e /etc/systemd/system/geneos-netprobe-main.service && echo "nothing created (expected)"
echo "ALL PASS"
