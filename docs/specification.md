# Spot – Specification: Ansible-based Capacity Assessment and Tuning for RHEL 8 Java Hosts

| | |
|---|---|
| **Status** | Draft v1.5 – phase 1 (Java application tier) |
| **Date** | 2026-12-05 |
| **Author** | Sanjay (with Claude) |
| **Related** | [Background analysis](background-analysis.md), [README](../README.md) |

**Change log**

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-05 | Initial specification |
| 1.1 | 2026-12-05 | Added per-JVM disk and network I/O, JVM discovery independent of launcher (`libjvm.so`), launch context and labels for non-systemd JVMs, per-JVM connection map and fleet dependency report, host disk throughput/latency, limits for non-systemd JVMs in the tuning role. New sections §5.8–§5.10; new requirements FR-12 – FR-19, NFR-10. **Not yet implemented.** |
| 1.2 | 2026-12-05 | Added §2.1: what Spot (Ansible) does versus what continuous monitoring must provide, and the dependency of sizing decisions on continuous data. Roadmap re-ordered: continuous collector decision moved alongside phase 2. Collector options reviewed in background analysis §7–§8. |
| 1.3 | 2026-12-05 | Added PCP collection readiness check (FR-20, §5.11): read-only detection of PCP packages, services, logging interval, per-process logging, archive history and bcc/kernel-header readiness; findings, Hosts column, PCP report section, `pcp.csv`. **Implemented.** |
| 1.5 | 2026-12-06 | Added the continuous collector `spot-agent` (Go, runs as the JVMs' user, decisions D16–D23): requirements FR-23 – FR-32 are specified in [spot-agent-specification.md](spot-agent-specification.md). Updated §2.1, §4.1 and §12. Prometheus/Alertmanager deployment (D22) and the report-based forecast are listed there as separate components still to be specified. **Not implemented.** |
| 1.4 | 2026-12-06 | Added `geneos_netprobe` role and playbook (FR-21, §7b): installs ITRS Geneos Netprobe from RPM or tarball, one hardened systemd unit per instance (including application-user instances), optional Self-Announcing setup file and TLS. **Implemented.** Added FR-22, a Geneos Toolkit output mode for the probe (**planned**). Geneos analysis in background analysis §8.6. |

---

## 1. Purpose

Spot gives the platform team a repeatable, Ansible-driven way to:

1. **Assess** whether each RHEL 8 host running Java application services has enough CPU, memory,
   network and disk capacity for its current load, and whether each JVM is sized correctly.
2. **Report** the result fleet-wide as a prioritised list of findings, each with a recommendation.
3. **Remediate** the OS-level baseline issues (tuned, THP, swappiness, process limits, journald) in a
   controlled, opt-in way.

## 2. Scope

| In scope (phase 1) | Out of scope (phase 1) |
|---|---|
| RHEL 8 hosts running Java application services | RabbitMQ- and Liberator-specific checks (phase 2) |
| Host CPU, memory, swap, disk, inode, NIC and TCP checks | Changing JVM flags (`-Xmx`, GC, heap dumps) |
| Per-JVM heap, GC, metaspace, threads, fds, CPU, swap and config checks | Continuous metrics collection and storage (see §12) |
| Per-JVM disk I/O, network throughput and connection map (v1.1) | Packet capture or traffic content inspection |
| Fleet service-dependency report (v1.1) | Continuous connection logging with eBPF (phase 3) |
| Fleet report (HTML, CSV, JSON) on the Ansible controller | Automatic hardware or VM resizing |
| Opt-in OS tuning for Java hosts | RHEL 9 support (not tested) |

### 2.1 Scope of this tool vs. continuous monitoring

Spot uses Ansible as the **control plane**. Point-in-time measurement and configuration checking are in
scope; continuous measurement is not. Background analysis §7 gives the full reasoning.

| Capability | Provided by | Status |
|---|---|---|
| Fleet-wide snapshot assessment at a chosen moment (e.g. market open) | Spot assessment playbook | Phase 1 |
| Configuration audit (JVM flags, limits, THP, tuned, journald) | Spot assessment playbook | Phase 1 |
| OS baseline remediation | Spot tuning playbook | Phase 1 |
| Deploying and configuring continuous collectors | Spot (Ansible roles) | Planned, once the collector is chosen |
| **Continuous collection** (JVM heap/GC, host, disk, connection aggregates) | **`spot-agent`** (Go, same-user; D19), with PCP for base host metrics | **Specified (v1.5); not implemented** |
| **History** | Test/dev: Spot-deployed Prometheus, **2 weeks default, 4 at most** (D23). Production: Geneos (D20). Long-term: report rollups | Decided; deployment role to specify |
| **Trends, days-to-full forecasts** | **Report-based**, from the long-term rollups (D21, D23); not a forecasting service | Decided; to specify |
| **Alerting on saturation** (swap-in, GC overhead, disk filling, broker alarms) | Test/dev: **Prometheus + Alertmanager**, deployed by Spot where absent (D21, D22). Production: Geneos Gateway rules | Decided; to specify |
| **Complete connection capture** (short-lived connections, per-PID bytes) | **Continuous collector (eBPF)** | **Required; decision pending** |
| Fleet report combining snapshot and history summaries | Spot report stage, reading collector exports | Planned |
| Checking whether PCP is already installed, recording and holding enough history on each host | Spot assessment playbook (§5.11) | **Implemented (v1.3)** |
| Deploying ITRS Geneos Netprobes (host side only; Gateway config stays with the monitoring team) | Spot `geneos_netprobe` role (§7b) | **Implemented (v1.4)** |
| Feeding Spot's JVM heap/GC, connection map and configuration findings into Geneos | Spot probe as a Geneos Toolkit sampler (FR-22) | Planned |

**Dependency.** Decisions to resize or buy hardware must be based on continuous data covering at least
30 days, including high-volatility trading days. A Spot snapshot alone is enough to find configuration
problems and acute shortfalls, but not to size capacity.

**Collector decisions** (background analysis §10, D16–D23): Geneos is in Production only, so it is not
assumed elsewhere. `spot-agent` (Go, running as the JVMs' own user) is the continuous collector; in test and
development it feeds a Spot-deployed Prometheus, and in Production it feeds Geneos as a Toolkit sampler where
Netprobe does not already cover the data. PCP remains the base host-metrics source and readiness check.
Spot's role is to deploy and configure these and to fold their exported summaries into the fleet report.

## 3. Requirements

### 3.1 Functional

| ID | Requirement |
|---|---|
| FR-1 | Assess every host in a target group or pattern (default `java_app`) in a single run. |
| FR-2 | Discover all running JVMs on a host automatically, with no per-application configuration, **regardless of how they were started** (systemd, init script, `nohup`, cron, supervisord, `jsvc`, vendor native launchers, containers). See §5.8. |
| FR-3 | For each host, measure CPU utilisation, iowait, steal and load per vCPU; memory available; swap usage and swap-in rate; per-filesystem space and inodes; per-NIC throughput, errors and drops; TCP retransmit rate; conntrack usage; THP mode; active tuned profile. |
| FR-4 | For each JVM, measure max heap, heap used, old-gen floor, GC overhead (sample window and lifetime), GC collector activity including full GCs, metaspace, RSS, swapped memory, threads, fds vs soft limit, CPU cores used, Java version and GC policy. |
| FR-5 | For each JVM, inspect startup flags, including `JAVA_TOOL_OPTIONS`, `JDK_JAVA_OPTIONS` and `_JAVA_OPTIONS`: explicit heap sizing, GC logging, heap dump on OOM and its target free space, `MaxMetaspaceSize`. |
| FR-6 | Evaluate all measurements against configurable thresholds and produce findings with severity CRITICAL, WARNING or INFO and a recommendation. |
| FR-7 | Compute the host-level JVM memory commitment: Σ max heap × (1 + non-heap factor) as % of RAM. |
| FR-8 | Produce a fleet report (HTML), CSV extracts, raw per-host JSON and a machine-readable summary. |
| FR-9 | List hosts that were targeted but could not be assessed (unreachable or failed). |
| FR-10 | Optionally fail the run when any CRITICAL finding exists, for pipeline gating. |
| FR-11 | Provide a separate tuning playbook that applies the RHEL 8 Java host baseline (§7). |
| FR-12 | For each JVM, record its **launch context** (systemd unit, or parent process chain and launcher type) and give it a **unique, meaningful label** even when several JVMs share a main class (§5.8). |
| FR-13 | For each JVM, measure **disk I/O**: bytes read from and written to storage per second over the window (§5.9). |
| FR-14 | For each host, measure **disk throughput, IOPS, utilisation and average latency per block device** (§5.9). |
| FR-15 | For each JVM, build a **connection map**: listening ports; inbound connections grouped by client host; outbound connections grouped by remote host and port; TCP state counts; send/receive queue backlogs (§5.10). |
| FR-16 | For each JVM, estimate **network throughput** (bytes sent and received per second over TCP), clearly marked as a lower bound (§5.10). |
| FR-17 | Name remote endpoints using the Ansible inventory, a user-supplied endpoint list and port labels; reverse DNS is optional (§5.10). |
| FR-18 | Produce a **fleet service-dependency report**: who talks to whom, on which port, with connection counts (§5.6). |
| FR-19 | The tuning playbook must provide a limits path for **JVMs not run by systemd** (`/etc/security/limits.d`) (§7). |
| FR-20 | For each host, report **PCP collection readiness**: packages installed, `pmcd`/`pmlogger`/`pmie`/`pmproxy` state, effective logging interval, per-process logging, days of local archive history, bcc PMDA and modules, and kernel headers for the running kernel (§5.11). |
| FR-21 | Provide an Ansible role and playbook that deploy **ITRS Geneos Netprobe** on RHEL 8 hosts: from a yum repository, a local RPM or a tarball; one systemd unit per instance, so an instance can run as a JVM's application user; optional Self-Announcing setup file and TLS; no Gateway changes (§7b). |
| FR-22 | *(planned)* The probe shall offer `--format geneos`, producing Geneos Toolkit CSV (unique row names, headlines) for JVM, findings and connection dataviews, with a sample window short enough for Toolkit sampling (5–10 s). |

| FR-23 – FR-32 | The `spot-agent` continuous collector: unprivileged same-user operation, JVM discovery, JVM/host/disk/connection-aggregate metrics, Prometheus `/metrics`, Geneos Toolkit one-shot mode, self-monitoring and Ansible deployment. Full text in [spot-agent-specification.md](spot-agent-specification.md) §2. *(planned)* |

### 3.2 Non-functional

| ID | Requirement |
|---|---|
| NFR-1 | **Read-only assessment.** It must not modify target hosts, restart services, or attach to, signal or pause JVMs. |
| NFR-2 | **Portability.** The assessment must run on any RHEL 8 host using only `platform-python` 3.6 and the standard library, independent of the ansible-core version on the controller. |
| NFR-3 | **Low overhead.** The probe must sleep for most of its sample window; CPU cost is negligible. Default window: 30s. |
| NFR-4 | **Safe in check mode.** `--check` must still produce a full assessment. |
| NFR-5 | **Parallel execution.** Hosts are probed concurrently, bounded by Ansible `forks`. |
| NFR-6 | **No external dependencies.** No agents, network calls, credentials or ports on targets. The HTML report must load no external assets. |
| NFR-7 | **Configurable.** All thresholds and tuning values are role defaults that can be overridden in group_vars, host_vars or `-e`. |
| NFR-8 | **Lint-clean.** Passes `ansible-lint` at the `production` profile. |
| NFR-9 | **Change safety for tuning.** Previewable with `--check --diff`, idempotent, rolling (`serial`), and no service restarts unless explicitly enabled. |
| NFR-10 | **Connection data is sensitive.** The probe never contacts remote endpoints; name resolution happens on the controller; reverse DNS is off by default; connection details are capped per JVM (§6). |

## 4. Architecture

```
 Ansible controller (Linux/WSL)                          RHEL 8 Java host (x N, in parallel)
 ─────────────────────────────                          ─────────────────────────────────────
 java_capacity_assess.yml
  Play 1 (localhost)  prepare.yml
    └─ create reports/<timestamp>/raw/
  Play 2 (targets, become, no facts) ── script module ──▶ java_capacity_probe.py (platform-python)
    └─ main.yml                                            ├─ /proc, /sys       host counters
                                                           ├─ /proc/<pid>/*     JVM discovery, RSS, fds, limits, cgroup
                                                           ├─ hsperfdata files  heap / GC / metaspace counters
                                                           ├─ /proc/<pid>/io, /proc/diskstats    disk I/O (v1.1)
                                                           ├─ /proc/<pid>/net/*, ss -tine        connections, TCP bytes (v1.1)
                                                           ├─ sample window (sleep + N snapshots)
                                                           └─ evaluate thresholds → JSON on stdout
         ◀─────────────────── stdout JSON ─────────────────┘
    └─ save raw/<host>.json (delegate_to localhost)
  Play 3 (localhost)  report.yml
    └─ render_report.py → report.html, findings.csv, jvms.csv, hosts.csv, summary.json
                          (v1.1) connections.csv, dependencies.csv, disks.csv; peer naming
    └─ optional fail on CRITICAL

 java_host_tuning.yml (separate, opt-in) ── modules (facts, dnf, template, systemd) ──▶ tuned, systemd drop-ins, journald
```

### 4.1 Repository layout

```
ansible.cfg                       roles_path, inventory, forks, pipelining
java_capacity_assess.yml          assessment entry point (3 plays)
java_host_tuning.yml              tuning entry point
inventory/hosts.example.ini       inventory template (real hosts.ini is git-ignored)
roles/java_capacity_assess/
  defaults/main.yml               sample settings, thresholds, report location, gating
  tasks/prepare.yml               controller: run directory
  tasks/main.yml                  targets: run probe, save JSON, print summary
  tasks/report.yml                controller: render report, optional gate
  files/java_capacity_probe.py    target-side probe
  files/render_report.py          controller-side renderer
roles/java_host_tuning/
  defaults/main.yml, tasks/main.yml, handlers/main.yml, meta/main.yml
  templates/tuned.conf.j2, templates/limits-dropin.conf.j2
geneos_netprobe.yml               Geneos Netprobe deployment entry point (v1.4)
roles/geneos_netprobe/
  defaults/main.yml, meta/main.yml
  tasks/main.yml, install_rpm.yml, install_tarball.yml, instance.yml
  templates/geneos-netprobe.service.j2
spot-agent/                       (planned, v1.5) Go module for the continuous collector, see spot-agent-specification.md §3.1
roles/spot_agent/, spot_agent.yml (planned, v1.5) deploys spot-agent, one unit per application user
collections/requirements.yml      ansible.posix (firewalld, optional)
docs/                             this specification and the background analysis
```

## 5. Assessment component

### 5.1 Invocation

```bash
ansible-playbook java_capacity_assess.yml \
  -e jcap_targets=java_app_prod \
  -e jcap_sample_seconds=60 \
  [-e jcap_fail_on_critical=true] [--check]
```

### 5.2 Variables (`roles/java_capacity_assess/defaults/main.yml`)

| Variable | Default | Description |
|---|---|---|
| `jcap_targets` | `java_app` | Host group or pattern (playbook level) |
| `jcap_sample_seconds` | `30` | Length of the sampling window per host |
| `jcap_samples` | `10` | JVM counter snapshots taken across the window |
| `jcap_probe_python` | `/usr/libexec/platform-python` | Interpreter for the probe on targets |
| `jcap_report_root` | `{{ playbook_dir }}/reports` | Report root on the controller |
| `jcap_fail_on_critical` | `false` | Fail the run if any CRITICAL finding exists |
| `jcap_thresholds` | see §5.5 | Threshold dictionary; keys not given fall back to the probe's built-in defaults |
| `jcap_detect_libjvm` | `true` | *(v1.1)* Also detect JVMs by a loaded `libjvm.so` (§5.8) |
| `jcap_label_properties` | `[catalina.base, app.name, service.name]` | *(v1.1)* `-D` system properties used, in order, to label JVMs without a systemd unit (§5.8) |
| `jcap_conn_samples` | `3` | *(v1.1)* Connection snapshots taken across the window (start, middle, end) (§5.10) |
| `jcap_conn_max_entries` | `200` | *(v1.1)* Max inbound and outbound peer entries kept per JVM; the remainder is summarised as "other" |
| `jcap_measure_net_throughput` | `true` | *(v1.1)* Estimate per-JVM TCP throughput with `ss` (§5.10) |
| `jcap_peer_names` | `{}` | *(v1.1)* Extra endpoint names, IP or CIDR → name, e.g. `{"10.20.0.0/24": "oracle-prod", "10.30.1.15": "f5-vip-pricing"}` |
| `jcap_port_labels` | well-known ports | *(v1.1)* Port → label, e.g. `5672: amqp`, `5671: amqps`, `15672: rabbitmq-mgmt`, `1521: oracle`, `443: https`; extend for Caplin and in-house ports |
| `jcap_resolve_inventory` | `true` | *(v1.1)* Name peers by resolving inventory hostnames/`ansible_host` to IPs on the controller |
| `jcap_reverse_dns` | `false` | *(v1.1)* Reverse-resolve peers not otherwise named (controller only) |
| `jcap_flag_unknown_peers` | `true` | *(v1.1)* INFO finding for outbound peers not in the inventory or `jcap_peer_names` |

### 5.3 Probe data sources

| Data | Source |
|---|---|
| CPU times | `/proc/stat` (delta across the window) |
| Load average | `/proc/loadavg` |
| Memory, swap | `/proc/meminfo`; swap-in/out from `/proc/vmstat` (`pswpin`/`pswpout` delta) |
| TCP retransmits | `/proc/net/snmp` (`RetransSegs`/`OutSegs` delta) |
| NIC counters, link speed | `/proc/net/dev` (delta), `/sys/class/net/<if>/speed` |
| Filesystems | `/proc/mounts` (xfs, ext2/3/4, btrfs, vfat) + `statvfs` |
| Conntrack | `/proc/sys/net/netfilter/nf_conntrack_{count,max}` |
| THP, swappiness, tuned | `/sys/kernel/mm/transparent_hugepage/enabled`, `/proc/sys/vm/swappiness`, `/etc/tuned/active_profile` |
| JVM discovery | every `/proc/<pid>` whose `exe` basename is `java`; *(v1.1)* plus any process with `libjvm.so` in `/proc/<pid>/maps` |
| *(v1.1)* Launch context | `/proc/<pid>/cgroup` (systemd unit), `/proc/<pid>/stat` (ppid, tty), parent chain via `/proc/<ppid>/comm`, `/proc/<pid>/cwd`, namespaces `/proc/<pid>/ns/{net,mnt}` vs PID 1 |
| *(v1.1)* JVM disk I/O | `/proc/<pid>/io` (`read_bytes`, `write_bytes`, `cancelled_write_bytes`; delta) |
| *(v1.1)* Host disk I/O | `/proc/diskstats` (delta) for whole disks and device-mapper volumes; names from `/sys/block/dm-*/dm/name` |
| *(v1.1)* JVM sockets | `/proc/<pid>/fd` links `socket:[inode]` matched to `/proc/<pid>/net/{tcp,tcp6,udp,udp6}` (the process's own network namespace) |
| *(v1.1)* JVM TCP throughput | `ss -tine` (iproute, always installed): per-socket `ino`, `bytes_acked`, `bytes_received` |
| *(v1.3)* PCP packages | `rpm -q --qf '%{NAME} %{VERSION}-%{RELEASE}'` for `pcp`, `pcp-zeroconf`, `pcp-system-tools`, `pcp-pmda-bcc`, `bcc-tools`; `rpm -q kernel-devel-$(uname -r)`; `/lib/modules/$(uname -r)/build` |
| *(v1.3)* PCP services | `systemctl is-active` / `is-enabled` for `pmcd`, `pmlogger`, `pmie`, `pmproxy` |
| *(v1.3)* PCP configuration | `/var/lib/pcp/config/pmlogger/config.default` (`every N unit` clauses, `proc.`/`hotproc.` metrics), `/etc/pcp/pmlogger/control` and `control.d/*` (`-t`), `/etc/sysconfig/pmlogger` (`PMLOGGER_INTERVAL`), `/etc/pcp/pmcd/pmcd.conf` (PMDAs), `/var/lib/pcp/pmdas/bcc/bcc.conf` (modules) |
| *(v1.3)* PCP archives | file names and sizes under `/var/log/pcp/pmlogger/<dir>/` (dates from the `YYYYMMDD.` prefix; archive contents are not read) |
| *(v1.1)* Listen overflows, ephemeral range | `/proc/net/netstat` (`TcpExt: ListenOverflows`, delta), `/proc/sys/net/ipv4/ip_local_port_range` |
| JVM flags | `/proc/<pid>/cmdline` and the `*JAVA*OPTIONS` variables in `/proc/<pid>/environ` |
| JVM process stats | `/proc/<pid>/status` (VmRSS, VmSwap, Threads, Uid, NSpid), `/proc/<pid>/stat` (utime+stime), `/proc/<pid>/fd`, `/proc/<pid>/limits`, `/proc/<pid>/cgroup` (systemd unit) |
| JVM heap/GC counters | `/proc/<pid>/root/tmp/hsperfdata_<user>/<nspid>`, parsed directly (format magic `0xCAFEC0C0`) |

### 5.4 Metric definitions

| Metric | Definition |
|---|---|
| `cpu_util_pct` | (Δtotal − Δidle − Δiowait) / Δtotal × 100 over the window, all vCPUs |
| `load_per_vcpu` | 1-minute load average ÷ vCPU count |
| `mem_available_pct` | MemAvailable ÷ MemTotal × 100 |
| `swap_in_pages_per_sec` | Δpswpin ÷ window seconds |
| `tcp_retrans_pct` | ΔRetransSegs ÷ ΔOutSegs × 100 (reported as 0 if fewer than 100 segments were sent) |
| `nic util_pct` | max(rx, tx) Mbit/s ÷ link speed × 100 (only when the speed is known) |
| `heap_max_mb` | `-Xmx` if set; otherwise, for G1 (or equal young/old max), max(young max, old max); otherwise young max + old max |
| `old_floor_pct` | minimum old-gen `used` across all snapshots ÷ old-gen max × 100 (proxy for the live data set) |
| `gc_overhead_window_pct` | Δ(sum of collector time) ÷ Δ(JVM uptime) × 100 across the window |
| `gc_overhead_lifetime_pct` | total collector time ÷ JVM uptime × 100 |
| `cpu_cores_used` | Δ(utime+stime) ÷ CLK_TCK ÷ window seconds |
| `fd_usage_pct` | open fds ÷ soft `Max open files` × 100 |
| `jvm_projected_footprint_pct` | Σ heap_max × (1 + `jvm_nonheap_factor`) ÷ MemTotal × 100 |
| *(v1.1)* `disk_read_mb_s`, `disk_write_mb_s` (JVM) | Δread_bytes, Δ(write_bytes − cancelled_write_bytes) ÷ window, in MB/s. Counts I/O that reaches the block layer, so page-cache hits are excluded. Writes are attributed when dirty pages are written, which may be by the kernel flusher. |
| *(v1.1)* device `util_pct` | Δ(time spent doing I/O, ms) ÷ window ms × 100 |
| *(v1.1)* device `await_ms` | Δ(read ms + write ms) ÷ Δ(reads + writes completed) |
| *(v1.1)* device `r_mb_s`, `w_mb_s`, `r_iops`, `w_iops` | Δsectors × 512 ÷ window; Δcompleted ÷ window |
| *(v1.1)* `net_tx_mb_s`, `net_rx_mb_s` (JVM) | Σ over the JVM's TCP sockets present in both first and last snapshot of Δbytes_acked / Δbytes_received ÷ window. **Lower bound**: misses connections that open and close within the window, UDP, and loopback is reported separately. |
| *(v1.1)* `net_coverage_pct` | share of the JVM's established TCP sockets at the end of the window that were also present at the start (how complete the throughput estimate is) |
| *(v1.1)* `ephemeral_port_use_pct` | highest number of outbound connections from this host to a single remote IP:port ÷ size of `ip_local_port_range` × 100 |

### 5.5 Checks, thresholds and severities

Defaults below; every numeric value can be overridden through `jcap_thresholds`.

**Host**

| Check | WARNING | CRITICAL |
|---|---|---|
| CPU utilisation | ≥ 70% | ≥ 85% |
| Load per vCPU | ≥ 1.0 | ≥ 1.5 |
| CPU steal | ≥ 5% | – |
| CPU iowait | ≥ 10% | – |
| Memory available | ≤ 20% | ≤ 10% |
| Active swap-in | – | ≥ 1 page/s |
| JVM memory commitment | ≥ 80% of RAM | ≥ 95% of RAM (non-heap factor 0.30) |
| Disk space (per FS) | ≥ 80% | ≥ 90% |
| Inodes (per FS) | ≥ 80% | ≥ 90% |
| NIC throughput | ≥ 60% of link | ≥ 80% of link |
| NIC errors/drops in window | > 0 | – |
| TCP retransmits | ≥ 1% | ≥ 3% |
| Conntrack table | ≥ 70% | ≥ 90% |
| THP = `always` | INFO | |
| tuned profile generic/none | INFO | |
| *(v1.1)* Block device utilisation | ≥ 70% | ≥ 90% |
| *(v1.1)* Block device average latency (await) | ≥ 20 ms | ≥ 100 ms |
| *(v1.1)* TCP listen-queue overflows in window | > 0 | – |
| *(v1.1)* Ephemeral port use to a single destination | ≥ 50% | ≥ 80% |
| *(v1.3)* PCP not installed | INFO | |
| *(v1.3)* PCP installed but not recording (pmlogger not active, or newest archive > 2 h old) | always | – |
| *(v1.3)* PCP history < 30 days / interval > 15 s / per-process logging off | INFO | |
| *(v1.3)* bcc PMDA configured but no kernel headers for the running kernel | always | – |

**Per JVM**

| Check | WARNING | CRITICAL |
|---|---|---|
| No `-Xmx` / `MaxRAMPercentage` | always | – |
| Old-gen floor | ≥ 70% | ≥ 85% |
| GC overhead (window) | ≥ 5% | ≥ 10% |
| GC overhead (lifetime) | ≥ 5% | ≥ 10% |
| Full GC during window (collector name contains "full") | any | – |
| Metaspace vs `MaxMetaspaceSize` (if set) | ≥ 85% | – |
| fd usage | ≥ 70% | ≥ 90% |
| fd soft limit | < 8192 | – |
| JVM CPU share of host | ≥ 80% | – |
| JVM memory swapped out | – | ≥ 1 MB |
| Heap dump enabled but target free space < max heap | always | – |
| GC logging off / no heap dump on OOM / Java 8 / no hsperfdata | INFO | |
| *(v1.1)* CLOSE_WAIT sockets (connection leak: peer closed, app did not) | ≥ 20 | ≥ 100 |
| *(v1.1)* Persistent send-queue backlog (non-zero in every connection snapshot) on any socket | ≥ 512 KB | – |
| *(v1.1)* Persistent receive-queue backlog (app not reading fast enough) | ≥ 512 KB | – |
| *(v1.1)* TIME_WAIT sockets (outbound calls without connection pooling) | INFO at ≥ 1000 | |
| *(v1.1)* Outbound peer not in inventory / `jcap_peer_names` | INFO (review) | |
| *(v1.1)* JVM found only via `libjvm.so` (non-`java` launcher) | INFO | |
| *(v1.1)* GC log target filesystem ≥ disk-space thresholds | as Disk space | |

Every finding carries `severity`, `scope` (`host` or `jvm:<label> (pid N)`), `check`, `value`,
`detail` and `recommendation`. JVM labels are defined in §5.8.

New threshold keys (v1.1): `disk_util_warn_pct` 70, `disk_util_crit_pct` 90, `disk_await_warn_ms` 20,
`disk_await_crit_ms` 100, `listen_overflow_warn` 1, `ephemeral_port_warn_pct` 50, `ephemeral_port_crit_pct` 80,
`close_wait_warn` 20, `close_wait_crit` 100, `send_q_warn_kb` 512, `recv_q_warn_kb` 512, `time_wait_info` 1000.

For JVMs not run by systemd, fd-limit recommendations point to `/etc/security/limits.d` or the start
script instead of a systemd drop-in.

### 5.6 Outputs

Written to `reports/<YYYYMMDD-HHMMSS>/` on the controller:

| File | Content |
|---|---|
| `raw/<inventory_hostname>.json` | Full probe output: `probe_version`, `collected_at`, `running_as_root`, `host{…}` (*v1.1:* `disk_io[]`, `listen_overflows`, `ephemeral_port_range`), `jvms[…]` (*v1.1:* `launch{}`, `io{}`, `net{}`, see §5.10), `findings[…]`, `summary{CRITICAL,WARNING,INFO}`, `thresholds{…}` |
| `report.html` | Self-contained report: summary cards, Hosts table, JVMs table (sorted by old-gen floor), *(v1.1)* JVM I/O and connections table, Service dependencies section (outbound edges per JVM label, collapsible per host), Disk devices table, then Findings and recommendations (worst first); cells over threshold are highlighted |
| `findings.csv` | host, severity, scope, check, value, detail, recommendation |
| `hosts.csv` | One row per host with the key host metrics and finding counts |
| `jvms.csv` | One row per JVM with all JVM metrics and key flags; *(v1.1)* plus launch method, disk MB/s, network MB/s (lower bound), connection counts by state |
| *(v1.1)* `connections.csv` | One row per JVM × peer: host, jvm_label, pid, direction (listen/inbound/outbound), proto, local_port, remote_ip, remote_name, remote_port, port_label, count, states, max_send_q, max_recv_q, seen_in_samples |
| *(v1.1)* `dependencies.csv` | Fleet edges aggregated across hosts: source (host, JVM label) → destination (name or IP, port, label), connection count, number of source hosts |
| *(v1.1)* `disks.csv` | One row per host × block device: util %, await ms, MB/s, IOPS |
| *(v1.3)* `pcp.csv` | One row per host: status, packages, pmcd/pmlogger state, interval, per-process logging, history days, oldest archive, archive MB, PMDAs, bcc modules, kernel, kernel-devel match. The HTML report adds a PCP column to the Hosts table and a "PCP collection" section with a fleet summary (how many hosts have 30+ days of history); `summary.json` adds `pcp_status` counts. |
| `summary.json` | `hosts_assessed`, `hosts_not_assessed[]`, `critical`, `warning`, `info`, `hosts_with_critical[]`, `host_status{}` |

### 5.7 Error handling

| Situation | Behaviour |
|---|---|
| Host unreachable or probe fails | Host drops out of the play; the run continues; the report lists it under "Not assessed". |
| JVM has no hsperfdata | Host- and process-level checks still run; INFO finding "GC metrics unavailable". |
| NIC speed unknown (some virtual NICs) | NIC utilisation is not evaluated; errors and drops still are. |
| Process exits during sampling | Its readings are missing or partial; the probe does not fail. |
| `jcap_fail_on_critical=true` and CRITICAL found | The report is written first, then the play fails with the affected hosts listed. |
| *(v1.1)* `/proc/<pid>/io` unreadable (not root, or process gone) | Disk I/O reported as unavailable for that JVM. |
| *(v1.1)* `ss` missing or fails | Throughput reported as unavailable; connection map still built from `/proc`. |
| *(v1.1)* JVM in a different network namespace (container) | Connection map built from that process's `/proc/<pid>/net`; throughput unavailable (`ss` only sees the host namespace). |
| *(v1.1)* More peers than `jcap_conn_max_entries` | Largest entries kept; remainder summarised as one "other" row with counts. |

### 5.8 JVM discovery, launch context and labels *(v1.1)*

**Discovery.** A process is a JVM if either:

1. its `/proc/<pid>/exe` basename is `java`, or
2. `jcap_detect_libjvm` is true and `/proc/<pid>/maps` contains a mapping ending in `/libjvm.so`.

Rule 2 catches Tomcat under `jsvc`, commons-daemon, vendor native launchers and embedded JVMs. Maps
are read only for processes not already matched by rule 1. Threads (`/proc/<pid>/task`) are not
scanned, so each JVM is counted once.

**Launch context** recorded per JVM as `launch{}`:

| Field | Source / rule |
|---|---|
| `method` | `container` if its network or mount namespace differs from PID 1's; else `systemd` if its cgroup is a `.service` unit outside `user.slice`; else `session` if its cgroup is a login session scope (`user.slice/…/session-N.scope`). This identifies JVMs started over SSH, `su` or cron even after the user logged out and the process was reparented to PID 1. Sessions are sub-typed `cron` when `crond` is an ancestor and `interactive` when it has a controlling TTY or an `sshd` ancestor. Otherwise `other` (init script, supervisord, …). |
| `systemd_unit` | unit name from `/proc/<pid>/cgroup`, if any |
| `parent_chain` | up to 4 ancestors as `comm(pid)`, e.g. `jsvc(4120) < systemd(1)` |
| `detected_by` | `exe` or `libjvm` |
| `cwd` | `/proc/<pid>/cwd` |

JVMs with `method` `session` (including `interactive`) get an INFO finding: a production service started
from a login session won't restart after a reboot or crash, and doesn't get systemd limits.

**Label** (the first rule that applies):

1. systemd unit, if `method` is `systemd`
2. value of the first `-D` property in `jcap_label_properties` that is set (e.g. `catalina.base=/opt/tomcat/pricing` → `tomcat:pricing`)
3. `-jar` file name
4. main class

If two JVMs on the same host end up with the same label, the basename of `cwd` is appended, and then
the pid if they still clash. Labels are stable between runs as long as the launch configuration doesn't change.

### 5.9 Disk I/O *(v1.1)*

- **Per JVM:** `io{read_mb_s, write_mb_s, read_bytes_total, write_bytes_total}` from `/proc/<pid>/io`
  over the window. Reported values are for context and ranking; there are no per-JVM thresholds, because
  acceptable rates depend on the device. Saturation is judged at device level.
- **Per host:** `disk_io[]` for each whole disk (`sd*`, `vd*`, `nvme*n*`, `xvd*`) and device-mapper
  volume (`dm-*`, named via `/sys/block/dm-N/dm/name`, e.g. `rhel-var`). Partitions, loop and ram devices
  are skipped. Each entry has `util_pct`, `await_ms`, `r_mb_s`, `w_mb_s`, `r_iops`, `w_iops`.
- **Disk space per JVM:** the filesystem holding the GC log file (from `-Xlog:gc*:file=` or `-Xloggc:`)
  is checked against the disk-space thresholds, as is the heap-dump target (already in v1.0).
- **Note:** for virtual disks and SAN/NVMe devices with deep queues, `util_pct` can read 100% without
  real saturation. `await_ms` is the more reliable signal there, which is why both are checked.

### 5.10 Network: connection map and throughput *(v1.1)*

**Method** (read-only, no traffic generated):

1. Take `jcap_conn_samples` snapshots, spread across the sample window.
2. In each snapshot, for each JVM, collect the socket inodes from `/proc/<pid>/fd` (`socket:[N]`).
3. Parse `/proc/<pid>/net/{tcp,tcp6,udp,udp6}` once per network namespace and match by inode. That gives
   protocol, local and remote address and port, state, `tx_queue` and `rx_queue`. IPv4-mapped IPv6
   addresses are normalised to IPv4.
4. Classify each TCP socket:
   - **listen**: state LISTEN
   - **inbound**: established-type state and local port is one of this JVM's listening ports
   - **outbound**: any other non-LISTEN TCP socket
   - **loopback**: remote address is 127.0.0.0/8 or ::1; reported separately so local traffic doesn't inflate dependencies
   - UDP sockets: reported as bound ports, plus the remote address for connected UDP sockets
5. Aggregate across snapshots:
   - outbound by (remote IP, remote port)
   - inbound by (local port, remote IP)

   For each group, record connection count (max across snapshots), state counts, max `tx_queue`, max
   `rx_queue` and `seen_in_samples` (how many snapshots it appeared in). Keep at most `jcap_conn_max_entries`
   groups per direction.
6. **Throughput:** if `jcap_measure_net_throughput` is true, run `ss -tine` at the first and last
   snapshot in the host network namespace, match sockets to the JVM by `ino`, and compute
   `net_tx_mb_s` / `net_rx_mb_s` and `net_coverage_pct` (§5.4).

**Per-JVM output** `net{}`:

```json
{
  "sockets_total": 412,
  "tcp_states": {"ESTABLISHED": 380, "CLOSE_WAIT": 3, "TIME_WAIT": 21, "LISTEN": 2},
  "listen": [{"proto": "tcp", "addr": "0.0.0.0", "port": 8443}],
  "inbound": [{"local_port": 8443, "remote_ip": "10.30.1.5", "count": 120, "states": {"ESTABLISHED": 120},
               "max_send_q": 0, "max_recv_q": 0, "seen_in_samples": 3}],
  "outbound": [{"remote_ip": "10.40.2.11", "remote_port": 5671, "proto": "tcp", "count": 8,
                "states": {"ESTABLISHED": 8}, "max_send_q": 0, "max_recv_q": 0, "seen_in_samples": 3}],
  "loopback": {"connections": 4},
  "udp_bound": [{"addr": "0.0.0.0", "port": 4446}],
  "net_tx_mb_s": 3.2, "net_rx_mb_s": 1.1, "net_coverage_pct": 97.4
}
```

**Endpoint naming** happens on the controller, in the report stage, so that targets do no DNS lookups.
Names are applied in this order:

1. `jcap_peer_names` (exact IP, then most specific CIDR)
2. inventory hosts (`ansible_host` or the resolved inventory hostname, when `jcap_resolve_inventory` is true)
3. reverse DNS, only if `jcap_reverse_dns` is true
4. otherwise the IP

`jcap_port_labels` adds the protocol label (e.g. `rabbitmq-02:5671 (amqps)`).

**Fleet dependency report:** outbound groups from every JVM are combined into edges
*source label → destination name:port*. Edges are counted by connections and by the number of distinct
source hosts. Inbound edges are not duplicated; they appear as the outbound side of the client when the
client is also assessed, and otherwise as "external clients" per listening port.

**Known limits** (also shown in the report footnote):

- Short-lived connections that open and close between snapshots are not seen.
- UDP flows (DNS, multicast market data) are only visible as bound ports.
- Through the F5 with SNAT, inbound clients appear as the F5's self-IP.
- The throughput figure is a lower bound; `net_coverage_pct` says how complete it is.

Complete connection logging (every connect/accept with PID) needs eBPF (`bcc-tools`
`tcpconnect`/`tcpaccept`), which is planned for phase 3.

### 5.11 PCP collection readiness *(v1.3, implemented)*

**Purpose.** The collector decision (background analysis D16) and any sizing decision depend on how much
continuous history already exists. This check reports, per host and without changing anything, whether
PCP is present and useful.

**Status** (`host.pcp.status`):

| Status | Rule |
|---|---|
| `recording` | `pmlogger` is active **and** the newest local archive file is ≤ `pcp_recording_max_age_h` (2 h) old |
| `installed-not-recording` | the `pcp` package is installed (or `pmcd.conf` exists when `rpm` is unavailable), but not recording |
| `absent` | otherwise |

**Fields:**

| Field | Meaning |
|---|---|
| `packages` | installed versions; `null` if `rpm` is unavailable |
| `services_active`, `services_enabled` | `systemctl` state per service |
| `interval_min_s` | the shortest effective pmlogger interval: explicit `every` clauses, plus the default interval (`-t` in control files, else `PMLOGGER_INTERVAL`, else 60 s) when the config logs anything `on default` |
| `logs_per_process` | whether `proc.*` / `hotproc.*` metrics are logged |
| `history_days`, `history_oldest`, `archive_mb` | from the archive directory written most recently (the local host's) |
| `pmdas`, `bcc_pmda`, `bcc_modules` | PMDAs configured in `pmcd` |
| `kernel_devel_matching`, `kernel_build_dir` | whether headers for the running kernel are present (bcc compiles eBPF at runtime) |

**Thresholds:** `pcp_history_min_days` 30, `pcp_interval_max_s` 15, `pcp_recording_max_age_h` 2.

**Commands run:** `rpm -q` and `systemctl is-active/is-enabled` only; both are read-only. Archive *contents*
are not read: day counts come from file names, so a day with a partial archive still counts as one day.

## 6. Security considerations

- **Privilege:** the probe runs as root through `become` so it can read every JVM's `/proc` entries and
  hsperfdata. It performs reads only: no writes, signals, ptrace, or JVM attach.
- **Transfer:** the `script` module copies the probe into Ansible's remote temp directory and removes it afterwards.
- **Data sensitivity:** reports contain hostnames, process owners, systemd unit names and JVM flags.
  Full command lines are read for parsing but are **not** written to the output. `reports/` and
  `inventory/hosts.ini` are git-ignored. Store reports with access controls appropriate to infrastructure data.
- **No network activity** from the probe, and no credentials are required or handled.
- *(v1.1)* **Connection maps describe network topology** (which services talk to which hosts and ports)
  and are more sensitive than capacity figures. They are capped per JVM (`jcap_conn_max_entries`).
  Endpoint naming and optional reverse DNS run only on the controller. No packet capture is done and no
  payload is read. Restrict access to `connections.csv`, `dependencies.csv` and the raw JSON accordingly.
- *(v1.4)* The Geneos role runs Netprobes **unprivileged** (dedicated `geneos` user or the application user), with `NoNewPrivileges`; setup files can contain Gateway credentials and are mode 0640 root:<instance group>; TLS keys must be readable only by the instance user. Opening firewall ports is off by default.
- *(v1.3)* The PCP check runs `rpm -q` and `systemctl is-active/is-enabled` (read-only) and reads PCP configuration files and archive *file names*; no PCP data is read or sent anywhere.
- *(v1.1)* Reading `/proc/<pid>/maps` (libjvm detection) and `/proc/<pid>/io` requires root. Both are
  read-only and expose no memory contents.
- **Tuning** changes system configuration and must follow the normal change process (§7.4).

## 7. Tuning component

### 7.1 Invocation

```bash
ansible-playbook java_host_tuning.yml -e jtune_targets=java_app_uat --check --diff   # preview
ansible-playbook java_host_tuning.yml -e jtune_targets=java_app_uat                  # apply
```

The play gathers facts, runs with `serial: {{ jtune_serial | default('25%') }}` and
`max_fail_percentage: 0`, and asserts the target is RHEL 8 (`jtune_allowed_major_versions`).

### 7.2 Changes applied

| Area | Change | Takes effect |
|---|---|---|
| tuned | Installs, enables and starts `tuned`. Writes `/etc/tuned/java-server/tuned.conf` (includes `virtual-guest` on VMs or `throughput-performance` on bare metal; `[vm] transparent_hugepages=madvise`; `[sysctl]` `vm.swappiness=10`, `net.core.somaxconn=4096`, `net.ipv4.tcp_max_syn_backlog=8192`). Activates the profile if it changed or isn't active; runs `tuned-adm verify`. | Immediately |
| systemd limits | For each unit in `jtune_service_units`, writes `/etc/systemd/system/<unit>.d/50-capacity-limits.conf` with `LimitNOFILE` / `LimitNPROC`, then runs `daemon-reload`. | At the next service restart |
| journald | Writes `/etc/systemd/journald.conf.d/50-capacity.conf` with `SystemMaxUse` / `RuntimeMaxUse`, then restarts `systemd-journald`. | Immediately |
| *(v1.1)* Limits for non-systemd JVMs | For each user in `jtune_nonsystemd_users`, writes soft and hard `nofile` / `nproc` entries to `/etc/security/limits.d/50-java-capacity.conf`. | When the JVM is next started from a new PAM session (`su`, `sudo`, `runuser -l`, login, cron). A start script that calls `ulimit` itself overrides this; the role prints a reminder to check start scripts. Processes started by systemd ignore this file. |

### 7.3 Variables (`roles/java_host_tuning/defaults/main.yml`)

| Variable | Default |
|---|---|
| `jtune_apply_tuned` | `true` |
| `jtune_tuned_profile_name` | `java-server` |
| `jtune_tuned_parent` | `virtual-guest` on VMs, else `throughput-performance` |
| `jtune_thp` | `madvise` |
| `jtune_sysctl` | `vm.swappiness: 10`, `net.core.somaxconn: 4096`, `net.ipv4.tcp_max_syn_backlog: 8192` |
| `jtune_service_units` | `[]` (set per group or host) |
| `jtune_limit_nofile` / `jtune_limit_nproc` | `65536` / `16384` |
| `jtune_restart_services` | `false`; when false, the play lists the units that need a restart |
| *(v1.1)* `jtune_nonsystemd_users` | `[]`, the OS users that run JVMs outside systemd, e.g. `['tomcat', 'appsvc']`. The assessment's `jvms.csv` (user and launch method) lists them. |
| `jtune_manage_journald` | `true` |
| `jtune_journald_system_max_use` / `jtune_journald_runtime_max_use` | `2G` / `512M` |

### 7.4 Change and rollback procedure

1. Run the assessment, and note THP, the tuned profile and fd limits for the target hosts.
2. Run the tuning playbook with `--check --diff` on UAT and review the diff.
3. Apply to UAT, restart the listed services, re-run the assessment and compare.
4. Apply to production in a change window, a few hosts at a time (`-e jtune_serial=1` for the first host).

**Rollback** (per host):

1. `tuned-adm profile <previous profile>` (recorded in step 1).
2. Delete `/etc/tuned/java-server/`.
3. Delete the `50-capacity-limits.conf` drop-ins, run `systemctl daemon-reload`, and restart the services.
4. Delete `/etc/systemd/journald.conf.d/50-capacity.conf` and restart `systemd-journald`.
5. *(v1.1)* Delete `/etc/security/limits.d/50-java-capacity.conf`; restart the affected JVMs from a new session.

## 7b. Geneos Netprobe deployment component *(v1.4, implemented)*

**Purpose.** Deploy the host side of ITRS Geneos consistently, including Netprobe instances that run as a
JVM's application user, so that a Spot Toolkit sampler can read hsperfdata without root or JMX
(background analysis §8.4, §8.6). Gateway configuration, plugins and licences are out of scope; they stay
with the monitoring team.

**Invocation**

```bash
ansible-playbook geneos_netprobe.yml -e jgeneos_targets=java_app_uat --check --diff   # preview
ansible-playbook geneos_netprobe.yml -e jgeneos_targets=java_app_uat                  # apply
```

The play gathers facts, runs `serial: 25%` (override with `jgeneos_serial`) and
`max_fail_percentage: 0`, and asserts RHEL 8.

**Behaviour**

| Step | Detail |
|---|---|
| Validate | OS family and major version; unique instance names and ports; tarball path set for the tarball method; certificate and key set when TLS is on |
| OS dependencies | `openssl-libs` (RHEL 8 Netprobe builds 5.6+ use the system `libcrypto.so.1.1`) |
| Install, `rpm` method | `dnf install geneos-netprobe[-<version>]` from a repo the host can reach (Satellite / internal mirror), or a local RPM copied from the controller. The binary path is discovered with `rpm -ql` (the docs don't fix an install directory) |
| Install, `tarball` method | Unpack `geneos-netprobe-<version>.linux-x64.tar.gz` into `jgeneos_tarball_dir` (default `/opt/itrs/netprobe`), owned by root. A per-version marker file makes it idempotent |
| Per instance | Optional system user (`/sbin/nologin`); working dir `/var/lib/geneos/netprobe/<name>` (instance user, 0750); optional setup file `/etc/geneos/netprobe/<name>.setup.xml` (root:<instance group>, 0640); unit `/etc/systemd/system/geneos-netprobe-<name>.service`; enable + start; restart on unit or setup change; wait for the port |
| Firewall | Optional (`jgeneos_open_firewall`), via `ansible.posix.firewalld`. Off by default; Self-Announcing Netprobes connect out to the Gateway |

**Command line built per instance:** `-port <port>`, plus `-listenip`, plus (TLS)
`-secure -ssl-certificate -ssl-certificate-key [-ssl-certificate-chain] -minTLSversion`, plus
(Self-Announcing) `-setup <file> -setup-interval <min>`, plus extra args. Option names follow the ITRS
Netprobe command-line reference. Confirm them against your Geneos version.

**Unit hardening:** `User=`/`Group=` per instance, `NoNewPrivileges=yes`, `ProtectSystem=full`,
`ReadWritePaths=` limited to the instance working dir, `LimitNOFILE` 16384, optional `CPUQuota` /
`MemoryMax`, `Restart=on-failure`. `/proc` stays visible (process, Toolkit and hsperfdata readers need it).
`LOG_FILENAME` points the Netprobe log at the instance dir.

**Variables** (`roles/geneos_netprobe/defaults/main.yml`)

| Variable | Default |
|---|---|
| `jgeneos_install_method` | `rpm` (or `tarball`) |
| `jgeneos_rpm_name` / `jgeneos_rpm_version` / `jgeneos_rpm_file` | `geneos-netprobe` / latest / none |
| `jgeneos_tarball` / `jgeneos_tarball_dir` | none / `/opt/itrs/netprobe` |
| `jgeneos_instances` | one instance `main`, user `geneos` (created), port 7036. Add e.g. `{name: tomcat, user: tomcat, create_user: false, port: 7037}` for app-user instances |
| `jgeneos_setup_template` / `jgeneos_setup_interval_min` | none (classic Netprobe) / 360 |
| `jgeneos_listen_ip`, `jgeneos_tls`, `jgeneos_tls_cert` / `_key` / `_chain`, `jgeneos_min_tls_version` | all interfaces, off, none, `1.2` |
| `jgeneos_open_firewall` | `false` |
| `jgeneos_manage_service` / `jgeneos_restart_on_change` / `jgeneos_wait_for_port` | `true` / `true` / `true` |
| `jgeneos_limit_nofile` / `jgeneos_cpu_quota` / `jgeneos_memory_max` | 16384 / none / none |
| `jgeneos_extra_args` (and per-instance `extra_args`) | none |

**Rollback** (per host): `systemctl disable --now geneos-netprobe-<name>`; remove the unit file and
`daemon-reload`; remove `/etc/geneos/netprobe/<name>.*` and `/var/lib/geneos/netprobe/<name>`;
`dnf remove geneos-netprobe` (rpm) or remove `jgeneos_tarball_dir` (tarball); remove the `geneos` user if
it was created.

## 8. Compatibility

| Component | Supported / tested |
|---|---|
| Target OS | RHEL 8 (design target; not yet run on RHEL 8, see §10) |
| Target Python (assessment) | `platform-python` 3.6; the probe needs Python 3.4+ and only the stdlib |
| Target Python (tuning) | A Python your ansible-core supports. ansible-core ≥ 2.17 needs python3.9+ (AppStream `python39`/`python3.11`/`python3.12`); alternatively use ansible-core ≤ 2.16 |
| Controller | Linux or WSL with ansible-core. Tested with 2.22.1. On WSL, don't run from `/mnt/c`, because `ansible.cfg` in a world-writable directory is ignored |
| JDK | **Supported range: Java 8 through 21.** Tested: OpenJDK 21. Expected to work: 8, 11, 17 (same hsperfdata format); not yet validated. `spot-agent` has its own version matrix ([spot-agent-specification.md](spot-agent-specification.md) §1.3) |
| *(v1.4)* Geneos role | Netprobe RPM/tarball for RHEL 8 from ITRS (Geneos 6.x/7.x command-line options); `ansible.posix` collection only if `jgeneos_open_firewall` is used; target Python as for the tuning role |
| *(v1.1)* Tools on targets | `ss` from `iproute` (installed on all RHEL 8 systems); nothing else |
| GC | Tested: G1, Parallel. Serial expected to work. ZGC/Shenandoah: heap max falls back to `-Xmx`; generation metrics not validated |

## 9. Operations

- **Ad hoc:** run before capacity reviews, after onboarding large clients, or after releases that
  change memory profiles. Always at peak (market open / end-of-day batch).
- **Scheduled:** an AWX/Tower job template at market open on trading days, with
  `jcap_fail_on_critical=true` to notify on CRITICAL findings. Archive `reports/` to an access-controlled store.
- **Trend tracking:** append `hosts.csv` and `jvms.csv` from each run to build a time series until
  continuous metrics (§12) are in place.

## 10. Testing

| Test | Status |
|---|---|
| Probe against live JVMs (G1 with `-Xmx`, Parallel without `-Xmx`, root and non-root owners) | Passed (Ubuntu 24.04, OpenJDK 21) |
| Heap max calculation for G1 vs Parallel | Passed after a fix (G1 reports the full heap as both generations' max) |
| Full playbook incl. report, unreachable host → "Not assessed" | Passed |
| `--check` mode produces a full report | Passed |
| `jcap_fail_on_critical` gating | Passed |
| Python 3.6 compatibility of the probe (`vermin`) | Passed (minimum 3.4) |
| `ansible-lint` production profile, both playbooks | Passed |
| Tuning playbook syntax check and template rendering | Passed |
| **Assessment on RHEL 8 (UAT)** | **To do** |
| **JDK 8 / 11 / 17 JVMs; ZGC** | **To do** |
| **Tuning playbook `--check --diff` and apply on RHEL 8 UAT; rollback drill** | **To do** |
| *(v1.1)* Discovery: JVM under `jsvc` (or a renamed launcher) found via `libjvm.so`; two Tomcats get distinct labels; launch method correct for systemd, `nohup`, cron, interactive | To do |
| *(v1.1)* Connection map matches `ss -tanp` for the same pid (listen / inbound / outbound counts and peers), IPv4 and IPv6 | To do |
| *(v1.1)* CLOSE_WAIT finding with a test client that leaves connections half-closed; send-queue backlog with a stalled peer | To do |
| *(v1.1)* Per-JVM disk write rate matches a known `dd`/file-write load; device util/await match `iostat -x` | To do |
| *(v1.1)* Per-JVM throughput lower bound within 10% of a known transfer (e.g. `iperf3`-like test or a bulk HTTP download) on long-lived connections | To do |
| *(v1.1)* Peer naming from inventory, `jcap_peer_names` CIDRs and port labels; `connections.csv` / `dependencies.csv` content | To do |
| *(v1.3)* PCP check with simulated hosts: absent; plain `pcp` (60 s, 5 days, no per-process); `pcp-zeroconf` (10 s, 40 days, per-process); installed but `pmlogger` inactive; bcc PMDA without kernel headers; `-t` interval in `control.d` | Passed (fixtures; `rpm`/`systemctl` simulated) |
| *(v1.3)* PCP check on a host without `rpm` or PCP (no errors; status `absent`); full playbook run; report section, `pcp.csv`, `summary.json`; Python 3.6 compatibility; ansible-lint | Passed |
| *(v1.3)* **PCP check on real RHEL 8 hosts with and without `pcp-zeroconf`** | **To do** |
| *(v1.4)* Geneos role, tarball method, two instances (created `geneos` user; existing `tomcat` user with per-instance listen IP), TLS and Self-Announcing setup file: units, command lines, file ownership and isolation between instances; second run changes nothing; `--check` on a fresh host changes nothing; RPM binary-path discovery logic | Passed (non-RHEL test host, fake Netprobe binary, service start disabled) |
| *(v1.4)* `ansible-lint` production profile, all three playbooks | Passed |
| *(v1.4)* **Geneos role on RHEL 8 UAT with the real RPM: service start, Gateway connection (classic and Self-Announcing), TLS, app-user instance reading hsperfdata via Toolkit** | **To do** |

## 11. Acceptance criteria (phase 1)

1. The assessment completes against all `java_app` hosts in UAT and production with no changes made
   (confirmed by `changed` counts limited to controller-side tasks).
2. Every running JVM on each host appears in `jvms.csv` with heap and GC metrics, or with an explicit
   "GC metrics unavailable" finding.
3. Findings are reviewed against an independent check (e.g. `jstat -gcutil`, `sar`, `df`) on at least three hosts.
4. The tuning playbook applies cleanly in UAT, is idempotent on a second run (0 changed), and the rollback
   procedure has been exercised once.
5. Runtime for the full fleet is ≤ sample window + 2 minutes.
6. *(v1.1)* Every JVM process on the test hosts is discovered, including at least one not started by
   systemd, and each has a unique label.
7. *(v1.1)* For three sample JVMs, the outbound dependencies in `connections.csv` agree with `ss -tanp`
   taken at the same time, and the dependency report identifies the RabbitMQ cluster nodes by inventory name.
8. *(v1.1)* Probe CPU time stays below 2% of one vCPU over the sample window on a host with 1,000+ sockets.

## 12. Roadmap

| Phase | Content |
|---|---|
| 2 | **RabbitMQ:** memory/disk alarms and watermark headroom, queue depth growth, fds/sockets/Erlang processes, node size parity. **Liberator:** sessions, subscriptions, egress at peak, socket and backlog limits, per-core CPU. Role-specific tuned profiles (`network-latency` for Liberator). |
| 2a | **Continuous collector** (in parallel with phase 2): build `spot-agent` in milestones M1–M5 ([spot-agent-specification.md](spot-agent-specification.md) §7); write and build the `spot_agent` and `spot_prometheus` roles; extend the Spot report with long-term rollups and the report-based forecast. Keep PCP as the base host-metrics source (pilot on two UAT Java hosts). |
| 2b | **Geneos integration:** confirm coverage with the monitoring team (background analysis §8.6 questions); deploy app-user Netprobe instances with `geneos_netprobe`; implement FR-22 (`--format geneos`) and hand the Gateway team a Toolkit sampler include; read Gateway Hub / ITRS Analytics history into the Spot report. |
| 3 | Continuous connection logging with eBPF (`bcc-tools` `tcpconnect`/`tcpaccept`, or PCP `pmdabcc`) for complete per-PID dependency and short-lived connection capture. Continuous metrics: `rhel-system-roles.metrics` (PCP) fleet-wide or node_exporter + JMX exporter + `rabbitmq_prometheus`; days-to-full and trend dashboards; alert rules on saturation signals. |
| 4 | Capacity forecasting from history (`predict_linear`), N+1 cluster checks, RHEL 9 support for new capacity. |
