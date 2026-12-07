# spot-agent – Specification

| | |
|---|---|
| **Status** | Draft v0.1 – **nothing implemented** |
| **Date** | 2026-12-06 |
| **Author** | Sanjay (with Claude) |
| **Related** | [Specification](specification.md) (§2.1, FR-22 – FR-32) · [Background analysis](background-analysis.md) §8, §10 D16–D23 · [Session log](session-log.md) |

`spot-agent` is the continuous collector for Spot. This document is its requirements specification.
Items marked **Proposed** are my suggestions, made to give the draft a complete shape; they are not
decisions and are listed again in §10 for confirmation.

**Change log**

| Version | Date | Change |
|---|---|---|
| 0.1 | 2026-12-06 | Initial draft from decisions D16 – D23 |

---

## 1. Purpose and decisions it implements

The Ansible assessment is a snapshot (background analysis §7). Capacity decisions need continuous data.
`spot-agent` collects that data on each host and makes it available to the store and alerting layer of the
environment.

| Decision | What it means for the agent |
|---|---|
| D16 / D19 | Written in **Go**; runs as the **JVMs' own user**; no root and no root daemon |
| D18 | JVM heap and GC come from **hsperfdata**, never JMX, `jcmd` or attaching to the JVM |
| D20 | Where Geneos is absent, the agent plus PCP replaces its **collection**; where present, the agent only fills gaps |
| D21 | **No alerting in the agent.** Alerting is Prometheus/Alertmanager (test, development) or Geneos (production) |
| D22 | Spot deploys Prometheus and Alertmanager where they do not exist (separate role, §9) |
| D23 | The agent keeps **no long-term history**. Prometheus keeps 2 weeks (4 at most); long-term rollups come from the Spot report stage. Connection data is exported as **aggregates only** |
| D24 | **Production also needs the agent.** Netprobe alone does not supply the data Spot needs there (JVM heap/GC from hsperfdata, connection aggregates), so the agent runs in Production alongside Geneos |

### 1.1 Environments

| Environment | Consumer of the agent's data | Agent mode |
|---|---|---|
| Test, development | Prometheus (Spot-deployed unless one exists) | Daemon, `/metrics` endpoint |
| Production | ITRS Geneos (Netprobe Toolkit sampler) | One-shot, `--format geneos` (FR-22). The agent is **required** in Production (D24), so M4 is a committed milestone |

The same binary and the same collectors serve both; only the output differs.

### 1.2 Out of scope

- Alerting, dashboards, long-term storage, forecasting (other components).
- Anything that needs root: eBPF network accounting, conntrack entries, other users' JVMs, very short-lived
  connections. These stay with PCP's bcc PMDA, where approved (analysis §8.5).
- JMX, `jcmd`, `jstat`, `jmap`, signalling or attaching to a JVM.
- Changing any host or JVM configuration.
- Threshold findings (these remain in the Ansible assessment and, in production, in Gateway rules).

### 1.3 Supported JVMs

**Java 8 through 21** (OpenJDK as shipped for RHEL 8: 8, 11, 17, 21). The estate runs a mix, so one agent build
must read all of them. Items that differ between versions and must be handled and tested, not assumed:

| Area | Versions affected | Handling |
|---|---|---|
| Collector set | CMS exists in 8 and 11 (removed in 14); G1, Parallel and Serial throughout; ZGC from 11 (production use from 15, generational in 21); Shenandoah in some builds | Collector names come from the counters present, not a fixed list; `heap_max` falls back to `-Xmx` where generation counters are absent (spec §5.4) |
| Counter names and layout | 8 versus 9 and later (module system, unified logging) | Parser tolerates missing counters and records which were absent; `spot_jvm_gc_metrics_available` reports partial data |
| Container awareness | 8 before 8u191 | Memory and CPU limits are read from cgroup files, not from JVM counters |
| `/tmp` location and `hsperfdata` naming | All | Search `/proc/<pid>/root/tmp` first, then `/tmp`; match by `NSpid` for containers |

The hsperfdata header (magic `0xCAFEC0C0`, major version 2) is the same across these versions; the parser must
check it and fail soft on an unknown version (AGT-NFR-6). The version table above is my understanding of the
differences and is **to be validated** against real JVMs (§8).

## 2. Requirements

Numbering continues from the main specification (FR-22 is the Geneos Toolkit output).

### 2.1 Functional

| ID | Requirement |
|---|---|
| FR-23 | **Run unprivileged** as the application user whose JVMs it observes. It must start and work with no capabilities and refuse to start as root unless `allow_root: true` is set (§6). |
| FR-24 | **Discover JVMs** owned by that user, as the assessment does: process whose `exe` is `java`, or that maps `libjvm.so`; label each JVM from `-D` properties, systemd unit, or working directory (spec §5.8). Re-scan every `discovery_interval` (default 60 s) so restarts and new JVMs are picked up. |
| FR-25 | **JVM metrics:** heap and non-heap use and capacity, generation sizes, GC counts and times, metaspace, threads, uptime, from hsperfdata; RSS, swap, CPU time, open fds and fd limit from `/proc/<pid>`. Definitions follow spec §5.4 exactly. |
| FR-26 | **JVM disk I/O** from `/proc/<pid>/io` (spec §5.9), exported as counters. |
| FR-27 | **Connection aggregates per JVM** (spec §5.10): TCP connection counts by state and direction; counts by **service label** (port label) and direction; listen ports; send and receive queue backlog totals; `CLOSE_WAIT` count. **No per-peer series, and no IP addresses, in the metrics.** |
| FR-28 | **Host metrics** (optional collector, §4.2): CPU, load, memory, swap, per-device disk, NIC, TCP retransmits, filesystems, from world-readable `/proc` and `/sys`, so test and development hosts need neither PCP nor node_exporter. |
| FR-29 | **Prometheus endpoint** (daemon mode): text exposition format at `/metrics`, served from values cached by the sampler; a scrape must never trigger collection work (§5). |
| FR-30 | **Geneos mode** (one-shot): `spot-agent once --format geneos` prints Toolkit CSV for JVM, host and connection-aggregate dataviews, with a collection time short enough for Toolkit sampling (5–10 s). Satisfies FR-22 for the agent. |
| FR-31 | **Self-monitoring:** export agent version, uptime, collector durations, last-success timestamps, error counts, and series count, so a silent agent is detectable (§5.3). |
| FR-32 | **Deployed by Ansible** through an opt-in role (`spot_agent`, variable prefix `jagent_`), one systemd unit per instance, following the `geneos_netprobe` pattern (§9). Real UAT on RHEL 8 is required before production use. |

### 2.2 Non-functional

| ID | Requirement |
|---|---|
| AGT-NFR-1 | **Read-only and safe for the JVM.** Never signal, attach to, pause or write to a JVM or its hsperfdata; open files read-only. |
| AGT-NFR-2 | **Overhead.** Under 1% of one vCPU and under 50 MB RSS with 20 JVMs and 2,000 sockets on the host (**Proposed** budget; measured in §8). |
| AGT-NFR-3 | **Single static binary.** `CGO_ENABLED=0`, linux/amd64, no runtime, libraries or interpreter on the host; works on RHEL 8 (glibc 2.28) with no dependency. |
| AGT-NFR-4 | **Standard library only** (**Proposed**): the exposition format, hsperfdata parser and `/proc` parsers are small, and avoiding third-party modules shortens supply-chain approval. Same principle as the probe's stdlib-only rule. |
| AGT-NFR-5 | **Bounded cardinality.** Total series per instance is capped (`max_series`, default 5,000); exceeding it drops the lowest-priority series and raises `spot_agent_series_dropped`. |
| AGT-NFR-6 | **Fail soft.** A failing collector reports an error metric and stale-ness; it does not stop other collectors or the endpoint. A JVM with unreadable hsperfdata appears with `spot_jvm_gc_metrics_available 0`. |
| AGT-NFR-7 | **Parity with the assessment.** For the same JVM and window, the agent's values match the probe's within the tolerances in §8. The two implementations share definitions (spec §5.4), not code. |
| AGT-NFR-8 | **Connection data is sensitive** (spec NFR-10). Peer addresses are never exported; the agent contacts no remote endpoint and does no DNS. |
| AGT-NFR-9 | **Time-bounded collectors.** Every collector has a deadline; one slow `/proc` read cannot stall sampling. |

## 3. Architecture

```
 RHEL 8 host
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ spot-agent@<instance>   (systemd unit, User=<app user>)                   │
 │                                                                          │
 │  discovery ──▶ per-JVM collectors ──▶ in-memory snapshot (cache)         │
 │   /proc/<pid>   hsperfdata, /proc/<pid>/{status,stat,io,fd,limits}       │
 │                 sockets: /proc/<pid>/fd + /proc/<pid>/net/tcp*           │
 │  host collector (optional) /proc/stat, meminfo, diskstats, net/dev …     │
 │                                                                          │
 │   daemon mode ──▶ HTTP  /metrics   ◀── Prometheus scrape (test, dev)     │
 │   once mode   ──▶ stdout Toolkit CSV ◀── Netprobe sampler (production)   │
 └──────────────────────────────────────────────────────────────────────────┘
```

- **Sampler** runs every `interval` (default 15 s), reads all collectors, and swaps in a new immutable snapshot.
- **HTTP handler** only renders the latest snapshot. A scrape costs formatting time, not collection time.
- **One instance per application user** per host, because a non-root process can only read its own user's
  `/proc/<pid>/io`, `fd` and hsperfdata. A host with JVMs under two users runs two instances.
- Counters are exported as counters, so rates are computed by the consumer. The agent does not compute
  window rates (unlike the probe).

### 3.1 Repository layout (**Proposed**)

```
spot-agent/                       Go module (go.mod, no third-party requirements)
  cmd/spot-agent/main.go          flags, config, daemon/once modes
  internal/discovery/             JVM discovery, labels
  internal/hsperf/                hsperfdata parser (magic 0xCAFEC0C0)
  internal/procfs/                /proc and /sys readers
  internal/collect/               host, jvm, disk, conn collectors
  internal/expose/                Prometheus text format, Toolkit CSV
  testdata/                       captured /proc trees and hsperfdata files
roles/spot_agent/                 Ansible deployment role (§9)
spot_agent.yml                    playbook entry point
```

## 4. Collectors

### 4.1 Data sources

Same sources as the probe (spec §5.3), restricted to what a non-root user can read:

| Collector | Source |
|---|---|
| Discovery | `/proc/<pid>/{exe,maps,cmdline,cwd,cgroup,status}` for processes whose `Uid` equals the agent's user |
| JVM heap/GC | `/proc/<pid>/root/tmp/hsperfdata_<user>/<nspid>` (or `/tmp/hsperfdata_<user>/<pid>`), parsed in-process |
| JVM process | `/proc/<pid>/{status,stat,fd,limits}` |
| JVM disk I/O | `/proc/<pid>/io` |
| JVM sockets | `/proc/<pid>/fd` socket inodes matched to `/proc/<pid>/net/{tcp,tcp6}` |
| Host | `/proc/{stat,loadavg,meminfo,vmstat,diskstats,net/dev,net/snmp,mounts}`, `/sys/class/net/*/speed`, `statfs` |

### 4.2 Host collector ownership

Host metrics are the same for every instance on a host. Only the instance with `host_metrics: true`
runs the host collector, so two instances never export duplicate host series. The role sets it on exactly one
instance per host (**Proposed**; confirm in §10). On a host that already runs PCP's `pmproxy` or another
exporter, the host collector may be turned off.

### 4.3 Connection throughput

The probe uses `ss -tine` for per-socket byte counts (spec §5.10). For a daemon sampling every 15 s,
spawning `ss` is costly with thousands of sockets. **Proposed:** version 1 delivers connection **counts and
queues only** (from `/proc/<pid>/net/tcp*`, no exec); throughput bytes follow in a later milestone using
netlink `sock_diag` from Go (no exec, no root), with the lower-bound caveat of spec §5.4.

## 5. Interfaces

### 5.1 Prometheus endpoint

| Item | Value |
|---|---|
| Path | `/metrics` (and `/healthz` returning 200 when the last sample is younger than `3 × interval`) |
| Listen | `listen` setting, default `:9877` (**Proposed**; confirm the port is free and approved) |
| Access control | `allow_from` list of scraper addresses (default: none, so the endpoint refuses everything until set); optional TLS and basic auth settings |
| Format | Prometheus text exposition 0.0.4 |

### 5.2 Metric catalogue (**Proposed**)

All names begin `spot_`. JVM series carry labels `jvm` (the label from FR-24), `user`, and `unit` where known.
Host identity comes from Prometheus's own `instance`/target labels, not from the agent.

| Metric | Type | Notes |
|---|---|---|
| `spot_jvm_heap_used_bytes`, `spot_jvm_heap_max_bytes` | gauge | `heap_max` per spec §5.4 |
| `spot_jvm_heap_old_used_bytes` | gauge | with `old_max`; the old-floor proxy is a consumer calculation (`min_over_time`) |
| `spot_jvm_nonheap_used_bytes`, `spot_jvm_metaspace_used_bytes` | gauge | |
| `spot_jvm_gc_collections_total`, `spot_jvm_gc_seconds_total` | counter | label `collector` |
| `spot_jvm_uptime_seconds`, `spot_jvm_threads` | gauge | |
| `spot_jvm_rss_bytes`, `spot_jvm_swap_bytes` | gauge | |
| `spot_jvm_cpu_seconds_total` | counter | utime + stime |
| `spot_jvm_open_fds`, `spot_jvm_fd_limit` | gauge | |
| `spot_jvm_disk_read_bytes_total`, `spot_jvm_disk_write_bytes_total` | counter | spec §5.9 definitions |
| `spot_jvm_tcp_connections` | gauge | labels `state`, `direction` |
| `spot_jvm_tcp_connections_by_service` | gauge | labels `service`, `direction`; `service` from port labels, else `other` |
| `spot_jvm_tcp_send_queue_bytes`, `spot_jvm_tcp_recv_queue_bytes` | gauge | totals across the JVM's sockets |
| `spot_jvm_tcp_listen_ports` | gauge | count only; the port list is in the assessment |
| `spot_jvm_gc_metrics_available` | gauge | 0 or 1 (AGT-NFR-6) |
| `spot_host_cpu_seconds_total` | counter | label `mode` |
| `spot_host_load1`, `spot_host_memory_*_bytes`, `spot_host_swap_*` | gauge | `MemAvailable` etc. |
| `spot_host_vmstat_pswpin_total`, `..._pswpout_total` | counter | |
| `spot_host_disk_*` | counter | per block device: bytes, ops, io time, per spec §5.9 |
| `spot_host_net_*_bytes_total`, `spot_host_tcp_retrans_segs_total`, `spot_host_tcp_out_segs_total` | counter | per interface, and host-wide TCP |
| `spot_host_fs_*_bytes`, `spot_host_fs_inodes_*` | gauge | per mount |
| `spot_agent_info` | gauge | labels `version`, `go_version`; value 1 |
| `spot_agent_collect_duration_seconds`, `spot_agent_last_success_timestamp_seconds` | gauge | label `collector` |
| `spot_agent_errors_total`, `spot_agent_series`, `spot_agent_series_dropped` | counter / gauge | |

### 5.3 Detecting a silent agent

Prometheus's own `up` metric covers "cannot scrape". `spot_agent_last_success_timestamp_seconds` covers
"scrape works but sampling is stuck". The example alert rules (§9) include both.

### 5.4 Geneos Toolkit output

`spot-agent once --format geneos` writes Toolkit CSV: first row the column headers, one row per JVM (and per
device or interface), headline rows for host totals. Row names are unique (`label` + user). No findings are
computed (D21); threshold rules live in the Gateway.

### 5.5 Configuration

Per instance, `/etc/spot-agent/<instance>.yml` (**Proposed** format):

```yaml
instance: tomcat            # names the unit and the state directory
interval: 15s
discovery_interval: 60s
listen: ":9877"
allow_from: ["10.20.0.5"]   # Prometheus server(s)
host_metrics: false         # true on one instance per host
label_properties: [app.name, service.name]   # -D properties, as jcap_label_properties
port_labels: { 61616: activemq, 5672: rabbitmq }   # as jcap_port_labels
max_series: 5000
```

`label_properties` and `port_labels` use the same meaning as the assessment's variables, and the role
renders both from the same inventory data, so labels are identical in the report and in metrics.

## 6. Security

- Runs as the application user; refuses to start as uid 0 unless `allow_root` is set (for dedicated
  test hosts only).
- systemd hardening in the unit: `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`,
  `PrivateTmp=no` (the agent must see the real `/tmp/hsperfdata_*`), `ReadWritePaths` limited to the state
  directory, `RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`, `MemoryMax`, `CPUQuota`, `Nice`.
- The endpoint answers only addresses in `allow_from`; optional TLS and basic auth.
- Metrics contain no peer IP addresses, command lines, environment variables or `-D` values other than the
  configured label properties (command lines can contain secrets; spec §6).
- Binary integrity: published with a SHA-256 checksum; the role verifies it before install. Signing is
  **Proposed** and depends on the approval process (§10).

## 7. Delivery milestones (**Proposed**)

| Milestone | Content | Delivers |
|---|---|---|
| M1 | Discovery, hsperfdata parser, JVM process metrics, `/metrics`, self-monitoring, config, systemd unit | Heap/GC/CPU/RSS/fd history in test and development; replaces the probe's snapshot for those series |
| M2 | Host collector, per-JVM disk I/O, per-device disk | Host and disk series without PCP or node_exporter |
| M3 | Connection counts, queues and service aggregates | `CLOSE_WAIT`, backlog and service-count series |
| M4 | `once --format geneos` | Production Toolkit sampler (FR-22) |
| M5 | `sock_diag` throughput (lower bound) | Per-JVM network throughput |
| Ansible | `spot_agent` role alongside M1; `spot_prometheus` role (D22) before the first test/dev rollout | |

## 8. Testing

| Test | Method |
|---|---|
| hsperfdata parser | Unit tests on captured files from **every supported major version (8, 11, 17, 21)**, and from at least one non-LTS release between them if one is in use; G1, Parallel and Serial on each, CMS on 8 and 11, ZGC on 11, 17, 21; ZGC expected to fall back to `-Xmx` (as the probe does). Captured files live in `testdata/` |
| Version matrix (live) | Run the agent against a live JVM of each version and collector in the same matrix, comparing heap, GC counts and times, and thread counts with `jstat -gc`/`jcmd` run by the tester (the agent itself never uses them) |
| `/proc` parsers | Unit tests on captured trees in `testdata/` (no RHEL needed), including IPv6 sockets and namespaced PIDs |
| Exposition format | `promtool check metrics` on every release; unit test that no series exceeds `max_series`; a test that no metric label contains an IP address |
| **Parity with the probe** | Run the agent and `java_capacity_probe.py` against the same live JVMs; heap, GC, RSS, fd values within 1%; CPU seconds and disk bytes within 5%; connection counts equal at the same instant (AGT-NFR-7) |
| Connection aggregates | Compare with `ss -tanp` for the same pid, as spec §10 does for the probe |
| Overhead | 20 JVMs, 2,000 sockets: agent CPU and RSS against AGT-NFR-2 |
| Fail-soft | Remove read permission on one hsperfdata file; kill a JVM during a sample; stall a collector; confirm the others and `/metrics` keep working |
| Idempotent deployment | `spot_agent` role: second run `changed=0`, as `tests/geneos/run.sh` does for Netprobe |
| **UAT on RHEL 8** | **To do:** real hosts, real JDKs, two application users on one host, a Prometheus scrape across the network, the Toolkit sampler with a Netprobe |

## 9. Related components (separate specifications to write)

| Component | Purpose | Decision |
|---|---|---|
| `spot_agent` Ansible role (`jagent_`) | Deploy the binary, config and unit, one per application user | FR-32 |
| `spot_prometheus` Ansible role (`jprom_`) | Deploy Prometheus and Alertmanager in test/dev: scrape targets from the inventory, 2-week retention with time and size caps, example alert rules, Alertmanager routing | D22, D23 |
| Alert rule set | Saturation rules over the agent's metrics (GC overhead, swap-in, fd use, disk filling, `CLOSE_WAIT`, stale agent) | D21 |
| Rollup and forecast stage | Spot report stage queries Prometheus (`query_range`) for daily peaks, p95 and averages per host and JVM, stores the rollup long term, and projects growth in the report | D21, D23 |
| FR-22 probe `--format geneos` | The probe-side Toolkit output; the agent's `once` mode (FR-30) covers the same need for production, so FR-22 may be dropped | D20 |

## 10. Open items

| # | Question | Proposed answer |
|---|---|---|
| 1 | Default listen port | `9877`; needs a free-port check and firewall approval |
| 2 | Which instance runs the host collector when several users share a host | One, set by the role (§4.2) |
| 3 | Go toolchain and module approval; where the binary is built and by whom | No third-party modules (AGT-NFR-4); built in CI, checksummed |
| 4 | Distribution: tarball copied by Ansible, or an RPM in an internal repository | Tarball first; RPM if the repository process requires it |
| 5 | Binary signing | Depends on the approval process |
| 6 | Endpoint authentication: IP allow-list only, or TLS and basic auth as well | Allow-list required; TLS and auth optional |
| 7 | ~~Does production need the agent at all?~~ **Decided (D24): yes.** Still open: does Production also run daemon mode with `/metrics` (for example for the rollups), or only the Toolkit one-shot mode? | Toolkit one-shot only, unless the rollups need Prometheus-format data there |
| 8 | Series budget (`max_series`) and scrape interval against Prometheus disk | 5,000 series and 15 s; recalculate once host and JVM counts are known |
| 9 | Who produces long-term rollups and where they are stored (session log Q4) | The Spot report stage, stored under `reports/` or an agreed share |
| 10 | Should the agent export JVM findings-like gauges (for example `old_floor`) or leave them to consumers | Leave them to consumers |
