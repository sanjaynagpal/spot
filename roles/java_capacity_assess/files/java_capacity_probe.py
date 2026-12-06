#!/usr/libexec/platform-python
# -*- coding: utf-8 -*-
"""
java_capacity_probe.py - read-only capacity probe for RHEL 8 Java hosts.

Collects host CPU / memory / disk / network figures and, for every running
JVM, heap / GC / metaspace / threads / file descriptors / CPU, then compares
them with thresholds and prints a single JSON document on stdout.

* Read-only: it only reads /proc, /sys and the JVM's hsperfdata file.
  It does not attach to, signal, or pause any JVM (no jcmd/jstat/jmap).
* Runs on RHEL 8 platform-python (3.6) with the standard library only.
* Should run as root (Ansible become) so it can read every JVM's
  /proc/<pid>/environ, fd directory and hsperfdata file.
* Also reports whether Performance Co-Pilot (PCP) is installed, running and
  keeping history (read-only: rpm -q, systemctl is-active/is-enabled, and
  reading PCP config files and archive file names).
"""
from __future__ import print_function

import argparse
import json
import mmap
import os
import pwd
import re
import socket
import struct
import subprocess
import sys
import time

CLK_TCK = os.sysconf("SC_CLK_TCK")
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
MB = 1024.0 * 1024.0

DEFAULT_THRESHOLDS = {
    # host CPU (% of all vCPUs, averaged over the sample window)
    "cpu_util_warn": 70, "cpu_util_crit": 85,
    "load_per_vcpu_warn": 1.0, "load_per_vcpu_crit": 1.5,
    "cpu_steal_warn": 5, "cpu_iowait_warn": 10,
    # host memory
    "mem_available_warn_pct": 20, "mem_available_crit_pct": 10,
    "swap_in_pages_per_sec_warn": 1,
    # sum of JVM max heaps x (1 + non-heap factor), as % of physical RAM
    "jvm_footprint_warn_pct": 80, "jvm_footprint_crit_pct": 95,
    "jvm_nonheap_factor": 0.30,
    # per JVM
    "old_gen_floor_warn_pct": 70, "old_gen_floor_crit_pct": 85,
    "gc_overhead_warn_pct": 5, "gc_overhead_crit_pct": 10,
    "metaspace_warn_pct": 85,
    "fd_usage_warn_pct": 70, "fd_usage_crit_pct": 90,
    "fd_soft_limit_min": 8192,
    "jvm_cpu_cores_warn_pct": 80,   # one JVM using > X% of all vCPUs
    "jvm_swap_warn_mb": 1,
    # disk
    "disk_used_warn_pct": 80, "disk_used_crit_pct": 90,
    "inode_used_warn_pct": 80, "inode_used_crit_pct": 90,
    # network
    "nic_util_warn_pct": 60, "nic_util_crit_pct": 80,
    "tcp_retrans_warn_pct": 1, "tcp_retrans_crit_pct": 3,
    "conntrack_warn_pct": 70, "conntrack_crit_pct": 90,
    # PCP collection readiness
    "pcp_history_min_days": 30,      # history needed before sizing decisions
    "pcp_interval_max_s": 15,        # coarser logging can miss trading peaks
    "pcp_recording_max_age_h": 2,    # newest archive older than this = not recording
}

LOCAL_FS = {"xfs", "ext4", "ext3", "ext2", "btrfs", "vfat"}


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def read(path, default=None):
    try:
        with open(path, "r") as fh:
            return fh.read()
    except (IOError, OSError):
        return default


def read_bytes(path, default=None):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except (IOError, OSError):
        return default


def pct(part, whole):
    if not whole:
        return None
    return round(100.0 * part / whole, 1)


def rnd(value, digits=1):
    return None if value is None else round(value, digits)


def parse_size(text):
    """Parse a JVM size such as 4g, 512m, 1024k, 1073741824 -> bytes."""
    m = re.match(r"^(\d+)([kKmMgGtT]?)$", text or "")
    if not m:
        return None
    mult = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4}
    return int(m.group(1)) * mult[m.group(2).lower()]


# --------------------------------------------------------------------------
# host counters
# --------------------------------------------------------------------------
def cpu_times():
    line = (read("/proc/stat") or "cpu 0").splitlines()[0].split()
    names = ["user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal"]
    vals = [int(v) for v in line[1:9]] + [0] * 8
    return dict(zip(names, vals))


def meminfo():
    out = {}
    for line in (read("/proc/meminfo") or "").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            out[parts[0].rstrip(":")] = int(parts[1]) * 1024
    return out


def vmstat_counters():
    out = {}
    for line in (read("/proc/vmstat") or "").splitlines():
        k, _, v = line.partition(" ")
        if k in ("pswpin", "pswpout"):
            out[k] = int(v)
    return out


def tcp_counters():
    lines = [l.split() for l in (read("/proc/net/snmp") or "").splitlines()
             if l.startswith("Tcp:")]
    if len(lines) < 2:
        return {}
    return dict(zip(lines[0][1:], [int(v) for v in lines[1][1:]]))


def netdev_counters():
    out = {}
    for line in (read("/proc/net/dev") or "").splitlines()[2:]:
        name, _, data = line.partition(":")
        name = name.strip()
        if name == "lo" or not data:
            continue
        f = [int(x) for x in data.split()]
        out[name] = {"rx_bytes": f[0], "rx_errs": f[2], "rx_drop": f[3],
                     "tx_bytes": f[8], "tx_errs": f[10], "tx_drop": f[11]}
    return out


def os_name():
    m = re.search(r'PRETTY_NAME="([^"]+)"', read("/etc/os-release") or "")
    return m.group(1) if m else None


def nic_speed_mbps(name):
    val = read("/sys/class/net/%s/speed" % name)
    try:
        speed = int(val.strip())
        return speed if speed > 0 else None
    except (ValueError, AttributeError):
        return None


def disks():
    seen, out = set(), []
    for line in (read("/proc/mounts") or "").splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[2] not in LOCAL_FS:
            continue
        dev, mnt = parts[0], parts[1].replace("\\040", " ")
        if dev in seen:
            continue
        seen.add(dev)
        try:
            st = os.statvfs(mnt)
        except OSError:
            continue
        size = st.f_blocks * st.f_frsize
        if size == 0:
            continue
        avail = st.f_bavail * st.f_frsize
        used = size - st.f_bfree * st.f_frsize
        out.append({
            "mount": mnt, "device": dev, "fstype": parts[2],
            "size_gb": rnd(size / MB / 1024, 2),
            "avail_gb": rnd(avail / MB / 1024, 2),
            "used_pct": pct(used, used + avail),
            "inode_used_pct": pct(st.f_files - st.f_ffree, st.f_files) if st.f_files else None,
        })
    return out


def free_bytes_for(path):
    """Free space for the filesystem holding path (walks up to an existing dir)."""
    p = path
    while p and not os.path.exists(p):
        p = os.path.dirname(p.rstrip("/")) or "/"
        if p == "/":
            break
    try:
        st = os.statvfs(p or "/")
        return st.f_bavail * st.f_frsize
    except OSError:
        return None


# --------------------------------------------------------------------------
# hsperfdata parser (the same shared-memory counters jstat reads)
# --------------------------------------------------------------------------
def read_hsperfdata(path):
    raw = read_bytes(path)
    if not raw or len(raw) < 32:
        return None
    if struct.unpack(">I", raw[0:4])[0] != 0xCAFEC0C0:
        return None
    endian = "<" if raw[4] == 1 or raw[4:5] == b"\x01" else ">"
    entry_offset, num_entries = struct.unpack(endian + "ii", raw[24:32])
    out, off = {}, entry_offset
    for _ in range(num_entries):
        if off + 20 > len(raw):
            break
        (entry_len, name_off, vec_len) = struct.unpack(endian + "iii", raw[off:off + 12])
        data_type = raw[off + 12:off + 13]
        data_off = struct.unpack(endian + "i", raw[off + 16:off + 20])[0]
        if entry_len <= 0:
            break
        name_start = off + name_off
        name_end = raw.index(b"\x00", name_start)
        name = raw[name_start:name_end].decode("ascii", "replace")
        dstart = off + data_off
        if data_type == b"J" and vec_len == 0:
            out[name] = struct.unpack(endian + "q", raw[dstart:dstart + 8])[0]
        elif data_type == b"B" and vec_len > 0:
            out[name] = raw[dstart:dstart + vec_len].split(b"\x00", 1)[0].decode("utf-8", "replace")
        off += entry_len
    return out


def perf_snapshot(perf):
    """Extract the GC / heap figures we need from a hsperfdata dict."""
    if not perf:
        return None
    freq = perf.get("sun.os.hrt.frequency") or 1
    collectors, gc_ticks = [], 0
    i = 0
    while "sun.gc.collector.%d.time" % i in perf:
        t = perf["sun.gc.collector.%d.time" % i]
        gc_ticks += t
        collectors.append({
            "name": perf.get("sun.gc.collector.%d.name" % i, "collector%d" % i),
            "invocations": perf.get("sun.gc.collector.%d.invocations" % i, 0),
            "time_s": round(float(t) / freq, 2),
        })
        i += 1

    def gen_sum(gen, field):
        total, s = 0, 0
        while "sun.gc.generation.%d.space.%d.%s" % (gen, s, field) in perf:
            total += perf["sun.gc.generation.%d.space.%d.%s" % (gen, s, field)]
            s += 1
        return total

    return {
        "uptime_s": float(perf.get("sun.os.hrt.ticks", 0)) / freq,
        "gc_time_s": float(gc_ticks) / freq,
        "collectors": collectors,
        "young_used": gen_sum(0, "used"),
        "young_max": perf.get("sun.gc.generation.0.maxCapacity"),
        "old_used": gen_sum(1, "used"),
        "old_capacity": gen_sum(1, "capacity"),
        "old_max": perf.get("sun.gc.generation.1.maxCapacity"),
        "meta_used": perf.get("sun.gc.metaspace.used"),
        "meta_max": perf.get("sun.gc.metaspace.maxCapacity"),
        "policy": perf.get("sun.gc.policy.name"),
        "java_version": perf.get("java.property.java.version"),
        "java_command": perf.get("sun.rt.javaCommand"),
    }


# --------------------------------------------------------------------------
# JVM discovery
# --------------------------------------------------------------------------
def proc_status(pid):
    out = {}
    for line in (read("/proc/%d/status" % pid) or "").splitlines():
        k, _, v = line.partition(":")
        out[k] = v.strip()
    return out


def proc_cpu_ticks(pid):
    stat = read("/proc/%d/stat" % pid)
    if not stat:
        return None
    fields = stat[stat.rindex(")") + 2:].split()
    return int(fields[11]) + int(fields[12])  # utime + stime


def fd_limit(pid):
    for line in (read("/proc/%d/limits" % pid) or "").splitlines():
        if line.startswith("Max open files"):
            soft = line.split()[3]
            return None if soft == "unlimited" else int(soft)
    return None


def systemd_unit(pid):
    for line in (read("/proc/%d/cgroup" % pid) or "").splitlines():
        m = re.search(r"/([^/]+\.service)", line)
        if m:
            return m.group(1)
    return None


def parse_flags(args):
    f = {"xmx": None, "xms": None, "max_ram_pct": None, "heap_dump_on_oom": False,
         "heap_dump_path": None, "gc_logging": False, "gc": None,
         "max_metaspace": None, "exit_on_oom": False}
    for a in args:
        if a.startswith("-Xmx"):
            f["xmx"] = parse_size(a[4:])
        elif a.startswith("-Xms"):
            f["xms"] = parse_size(a[4:])
        elif a.startswith("-XX:MaxRAMPercentage="):
            f["max_ram_pct"] = float(a.split("=", 1)[1])
        elif a.startswith("-XX:MaxHeapSize="):
            f["xmx"] = parse_size(a.split("=", 1)[1])
        elif a == "-XX:+HeapDumpOnOutOfMemoryError":
            f["heap_dump_on_oom"] = True
        elif a.startswith("-XX:HeapDumpPath="):
            f["heap_dump_path"] = a.split("=", 1)[1]
        elif a.startswith("-Xlog:gc") or a.startswith("-Xloggc") or a == "-verbose:gc" \
                or a == "-XX:+PrintGCDetails":
            f["gc_logging"] = True
        elif a in ("-XX:+ExitOnOutOfMemoryError", "-XX:+CrashOnOutOfMemoryError"):
            f["exit_on_oom"] = True
        elif a.startswith("-XX:MaxMetaspaceSize="):
            f["max_metaspace"] = parse_size(a.split("=", 1)[1])
        else:
            m = re.match(r"^-XX:\+Use(\w+)GC$", a)
            if m:
                f["gc"] = m.group(1)
    return f


def jvm_label(cmd, unit):
    if unit:
        return unit
    for i, a in enumerate(cmd):
        if a == "-jar" and i + 1 < len(cmd):
            return os.path.basename(cmd[i + 1])
    # first non-option arg after java that isn't an option value
    skip = False
    for a in cmd[1:]:
        if skip:
            skip = False
            continue
        if a in ("-cp", "-classpath", "--class-path", "-p", "--module-path"):
            skip = True
            continue
        if not a.startswith("-"):
            return a
    return "java"


def find_jvms():
    jvms = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            exe = os.readlink("/proc/%d/exe" % pid)
        except OSError:
            continue
        if os.path.basename(exe.replace(" (deleted)", "")) != "java":
            continue
        cmd = [a.decode("utf-8", "replace") for a in
               (read_bytes("/proc/%d/cmdline" % pid) or b"").split(b"\x00") if a]
        env = {}
        for kv in (read_bytes("/proc/%d/environ" % pid) or b"").split(b"\x00"):
            k, _, v = kv.decode("utf-8", "replace").partition("=")
            if k in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS"):
                env[k] = v
        extra = " ".join(env.values()).split()
        status = proc_status(pid)
        uid = int(status.get("Uid", "0").split()[0])
        try:
            user = pwd.getpwuid(uid).pw_name
        except KeyError:
            user = str(uid)
        unit = systemd_unit(pid)
        perf_path = "/proc/%d/root/tmp/hsperfdata_%s/%s" % (pid, user, status.get("NSpid", str(pid)).split()[-1])
        jvms.append({
            "pid": pid, "user": user, "exe": exe, "unit": unit,
            "label": jvm_label(cmd, unit), "cmd": cmd,
            "flags": parse_flags(extra + cmd), "perf_path": perf_path,
        })
    return jvms


# --------------------------------------------------------------------------
# PCP (Performance Co-Pilot) collection readiness - read-only
# --------------------------------------------------------------------------
PCP_LOG_ROOT = "/var/log/pcp/pmlogger"
PCP_LOGGER_CONFIG = "/var/lib/pcp/config/pmlogger/config.default"
PCP_PMCD_CONF = "/etc/pcp/pmcd/pmcd.conf"
PCP_CONTROL_FILES = ["/etc/pcp/pmlogger/control"]
PCP_CONTROL_DIR = "/etc/pcp/pmlogger/control.d"
PCP_SYSCONFIG = "/etc/sysconfig/pmlogger"
PCP_BCC_CONF = "/var/lib/pcp/pmdas/bcc/bcc.conf"
PCP_PACKAGES = ["pcp", "pcp-zeroconf", "pcp-system-tools", "pcp-pmda-bcc", "bcc-tools"]
PCP_SERVICES = ["pmcd", "pmlogger", "pmie", "pmproxy"]

_UNIT_SECONDS = {"msec": 0.001, "millisecond": 0.001, "milliseconds": 0.001,
                 "ms": 0.001, "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
                 "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
                 "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600}


def run_cmd(cmd, timeout=10):
    """Run a read-only command; returns (rc, stdout) or (None, '') if unavailable."""
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, timeout=timeout)
        return p.returncode, p.stdout
    except (OSError, subprocess.SubprocessError):
        return None, ""


def to_seconds(num, unit):
    try:
        return float(num) * _UNIT_SECONDS.get((unit or "s").lower(), 1)
    except ValueError:
        return None


def rpm_installed(names):
    """Return {name: version-release} for installed packages, or None if rpm is unavailable."""
    rc, out = run_cmd(["rpm", "-q", "--qf", "%{NAME} %{VERSION}-%{RELEASE}\\n"] + names)
    if rc is None:
        return None
    found = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in names:
            found[parts[0]] = parts[1]
    return found


def systemd_states(units, verb):
    rc, out = run_cmd(["systemctl", verb] + units)
    if rc is None:
        return None
    lines = out.splitlines()
    return dict(zip(units, lines + ["unknown"] * (len(units) - len(lines))))


def uncommented(text):
    return "\n".join(l for l in (text or "").splitlines() if not l.lstrip().startswith("#"))


def pmlogger_intervals():
    """Explicit 'every N unit' clauses in the pmlogger config, plus the default interval."""
    cfg = uncommented(read(PCP_LOGGER_CONFIG))
    explicit = [to_seconds(n, u) for n, u in re.findall(
        r"every\s+(\d+(?:\.\d+)?)\s*([A-Za-z]+)?", cfg)]
    explicit = [x for x in explicit if x]
    default = None
    control = "\n".join(uncommented(read(f)) for f in PCP_CONTROL_FILES)
    try:
        for name in sorted(os.listdir(PCP_CONTROL_DIR)):
            control += "\n" + uncommented(read(os.path.join(PCP_CONTROL_DIR, name)))
    except OSError:
        pass
    m = re.search(r"-t\s*(\d+(?:\.\d+)?)\s*([A-Za-z]+)?", control)
    if m:
        default = to_seconds(m.group(1), m.group(2))
    if default is None:
        m = re.search(r"^\s*PMLOGGER_INTERVAL\s*=\s*\"?(\d+(?:\.\d+)?)\s*([A-Za-z]+)?",
                      read(PCP_SYSCONFIG) or "", re.M)
        if m:
            default = to_seconds(m.group(1), m.group(2))
    if default is None:
        default = 60.0   # pmlogger's built-in default
    uses_default = bool(re.search(r"\bon\s+default\b", cfg)) or not explicit
    effective = explicit + ([default] if uses_default else [])
    per_process = bool(re.search(r"\b(hot)?proc\.", cfg))
    return {
        "config_found": bool(cfg),
        "interval_min_s": rnd(min(effective), 1) if (cfg and effective) else None,
        "interval_default_s": rnd(default, 1),
        "logs_per_process": per_process if cfg else None,
    }


def pcp_archives():
    """Summarise local pmlogger archives by date encoded in the file names."""
    dirs = []
    try:
        names = sorted(os.listdir(PCP_LOG_ROOT))
    except OSError:
        return dirs
    now = time.time()
    for name in names:
        path = os.path.join(PCP_LOG_ROOT, name)
        if not os.path.isdir(path):
            continue
        days, size, newest = set(), 0, 0
        for fn in os.listdir(path):
            m = re.match(r"^(\d{8})\.", fn)
            if not m:
                continue
            days.add(m.group(1))
            try:
                st = os.stat(os.path.join(path, fn))
            except OSError:
                continue
            size += st.st_size
            newest = max(newest, st.st_mtime)
        if not days:
            continue
        d = sorted(days)
        dirs.append({
            "dir": name, "days": len(d),
            "oldest": "%s-%s-%s" % (d[0][:4], d[0][4:6], d[0][6:]),
            "newest": "%s-%s-%s" % (d[-1][:4], d[-1][4:6], d[-1][6:]),
            "size_mb": rnd(size / MB, 1),
            "newest_age_h": rnd((now - newest) / 3600.0, 1) if newest else None,
        })
    return dirs


def pcp_status(th):
    kernel = os.uname()[2]
    pkgs = rpm_installed(PCP_PACKAGES)
    active = systemd_states(PCP_SERVICES, "is-active")
    enabled = systemd_states(PCP_SERVICES, "is-enabled")
    pmdas = [l.split()[0] for l in uncommented(read(PCP_PMCD_CONF)).splitlines() if l.strip()]
    pmdas = [p for p in pmdas if not p.startswith("[")]
    bcc_modules = None
    m = re.search(r"^\s*modules\s*=\s*(.+)$", uncommented(read(PCP_BCC_CONF)), re.M)
    if m:
        bcc_modules = [x.strip() for x in m.group(1).split(",") if x.strip()]
    archives = pcp_archives()
    # The local host's archive directory is the one written most recently
    local = min(archives, key=lambda a: a["newest_age_h"] if a["newest_age_h"] is not None else 1e9) \
        if archives else None
    rc, _ = run_cmd(["rpm", "-q", "kernel-devel-%s" % kernel])
    kernel_devel = None if rc is None else (rc == 0)
    headers_dir = os.path.isdir("/lib/modules/%s/build" % kernel)

    installed = bool(pkgs and "pcp" in pkgs) or (pkgs is None and os.path.exists(PCP_PMCD_CONF))
    recording = bool(active and active.get("pmlogger") == "active" and local and
                     local["newest_age_h"] is not None and
                     local["newest_age_h"] <= th["pcp_recording_max_age_h"])
    status = "recording" if recording else ("installed-not-recording" if installed else "absent")

    out = {
        "status": status,
        "packages": pkgs,                 # None = rpm not available on this host
        "services_active": active,        # None = systemctl not available
        "services_enabled": enabled,
        "pmdas": pmdas,
        "bcc_pmda": "bcc" in pmdas,
        "bcc_modules": bcc_modules,
        "kernel": kernel,
        "kernel_devel_matching": kernel_devel,
        "kernel_build_dir": headers_dir,
        "archives": archives,
        "history_days": local["days"] if local else 0,
        "history_oldest": local["oldest"] if local else None,
        "archive_mb": rnd(sum(a["size_mb"] or 0 for a in archives), 1),
    }
    out.update(pmlogger_intervals())
    return out


# --------------------------------------------------------------------------
# main collection
# --------------------------------------------------------------------------
def collect(sample_seconds, samples, th=None):
    jvms = find_jvms()
    cpu0, vm0, tcp0, net0 = cpu_times(), vmstat_counters(), tcp_counters(), netdev_counters()
    t0 = time.time()
    for j in jvms:
        j["cpu0"] = proc_cpu_ticks(j["pid"])
        j["perf_samples"] = []

    interval = float(sample_seconds) / max(samples, 1)
    for _ in range(max(samples, 1)):
        for j in jvms:
            snap = perf_snapshot(read_hsperfdata(j["perf_path"]))
            if snap:
                j["perf_samples"].append(snap)
        time.sleep(interval)

    t1 = time.time()
    window = t1 - t0
    cpu1, vm1, tcp1, net1 = cpu_times(), vmstat_counters(), tcp_counters(), netdev_counters()
    for j in jvms:
        j["cpu1"] = proc_cpu_ticks(j["pid"])
        last = perf_snapshot(read_hsperfdata(j["perf_path"]))
        if last:
            j["perf_samples"].append(last)

    # ---- host ----
    d = dict((k, cpu1[k] - cpu0[k]) for k in cpu0)
    total = float(sum(d.values())) or 1.0
    mem = meminfo()
    vcpus = os.cpu_count() or 1
    load = [float(x) for x in (read("/proc/loadavg") or "0 0 0").split()[:3]]
    swap_in_rate = (vm1.get("pswpin", 0) - vm0.get("pswpin", 0)) / window
    swap_out_rate = (vm1.get("pswpout", 0) - vm0.get("pswpout", 0)) / window
    out_segs = tcp1.get("OutSegs", 0) - tcp0.get("OutSegs", 0)
    retrans = tcp1.get("RetransSegs", 0) - tcp0.get("RetransSegs", 0)

    nics = []
    for name, c1 in sorted(net1.items()):
        c0 = net0.get(name)
        if not c0:
            continue
        speed = nic_speed_mbps(name)
        rx_mbps = (c1["rx_bytes"] - c0["rx_bytes"]) * 8 / window / 1e6
        tx_mbps = (c1["tx_bytes"] - c0["tx_bytes"]) * 8 / window / 1e6
        nics.append({
            "name": name, "speed_mbps": speed,
            "rx_mbps": rnd(rx_mbps, 2), "tx_mbps": rnd(tx_mbps, 2),
            "util_pct": pct(max(rx_mbps, tx_mbps), speed) if speed else None,
            "errors_in_window": sum(c1[k] - c0[k] for k in ("rx_errs", "tx_errs")),
            "drops_in_window": sum(c1[k] - c0[k] for k in ("rx_drop", "tx_drop")),
            "errors_total": c1["rx_errs"] + c1["tx_errs"],
            "drops_total": c1["rx_drop"] + c1["tx_drop"],
        })

    ct_count = read("/proc/sys/net/netfilter/nf_conntrack_count")
    ct_max = read("/proc/sys/net/netfilter/nf_conntrack_max")
    thp = re.search(r"\[(\w+)\]", read("/sys/kernel/mm/transparent_hugepage/enabled") or "")

    host = {
        "hostname": socket.getfqdn(),
        "os": os_name(),
        "kernel": os.uname()[2],
        "vcpus": vcpus,
        "sample_seconds": rnd(window),
        "cpu_util_pct": rnd(100.0 * (total - d["idle"] - d["iowait"]) / total),
        "cpu_iowait_pct": rnd(100.0 * d["iowait"] / total),
        "cpu_steal_pct": rnd(100.0 * d["steal"] / total),
        "load_avg": load,
        "load_per_vcpu": rnd(load[0] / vcpus, 2),
        "mem_total_gb": rnd(mem.get("MemTotal", 0) / MB / 1024, 2),
        "mem_available_gb": rnd(mem.get("MemAvailable", 0) / MB / 1024, 2),
        "mem_available_pct": pct(mem.get("MemAvailable", 0), mem.get("MemTotal", 0)),
        "swap_total_gb": rnd(mem.get("SwapTotal", 0) / MB / 1024, 2),
        "swap_used_gb": rnd((mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) / MB / 1024, 2),
        "swap_in_pages_per_sec": rnd(swap_in_rate, 2),
        "swap_out_pages_per_sec": rnd(swap_out_rate, 2),
        "swappiness": (read("/proc/sys/vm/swappiness") or "").strip() or None,
        "thp": thp.group(1) if thp else None,
        "tuned_profile": (read("/etc/tuned/active_profile") or "").strip() or None,
        "tcp_retrans_pct": pct(retrans, out_segs) if out_segs > 100 else 0.0,
        "conntrack_count": int(ct_count) if ct_count else None,
        "conntrack_max": int(ct_max) if ct_max else None,
        "nics": nics,
        "disks": disks(),
        "pcp": pcp_status(th or DEFAULT_THRESHOLDS),
    }

    # ---- JVMs ----
    jvm_out = []
    for j in jvms:
        st = proc_status(j["pid"])
        f = j["flags"]
        rss = int(st.get("VmRSS", "0 kB").split()[0]) * 1024
        swap = int(st.get("VmSwap", "0 kB").split()[0]) * 1024
        threads = int(st.get("Threads", "0"))
        try:
            fds = len(os.listdir("/proc/%d/fd" % j["pid"]))
        except OSError:
            fds = None
        limit = fd_limit(j["pid"])
        cpu_ticks = (j["cpu1"] - j["cpu0"]) if (j["cpu0"] is not None and j["cpu1"] is not None) else None
        cpu_cores = (cpu_ticks / float(CLK_TCK) / window) if cpu_ticks is not None else None

        rec = {
            "pid": j["pid"], "label": j["label"], "unit": j["unit"], "user": j["user"],
            "java_home": os.path.dirname(os.path.dirname(j["exe"])),
            "rss_mb": rnd(rss / MB, 0), "swap_mb": rnd(swap / MB, 1),
            "threads": threads, "fds": fds, "fd_limit": limit,
            "fd_usage_pct": pct(fds, limit) if (fds is not None and limit) else None,
            "cpu_cores_used": rnd(cpu_cores, 2),
            "cpu_pct_of_host": rnd(100.0 * cpu_cores / vcpus, 1) if cpu_cores is not None else None,
            "flags": {
                "xmx_mb": rnd(f["xmx"] / MB, 0) if f["xmx"] else None,
                "xms_mb": rnd(f["xms"] / MB, 0) if f["xms"] else None,
                "max_ram_pct": f["max_ram_pct"], "gc": f["gc"],
                "gc_logging": f["gc_logging"], "heap_dump_on_oom": f["heap_dump_on_oom"],
                "heap_dump_path": f["heap_dump_path"], "exit_on_oom": f["exit_on_oom"],
            },
            "perfdata": bool(j["perf_samples"]),
        }

        if j["perf_samples"]:
            s0, s1 = j["perf_samples"][0], j["perf_samples"][-1]
            ymax, omax = s1["young_max"] or 0, s1["old_max"] or 0
            if f["xmx"]:
                heap_max = f["xmx"]
            elif s1["policy"] == "GarbageFirst" or ymax == omax:
                # G1 (and single-pool collectors) report the whole heap as both generations' max
                heap_max = max(ymax, omax)
            else:
                heap_max = ymax + omax
            old_floor = min(s["old_used"] for s in j["perf_samples"])
            gc_window = s1["gc_time_s"] - s0["gc_time_s"]
            up_window = s1["uptime_s"] - s0["uptime_s"]
            rec.update({
                "java_version": s1["java_version"],
                "uptime_h": rnd(s1["uptime_s"] / 3600.0, 1),
                "heap_max_mb": rnd(heap_max / MB, 0) if heap_max else None,
                "heap_used_mb": rnd((s1["young_used"] + s1["old_used"]) / MB, 0),
                "old_used_mb": rnd(s1["old_used"] / MB, 0),
                "old_max_mb": rnd(s1["old_max"] / MB, 0) if s1["old_max"] else None,
                "old_floor_pct": pct(old_floor, s1["old_max"]) if s1["old_max"] else None,
                "gc_overhead_lifetime_pct": pct(s1["gc_time_s"], s1["uptime_s"]),
                "gc_overhead_window_pct": pct(gc_window, up_window) if up_window > 0 else None,
                "collectors": s1["collectors"],
                "collector_invocations_in_window": dict(
                    (c1["name"], c1["invocations"] - c0["invocations"])
                    for c0, c1 in zip(s0["collectors"], s1["collectors"])),
                "gc_policy": s1["policy"],
                "metaspace_used_mb": rnd((s1["meta_used"] or 0) / MB, 1),
                "metaspace_max_mb": rnd(f["max_metaspace"] / MB, 0) if f["max_metaspace"] else None,
                "metaspace_pct": pct(s1["meta_used"] or 0, f["max_metaspace"]) if f["max_metaspace"] else None,
            })
            if f["heap_dump_on_oom"]:
                dump_dir = f["heap_dump_path"] or "/proc/%d/cwd" % j["pid"]
                if f["heap_dump_path"] and f["heap_dump_path"].endswith(".hprof"):
                    dump_dir = os.path.dirname(f["heap_dump_path"])
                free = free_bytes_for(dump_dir)
                rec["heap_dump_dir_free_mb"] = rnd(free / MB, 0) if free is not None else None
        jvm_out.append(rec)

    return host, jvm_out


# --------------------------------------------------------------------------
# findings
# --------------------------------------------------------------------------
def evaluate(host, jvms, th):
    findings = []

    def add(sev, scope, check, value, detail, rec):
        findings.append({"severity": sev, "scope": scope, "check": check,
                         "value": value, "detail": detail, "recommendation": rec})

    def level(value, warn, crit, higher_is_bad=True):
        if value is None:
            return None
        if higher_is_bad:
            return "CRITICAL" if value >= crit else ("WARNING" if value >= warn else None)
        return "CRITICAL" if value <= crit else ("WARNING" if value <= warn else None)

    H = "host"
    sev = level(host["cpu_util_pct"], th["cpu_util_warn"], th["cpu_util_crit"])
    if sev:
        add(sev, H, "CPU utilisation", "%s%%" % host["cpu_util_pct"],
            "Average over %ss sample across %d vCPUs" % (host["sample_seconds"], host["vcpus"]),
            "Confirm with PCP/sar history at peak. If sustained, add vCPUs or scale out the service behind the F5; check the hot JVMs below for GC-driven CPU.")
    sev = level(host["load_per_vcpu"], th["load_per_vcpu_warn"], th["load_per_vcpu_crit"])
    if sev:
        add(sev, H, "Run queue (load/vCPU)", host["load_per_vcpu"],
            "1-min load %s on %d vCPUs" % (host["load_avg"][0], host["vcpus"]),
            "Threads are waiting for CPU (or blocked on IO). Add vCPUs, reduce thread pools, or spread the workload.")
    if host["cpu_steal_pct"] is not None and host["cpu_steal_pct"] >= th["cpu_steal_warn"]:
        add("WARNING", H, "CPU steal", "%s%%" % host["cpu_steal_pct"], "Hypervisor is not giving this VM its CPU",
            "Raise with the virtualisation team: host is over-committed. Consider CPU reservations for latency-sensitive Java services.")
    if host["cpu_iowait_pct"] is not None and host["cpu_iowait_pct"] >= th["cpu_iowait_warn"]:
        add("WARNING", H, "CPU iowait", "%s%%" % host["cpu_iowait_pct"], "CPU idle waiting on disk",
            "Check iostat -x for the busy device; move logs/GC logs/heap dumps to separate volumes or faster storage.")

    sev = level(host["mem_available_pct"], th["mem_available_warn_pct"], th["mem_available_crit_pct"], False)
    if sev:
        add(sev, H, "Available memory", "%s%% (%s GB)" % (host["mem_available_pct"], host["mem_available_gb"]),
            "MemAvailable vs MemTotal %s GB" % host["mem_total_gb"],
            "Add RAM or reduce JVM heap sizes / co-located services. JVM hosts must keep headroom for non-heap memory and page cache.")
    if host["swap_in_pages_per_sec"] and host["swap_in_pages_per_sec"] >= th["swap_in_pages_per_sec_warn"]:
        add("CRITICAL", H, "Active swapping", "%s pages/s in" % host["swap_in_pages_per_sec"],
            "Pages are being swapped back in during the sample",
            "Memory is over-committed. Swapped JVM heap turns GC into multi-second pauses. Reduce heap totals or add RAM.")

    # JVM footprint vs RAM
    total_heap = sum((j.get("heap_max_mb") or (j["flags"]["xmx_mb"] or 0)) for j in jvms)
    if jvms and host["mem_total_gb"]:
        projected = total_heap * (1 + th["jvm_nonheap_factor"])
        ratio = pct(projected, host["mem_total_gb"] * 1024)
        host["jvm_projected_footprint_mb"] = rnd(projected, 0)
        host["jvm_projected_footprint_pct"] = ratio
        sev = level(ratio, th["jvm_footprint_warn_pct"], th["jvm_footprint_crit_pct"])
        if sev:
            add(sev, H, "JVM memory commitment", "%s%% of RAM" % ratio,
                "Sum of max heaps %d MB x %.2f (non-heap allowance) = %d MB of %s GB RAM"
                % (total_heap, 1 + th["jvm_nonheap_factor"], projected, host["mem_total_gb"]),
                "If every JVM grows to -Xmx the host will swap or OOM-kill. Add RAM, lower -Xmx where old-gen floor is low, or move a JVM to another host.")

    if host["thp"] == "always":
        add("INFO", H, "Transparent Huge Pages", "always", "RHEL 8 default",
            "Set THP to madvise (java_host_tuning.yml) to avoid latency spikes and memory bloat in JVMs.")
    if host["tuned_profile"] in ("virtual-guest", "balanced", "powersave", None):
        add("INFO", H, "tuned profile", host["tuned_profile"] or "none",
            "Generic profile", "Apply the java-server tuned profile (throughput-performance based) via java_host_tuning.yml.")

    for dsk in host["disks"]:
        sev = level(dsk["used_pct"], th["disk_used_warn_pct"], th["disk_used_crit_pct"])
        if sev:
            add(sev, H, "Disk space %s" % dsk["mount"], "%s%% used" % dsk["used_pct"],
                "%s GB free of %s GB (%s)" % (dsk["avail_gb"], dsk["size_gb"], dsk["fstype"]),
                "Clean/rotate logs, GC logs and old heap dumps; then grow the LV online with lvextend -r (XFS cannot shrink, so grow in modest steps).")
        sev = level(dsk["inode_used_pct"], th["inode_used_warn_pct"], th["inode_used_crit_pct"])
        if sev:
            add(sev, H, "Inodes %s" % dsk["mount"], "%s%% used" % dsk["inode_used_pct"], "",
                "Find directories with many small files (tmp, session or cache dirs) and purge them.")

    for nic in host["nics"]:
        sev = level(nic["util_pct"], th["nic_util_warn_pct"], th["nic_util_crit_pct"])
        if sev:
            add(sev, H, "NIC %s throughput" % nic["name"], "%s%%" % nic["util_pct"],
                "rx %s / tx %s Mbit/s on %s Mbit/s link" % (nic["rx_mbps"], nic["tx_mbps"], nic["speed_mbps"]),
                "Upgrade link speed, bond NICs, or reduce payload sizes / message rates.")
        if nic["errors_in_window"] or nic["drops_in_window"]:
            add("WARNING", H, "NIC %s errors/drops" % nic["name"],
                "%d err / %d drop" % (nic["errors_in_window"], nic["drops_in_window"]), "Increasing during sample",
                "Check ethtool -S %s for ring buffer overruns; increase ring size (ethtool -G) or investigate the link." % nic["name"])
    sev = level(host["tcp_retrans_pct"], th["tcp_retrans_warn_pct"], th["tcp_retrans_crit_pct"])
    if sev:
        add(sev, H, "TCP retransmits", "%s%%" % host["tcp_retrans_pct"], "Retransmitted / sent segments during sample",
            "Network congestion or loss between this host and peers. Check NIC drops, switch ports and the F5.")
    if host["conntrack_count"] is not None and host["conntrack_max"]:
        cp = pct(host["conntrack_count"], host["conntrack_max"])
        sev = level(cp, th["conntrack_warn_pct"], th["conntrack_crit_pct"])
        if sev:
            add(sev, H, "Conntrack table", "%s%%" % cp, "%d of %d" % (host["conntrack_count"], host["conntrack_max"]),
                "Raise net.netfilter.nf_conntrack_max; when it fills, new connections are dropped silently.")

    # PCP collection readiness (continuous history - see spec §2.1)
    pcp = host.get("pcp") or {}
    if pcp.get("status") == "absent":
        add("INFO", H, "PCP not installed", "absent", "No continuous performance history on this host",
            "If PCP is chosen as the continuous collector (decision D16), install pcp-zeroconf via Ansible: "
            "it enables pmcd and pmlogger with 10 s logging and per-process data.")
    elif pcp.get("status") == "installed-not-recording":
        act = pcp.get("services_active") or {}
        ages = [a["newest_age_h"] for a in pcp.get("archives") or [] if a["newest_age_h"] is not None]
        detail = "Newest archive %s h old" % min(ages) if ages else "No archives found"
        add("WARNING", H, "PCP installed but not recording", "pmlogger %s" % act.get("pmlogger", "unknown"), detail,
            "Enable and start pmcd and pmlogger (or install pcp-zeroconf). No history is being kept, so peaks are lost.")
    if pcp.get("status") == "recording":
        if pcp.get("history_days", 0) < th["pcp_history_min_days"]:
            add("INFO", H, "PCP history", "%d day(s)" % pcp["history_days"],
                "Oldest archive %s; sizing needs %d+ days including volatile trading days"
                % (pcp.get("history_oldest"), th["pcp_history_min_days"]),
                "pmlogger_daily removes archives after 14 days by default: raise the retention and check /var/log has room "
                "(currently %s MB of archives)." % pcp.get("archive_mb"))
        iv = pcp.get("interval_min_s")
        if iv is not None and iv > th["pcp_interval_max_s"]:
            add("INFO", H, "PCP logging interval", "%ss" % iv, "Coarse sampling averages away short trading peaks",
                "Log at 10 s (the pcp-zeroconf default), or 1 s around market open/close.")
        if pcp.get("logs_per_process") is False:
            add("INFO", H, "PCP per-process logging off", "", "Per-JVM history not recorded",
                "Enable proc/hotproc logging (pcp-zeroconf does this by default) so JVM CPU and memory can be trended.")
    if pcp.get("bcc_pmda") and pcp.get("kernel_devel_matching") is False and not pcp.get("kernel_build_dir"):
        add("WARNING", H, "PCP bcc PMDA without kernel headers", "kernel %s" % pcp.get("kernel"),
            "bcc compiles eBPF programs at runtime and needs headers for the running kernel",
            "Install kernel-devel-%s and recheck after every kernel update; otherwise bcc metrics are missing." % pcp.get("kernel"))

    # per-JVM
    for j in jvms:
        S = "jvm:%s (pid %d)" % (j["label"], j["pid"])
        f = j["flags"]
        if not f["xmx_mb"] and not f["max_ram_pct"]:
            add("WARNING", S, "Heap size not set", "default", "No -Xmx / MaxRAMPercentage: JVM takes 25% of host RAM",
                "Set an explicit -Xmx (and -Xms equal for servers) so sizing is deliberate and repeatable.")
        if not j["perfdata"]:
            add("INFO", S, "GC metrics unavailable", "no hsperfdata",
                "JVM started with -XX:-UsePerfData or -XX:+PerfDisableSharedMem, or /tmp is not shared",
                "Enable perf data or export GC metrics via JMX exporter/Micrometer to assess heap.")
        else:
            sev = level(j.get("old_floor_pct"), th["old_gen_floor_warn_pct"], th["old_gen_floor_crit_pct"])
            if sev:
                add(sev, S, "Old-gen occupancy floor", "%s%%" % j["old_floor_pct"],
                    "Lowest old-gen usage seen during sample: %s MB used of %s MB max"
                    % (j["old_used_mb"], j["old_max_mb"]),
                    "Live data set is close to the heap limit. Raise -Xmx (if RAM allows) or investigate a leak via GC log trend / heap histogram. Confirm over a longer period with GC logs.")
            sev = level(j.get("gc_overhead_window_pct"), th["gc_overhead_warn_pct"], th["gc_overhead_crit_pct"])
            if sev:
                add(sev, S, "GC overhead (sample)", "%s%%" % j["gc_overhead_window_pct"],
                    "Share of wall-clock time spent in GC during the sample",
                    "Heap is too small for the allocation rate, or wrong collector. Increase heap / tune G1 (MaxGCPauseMillis) / move to JDK 17+ ZGC for large heaps.")
            sev = level(j.get("gc_overhead_lifetime_pct"), th["gc_overhead_warn_pct"], th["gc_overhead_crit_pct"])
            if sev:
                add(sev, S, "GC overhead (since start)", "%s%%" % j["gc_overhead_lifetime_pct"],
                    "Over %s h uptime" % j.get("uptime_h"),
                    "Sustained GC overhead: the heap is undersized for the allocation rate. Check GC logs, then raise -Xmx or tune the collector.")
            for name, n in (j.get("collector_invocations_in_window") or {}).items():
                if n and "full" in name.lower():
                    add("WARNING", S, "Full GC during sample", "%d x %s" % (n, name), "",
                        "Full GCs on a server JVM mean old gen is exhausted or System.gc() is called. Check GC logs.")
            if j.get("metaspace_pct") is not None and j["metaspace_pct"] >= th["metaspace_warn_pct"]:
                add("WARNING", S, "Metaspace", "%s%%" % j["metaspace_pct"], "Near MaxMetaspaceSize",
                    "Raise MaxMetaspaceSize or look for classloader leaks (redeploys, dynamic proxies).")
            jv = j.get("java_version") or ""
            if jv.startswith("1.8") or jv.startswith("1.7"):
                add("INFO", S, "Java version", jv, "",
                    "Moving to OpenJDK 17/21 (both on RHEL 8) brings better G1/ZGC and lower footprint - often cheaper than more hardware.")
        sev = level(j["fd_usage_pct"], th["fd_usage_warn_pct"], th["fd_usage_crit_pct"])
        if sev:
            add(sev, S, "File descriptors", "%s%%" % j["fd_usage_pct"], "%s of %s" % (j["fds"], j["fd_limit"]),
                "Raise LimitNOFILE in the systemd unit drop-in (limits.conf does not apply to systemd services) and check for socket/file leaks.")
        if j["fd_limit"] is not None and j["fd_limit"] < th["fd_soft_limit_min"]:
            add("WARNING", S, "Low fd limit", j["fd_limit"], "Soft limit below %d" % th["fd_soft_limit_min"],
                "Set LimitNOFILE via java_host_tuning.yml (java_service_units).")
        if j["cpu_pct_of_host"] is not None and j["cpu_pct_of_host"] >= th["jvm_cpu_cores_warn_pct"]:
            add("WARNING", S, "JVM CPU", "%s cores (%s%% of host)" % (j["cpu_cores_used"], j["cpu_pct_of_host"]), "",
                "This JVM alone is saturating the host. Check GC overhead first, then profile hot threads (top -H / async-profiler).")
        if j["swap_mb"] and j["swap_mb"] >= th["jvm_swap_warn_mb"]:
            add("CRITICAL", S, "JVM memory swapped out", "%s MB" % j["swap_mb"], "",
                "Part of this JVM is in swap: GC will stall when it touches those pages. Reduce memory pressure on the host.")
        if not f["gc_logging"]:
            add("INFO", S, "GC logging off", "", "",
                "Add -Xlog:gc*:file=/var/log/<app>/gc.log:time,uptime:filecount=10,filesize=50m (JDK 11+) to trend heap over days.")
        if not f["heap_dump_on_oom"]:
            add("INFO", S, "No heap dump on OOM", "", "",
                "Add -XX:+HeapDumpOnOutOfMemoryError -XX:HeapDumpPath=<dedicated volume> so OOMs can be diagnosed.")
        elif j.get("heap_dump_dir_free_mb") is not None and j.get("heap_max_mb") and \
                j["heap_dump_dir_free_mb"] < j["heap_max_mb"]:
            add("WARNING", S, "Heap dump space", "%s MB free" % j["heap_dump_dir_free_mb"],
                "Heap dump path cannot hold a %s MB dump" % j["heap_max_mb"],
                "Point HeapDumpPath at a volume with free space > max heap, or a dump may fill the filesystem.")

    order = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}
    findings.sort(key=lambda x: order[x["severity"]])
    return findings


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sample-seconds", type=float, default=15)
    ap.add_argument("--samples", type=int, default=6)
    ap.add_argument("--thresholds", default="{}", help="JSON overrides")
    args = ap.parse_args()

    th = dict(DEFAULT_THRESHOLDS)
    th.update(json.loads(args.thresholds or "{}"))

    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    host, jvms = collect(args.sample_seconds, args.samples, th)
    findings = evaluate(host, jvms, th)
    summary = dict((s, sum(1 for f in findings if f["severity"] == s))
                   for s in ("CRITICAL", "WARNING", "INFO"))
    print(json.dumps({
        "probe_version": "1.0", "collected_at": started, "running_as_root": os.geteuid() == 0,
        "host": host, "jvms": jvms, "findings": findings, "summary": summary, "thresholds": th,
    }, indent=1, sort_keys=True))


if __name__ == "__main__":
    sys.exit(main())
