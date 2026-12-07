# Spot – Background Analysis: Compute Capacity of the RHEL 8 Application Fleet

| | |
|---|---|
| **Status** | Draft v1.5 (v1.1: §5.4, D10–D14; v1.2: §7 tool suitability, §8 collector-agent review; v1.3: §8.4 same-user agent, §8.5 privilege and PCP matrix; v1.4: §8.6 ITRS Geneos, Geneos column; v1.5: §8.6.1–§8.6.4 JMX risks and the hsperfdata approach, D18) |
| **Date** | 2026-12-05 |
| **Author** | Sanjay (with Claude) |
| **Related** | [Specification](specification.md), [README](../README.md) |

---

## 1. Problem statement

A fleet of Linux servers managed with Ansible hosts three classes of workload:

1. **Java application services** – business-critical, highest priority
2. **A RabbitMQ cluster** – messaging backbone between services
3. **Caplin Liberator** – real-time streaming of market data and trade updates to clients

The open question is: **does the fleet have enough compute resources for current usage?**
That means enough CPU, memory, network I/O and disk space. If not, what should be done about it?

The question cannot be answered from inventory data (vCPU count, RAM size) alone. It needs measurements
of how much of each resource the services actually use, and how close each host is to the point where
performance degrades. That has to be measured at peak, not on average.

## 2. Environment

| Aspect | Detail |
|---|---|
| Operating system | Red Hat Enterprise Linux 8 |
| Configuration management | Ansible (existing inventory, roles and F5/DNS automation) |
| Java runtime | OpenJDK as shipped by RHEL 8 (8, 11, 17, 21 available via AppStream) |
| Messaging | RabbitMQ cluster (Erlang VM) |
| Real-time delivery | Caplin Liberator (C-based streaming server, many long-lived client connections) |
| Load balancing | F5 in front of horizontally scaled services |
| Business context | Investment bank: load is bursty and driven by market events (open, close, volatility) |

## 3. Approach to answering the question

### 3.1 Utilisation is not enough – measure saturation

A host at 60% CPU may be fine, or it may be dropping work because one core is pinned. A JVM using 80% of
its heap may be healthy (lots of short-lived garbage) or about to fail (live data set close to `-Xmx`).
The analysis therefore looks at three things for each resource, following the USE method:

- **Utilisation** – how busy the resource is (CPU %, memory used, NIC throughput, disk used)
- **Saturation** – work that is queued or delayed (run queue, swapping, GC time, TCP retransmits, CPU steal)
- **Errors** – failures caused by exhaustion (OOM kills, NIC drops, conntrack overflow, fd limits hit)

Saturation and error signals are what indicate a real capacity shortfall. Utilisation tells you how much
headroom is left.

### 3.2 Size for peak, not average

Trading workloads are bursty. A volatile market open can multiply Liberator fan-out and message rates
several times over within minutes. Capacity must be judged against the **worst observed peak**, with
headroom on top:

- Target **≤ 60–70% utilisation at peak** for CPU and network.
- Clusters must survive the **loss of one node (N+1)** without hitting RabbitMQ alarms or Liberator
  session limits.
- Measurements taken during quiet periods understate the problem and must not be used for sizing.

### 3.3 Snapshot first, then trend

Two complementary data sources are needed:

| Source | Answers | Limitation |
|---|---|---|
| **Point-in-time assessment** (built in this project) | "Where does every host stand right now, against consistent thresholds?" Covers the whole fleet in one run. | Only reflects the sample window. |
| **Continuous metrics history** (PCP / sysstat / Prometheus) | "How has usage trended over 30–90 days? When will we run out?" | Needs collection to be in place before the data exists. |

The snapshot gives an immediate fleet-wide picture and a prioritised list of problems. The history
confirms trends before money is spent on hardware.

## 4. Resource-by-resource analysis

### 4.1 CPU

| Signal | Meaning | Indicative threshold |
|---|---|---|
| Utilisation (user+system) | Headroom | Sustained > 70% at peak |
| Load average ÷ vCPUs | Run-queue depth (threads waiting for CPU) | > 1.0 per vCPU |
| `%steal` | Hypervisor is withholding CPU from the VM | > 5% |
| `%iowait` | CPU idle waiting on disk | > 10% |
| Single core pinned while others idle | Single-threaded bottleneck (e.g. Liberator fan-out thread) | Per-core view needed |

For Java services, high CPU is often a symptom of **GC pressure** rather than real demand. GC overhead
should be checked before adding vCPUs.

### 4.2 Memory

| Signal | Meaning | Indicative threshold |
|---|---|---|
| `MemAvailable` | Headroom including reclaimable cache | < 15–20% of RAM |
| Swap-in activity (`si`, `pswpin`) | Memory over-committed and in active use | Any sustained activity |
| OOM-killer events | Exhaustion | Any |
| Σ JVM max heap × ~1.3 vs RAM | Would the host fit if every JVM grew to `-Xmx`? | > 80% of RAM |

**JVM memory is more than the heap.** A JVM's process footprint is heap + metaspace + thread stacks +
direct/NIO buffers + code cache + GC structures. A rule of thumb is to allow 25–30% above `-Xmx`, plus
memory for the OS and page cache. A JVM host must never swap: a swapped heap turns millisecond GC pauses
into multi-second stalls.

**Heap usage alone is misleading.** The meaningful measure is the **old-generation occupancy after
GC** (the live data set). If it is consistently above ~70% of the maximum, or keeps rising, the heap
is either too small or there is a leak.

### 4.3 Network I/O

| Signal | Meaning | Indicative threshold |
|---|---|---|
| NIC throughput vs link speed | Bandwidth headroom | > 60–70% at peak |
| TCP retransmit % | Loss or congestion on the path | > 1% |
| NIC errors / drops / ring overruns | Interface or driver saturation | Any increase |
| Conntrack table usage | New connections silently dropped when full | > 70% |
| Listen backlog overflows | Connection bursts not being accepted | Any |

Liberator is usually **network- and connection-bound** before it becomes CPU-bound. Egress bandwidth
scales roughly with *subscribers × subjects × update rate*.

### 4.4 Disk

| Signal | Meaning | Indicative threshold |
|---|---|---|
| Space used per filesystem | Headroom | > 80% |
| Inodes used | Exhaustion by many small files | > 80% |
| Days-to-full at current growth | Forecast | < 30 days |
| `iostat` await / %util | I/O saturation | Await well above device baseline |

The common causes of disk exhaustion on these hosts are application logs, GC logs, heap dumps and
RabbitMQ's message store. RabbitMQ's default `disk_free_limit` is far too low for production. When the
disk alarm trips, the broker blocks all publishers, which looks like an application outage.

## 5. Workload-specific considerations

### 5.1 Java application services (priority 1)

- Every JVM should have an **explicit heap size**. Without `-Xmx` or `MaxRAMPercentage` the JVM
  silently takes 25% of host RAM, so sizing is accidental.
- Key health indicators: old-gen floor, GC overhead (% of time in GC), full-GC frequency, metaspace,
  thread count, file descriptors, RSS and any swapped pages.
- Diagnosability: GC logging (`-Xlog:gc*` with rotation) and `-XX:+HeapDumpOnOutOfMemoryError`
  pointed at a volume large enough to hold a full dump.
- Services still on **Java 8** pay a footprint and GC-efficiency penalty. OpenJDK 17/21 (both on
  RHEL 8) bring better G1 and ZGC, which is often cheaper than adding hardware.

### 5.2 RabbitMQ (phase 2)

- Memory high watermark (default 0.4 or 0.6 of RAM depending on version) and `disk_free_limit`.
  Either alarm blocks publishers.
- Queue depth growth means consumers are too slow. That is a consumer capacity problem, not a
  broker one.
- File descriptors, sockets and Erlang process counts versus their limits.
- Cluster nodes should be identically sized; persistent and quorum queues need fast disk.

### 5.3 Caplin Liberator (phase 2)

- Concurrent sessions, subscriptions and update rates; egress bandwidth at market open.
- File descriptor limits, `somaxconn`, SYN backlog, ephemeral port range, conntrack.
- Per-core CPU, because fan-out threads can pin individual cores.

### 5.4 Attributing resource use to individual JVMs

Several JVMs often share a host, so host-level figures alone can't show which service is responsible.
The analysis covered how each resource can be attributed to a single JVM on RHEL 8 without changing
or attaching to it:

| Resource | Per-JVM source | Quality |
|---|---|---|
| CPU | `/proc/<pid>/stat` utime+stime | Exact |
| Memory | `/proc/<pid>/status` (RSS, swap) and hsperfdata (heap, GC, metaspace) | Exact |
| Disk I/O | `/proc/<pid>/io` `read_bytes` / `write_bytes` | Good: counts I/O that reaches storage. Page-cache hits are excluded, and some writes are flushed later by the kernel |
| Disk space | Not attributable per process; per filesystem, plus the filesystems holding each JVM's GC logs and heap-dump path | Indirect |
| Network: who it talks to | the JVM's socket fds matched to `/proc/<pid>/net/tcp*` | Exact for connections open when sampled |
| Network: how much | Linux has no per-process byte counters. Sum `ss -ti` per-socket `bytes_acked`/`bytes_received` for the JVM's sockets | Lower bound: misses connections opened and closed between samples, and UDP |

**JVMs not run by systemd.** Discovery scans `/proc` for any process whose executable is `java`, so it
doesn't depend on systemd. Two gaps were found:

- JVMs launched by a differently named executable (Tomcat under `jsvc`, vendor native launchers) are
  missed. Detecting a loaded `libjvm.so` closes this gap.
- JVMs with the same main class (e.g. several Tomcats) can't be told apart. This needs labels based on
  `-D` properties and the working directory.

systemd `LimitNOFILE` drop-ins don't reach these JVMs. Their limits come from `/etc/security/limits.d`
(via PAM) or from `ulimit` in the start script. A JVM started from a login session also stays in that
session's cgroup after logout, which is how it can be recognised even when its parent has become PID 1.

**Connection mapping.** A JVM's network dependencies can be listed by reading its sockets in `/proc`. That
covers listening ports, inbound clients, outbound peers (RabbitMQ, databases, other services, external
endpoints), TCP states and queue backlogs, with no packet capture. Beyond capacity, this gives:

- a **service dependency map** for the fleet
- an **egress inventory** for security review (unexpected outbound peers, checking firewall rules against reality)
- early signs of trouble: CLOSE_WAIT build-up (connection leak), persistent send-queue backlog
  (slow peer or network), TIME_WAIT churn (no connection pooling), ephemeral-port exhaustion towards a
  single destination

A snapshot can't see short-lived connections or UDP flows, and inbound clients behind the F5's SNAT show
as the F5. Complete per-process connection logging needs eBPF (`bcc-tools`), which belongs with continuous
monitoring rather than the read-only assessment.

## 6. RHEL 8 platform findings

| Area | Finding | Implication |
|---|---|---|
| Metrics tooling | **PCP** (Performance Co-Pilot) is Red Hat's supported metrics stack, with an Ansible system role (`rhel-system-roles.metrics`). `sysstat` samples every **10 minutes** by default and keeps **28 days**. | Use PCP for history. Shorten the sysstat interval to 1 minute to catch trading spikes. |
| Process limits | `/etc/security/limits.conf` **does not apply to systemd services**. | `LimitNOFILE` must be set with a systemd unit drop-in for every Java, RabbitMQ and Liberator service. |
| tuned | VMs default to the `virtual-guest` profile. | Apply role-specific profiles: `throughput-performance` for Java/RabbitMQ, `network-latency` for Liberator. |
| Transparent Huge Pages | Default is `always`. | Can cause latency spikes and memory bloat in JVMs. Set it to `madvise`. |
| Swap | `vm.swappiness` defaults to 30 on `virtual-guest`. | Use 10 on JVM hosts and alert on any swap-in. |
| journald | Without `/var/log/journal` the journal lives in `/run`, i.e. in RAM. | Cap `RuntimeMaxUse` / `SystemMaxUse`. |
| Filesystems | XFS on LVM is the default. XFS can grow online but **cannot shrink**. | Keep unallocated space in the volume group, grow with `lvextend -r`, and separate logs, dumps and RabbitMQ data into their own LVs. |
| Python | `platform-python` 3.6 is always present. ansible-core 2.17+ no longer supports Python 3.6 on managed nodes. | Tooling that must run everywhere should not depend on target-side Ansible modules. Module-based roles need python3.9+ on targets or ansible-core ≤ 2.16. |
| Lifecycle | RHEL 8 has been in Maintenance Support since mid-2024; that phase ends in 2029. | New capacity should be considered for RHEL 9 rather than extending the RHEL 8 footprint. |

## 7. Is Ansible the right tool?

The core question, *is there enough capacity for current usage?*, is about **trends and peaks over weeks**.
Ansible is a configuration and orchestration tool. It is a good fit for part of the problem and a poor fit for the rest.

| Need | Fit | Reason |
|---|---|---|
| Fleet-wide point-in-time snapshot | Good | Already used for the fleet; agentless; no new software on production hosts; one consistent rule set across all hosts in one run. |
| Configuration audit (heap flags, GC logging, fd limits, THP, tuned, journald) | Very good | Checking configuration facts consistently across many hosts is what Ansible is for. |
| Remediation (tuning) | Very good | Idempotent, `--check --diff`, rolling `serial`, version-controlled. |
| Deploying and configuring monitoring agents (PCP, exporters, sysstat interval) | Very good | Ansible as the control plane for the collectors. Red Hat ships a role for PCP. |
| Trends over weeks; forecasting "when do we run out?" | Poor | No time-series storage; history would be rebuilt from CSV files. |
| Catching the real peak | Poor | A 30–60 s sample can miss a spike minutes later. |
| Alerting (swap-in, GC overhead, disk filling, broker alarms) | Unsuitable | Needs continuous evaluation, not a scheduled playbook. |
| Short-lived connections; complete dependency map | Unsuitable | Needs continuous capture (eBPF). |

**Costs specific to Ansible here:**
- Every run is a privileged script fanned out over SSH to production. It's read-only, but it may still
  count as a privileged scheduled job for change approval.
- Each host is held for the whole sample window, and concurrency is bounded by `forks`.
- Results are files, so comparing runs means managing report directories.

**Conclusion.** Ansible should be the **control plane**: snapshot assessment, configuration audit,
remediation, and deployment of collectors. **Continuous measurement** (history, true peaks, alerting,
connection capture) needs a collector running on the hosts. Sizing decisions should rest on continuous
data, with the Spot snapshot as a cross-check.

## 8. Proposal review: a local collector agent (e.g. written in Go)

**Proposal.** Write a collector, for example in Go, deploy it to each host, and have it collect data
locally and continuously. Ansible then periodically fetches the collected data and assembles the fleet
report.

### 8.1 What the proposal gets right

- **The architecture is sound.** Continuous local collection with periodic central assembly fixes the
  snapshot's main weaknesses: it catches real peaks, records history, and can capture short-lived connections.
- **Go fits a host agent well:**
  - It builds a single static binary (`CGO_ENABLED=0`) with no runtime on the host, avoiding the
    Python 3.6 / ansible-core issues.
  - It has a small footprint and mature libraries (`prometheus/procfs` for `/proc`, `cilium/ebpf` for eBPF).
  - It's easy to package as an RPM with a hardened systemd unit.
- **It keeps Ansible doing what it's good at:** deploying, configuring, collecting files and rendering reports.
- **The Spot probe's logic carries over**, including the hsperfdata parsing, the connection map and the
  threshold rules. The report renderer can be reused almost unchanged.

### 8.2 Concerns

1. **Build vs. use what RHEL already ships.** The proposed architecture (collect locally, archive on the host,
   pull and analyse later) is exactly what **Performance Co-Pilot** does, and PCP is in RHEL 8 and
   supported by Red Hat:
   - `pmlogger` writes local archives, rotates and compresses them daily, and culls them after 2 weeks by default.
   - `pmdaproc` collects per-process metrics, including a "hotproc" subset of interesting processes.
   - The **bcc PMDA** (`pcp-pmda-bcc`) provides eBPF-based **per-process TCP/UDP send and receive bytes**, `tcplife`
     (every TCP session with PID, local and remote address/port, bytes and duration) and `tcptop`. That
     covers most of the "Unsuitable for Ansible" network rows in §7.
   - Archives can be exported with `pmrep` / `pcp2csv` for Ansible to fetch and summarise.

   A custom agent would re-implement much of this.
2. **It's a product, not a script.** A root-level daemon on trading hosts needs:
   - a local storage format, rotation and retention
   - upgrades and version skew across the fleet
   - self-monitoring (is the agent running? is it dropping samples?)
   - resource limits so it can never hurt the applications
   - clock handling
   - an owner, on-call and documentation
3. **Security and SDLC in a bank.** A new in-house binary running as root on production hosts will need:
   - secure SDLC review, code signing, SBOM and vulnerability scanning (including Go toolchain and module CVEs)
   - a security architecture review of its privileges
   - a change approval route

   Reading other processes' `/proc/<pid>/fd`, `environ` and hsperfdata needs root or `CAP_SYS_PTRACE` +
   `CAP_DAC_READ_SEARCH`. eBPF on the RHEL 8 kernel generally needs `CAP_SYS_ADMIN`, so least-privilege
   gains are limited. A vendor-supported package (PCP) is usually a much shorter path through these controls.
4. **Pull-via-Ansible still gives no alerting.** Data that is only fetched periodically can answer
   capacity questions after the fact but can't page anyone. If alerting matters, the agent must push or be
   scraped (Prometheus/OpenMetrics endpoint, enterprise monitoring), or at least write threshold events to
   syslog for the existing log pipeline.
5. **Ansible becomes an ETL pipeline.** Fetching and merging days of fine-grained data from hundreds of hosts
   on the controller doesn't scale well. Agents should **aggregate locally**, e.g. 1-minute buckets holding
   max/p95 of 1–5 s samples plus per-JVM and per-connection rollups, so that only small summaries move.
6. **Overlap with existing enterprise monitoring.** Banks commonly already run a platform (e.g. ITRS Geneos,
   which is common alongside Caplin, or Dynatrace, AppDynamics, Splunk) that collects host and JVM metrics.
   This should be checked before building anything.

### 8.3 Options compared

| Option | Continuous data | Per-JVM / connections | Alerting | Build effort | Approval path | Fit |
|---|---|---|---|---|---|---|
| **A. Existing enterprise monitoring**, most likely **ITRS Geneos** (§8.6), + Spot as Toolkit sampler and audit | Yes (Gateway Hub / ITRS Analytics) | Host and process: yes. JVM heap/GC: via JMX (JVM change) or the Spot Toolkit (no change). Connections: Spot Toolkit | Yes (Gateway rules) | Low–medium | Already approved | **Best fit if Geneos covers these hosts** |
| **B. PCP** (pmlogger + pmdaproc + bcc PMDA) deployed by Ansible; Spot fetches and summarises archives | Yes | Yes: per-process net bytes, `tcplife`; JVM heap via a small custom PMDA or the Spot probe | Via pmie or an export to monitoring | Low–medium | Red Hat-supported package | **Recommended default** |
| **C1. Custom Go agent, root** + Ansible fetch | Yes | Yes, fully tailored | Only if push/scrape is added | High, plus ongoing maintenance | New root daemon: longest path | Only for gaps A/B can't cover |
| **C2. Custom Go agent, same user as the JVMs** (one instance per app user; §8.4) | Yes | Yes for its user's JVMs, except eBPF-level network bytes and very short connections | Only if push/scrape is added | High, plus ongoing maintenance | No root daemon: much shorter path than C1 | Strong option if PCP is not approved, or for JVM heap/GC history |
| **D. Prometheus stack** (node_exporter, JMX exporter, `rabbitmq_prometheus`) | Yes | Process level via process-exporter; connection maps limited | Yes (Alertmanager) | Medium | New agents and platform | If the bank already runs Prometheus |

### 8.4 Option C2: a Go agent running as the application user

**Variant.** The agent runs **without root, as the same OS user as the JVMs it monitors**, as a separate
systemd unit (`spot-agent@<user>.service`, `User=%i`). There is one instance per application user.

**What Linux allows on RHEL 8:**
- A process can read most of `/proc/<pid>/*` for processes with the **same UID**, including `fd/`, `io`,
  `environ`, `maps`, `cwd` and `root`. (YAMA `ptrace_scope` is 0 by default, and JVMs are dumpable.)
- JVM hsperfdata files (`/tmp/hsperfdata_<user>/<pid>`) are mode 0600 and owned by that user, so they
  are readable. This also works through `/proc/<pid>/root/tmp` when the JVM's unit uses `PrivateTmp=yes`.
- Host-wide counters and the system-wide socket tables are readable by **any** user.
- eBPF on the RHEL 8 kernel requires root (`CAP_SYS_ADMIN`).

**What it covers:** everything in specification v1.0–v1.3 for its own user's JVMs, **plus continuous
history and true peaks**. That includes heap/GC, CPU, memory, fds, flags, launch context, disk I/O, the
connection map and `ss`-based throughput. Full detail is in §8.5.

**What it doesn't cover:**
- exact per-process network bytes and very short-lived connections (both need eBPF, so root)
- JVMs of other users (each user needs its own instance)
- root-owned processes

**Design consequences:**
- **Deployment:** one instance per application user. Ansible derives the users from the assessment's
  `jvms.csv` and templates the units.
- **Isolation:** run it in its own cgroup with `CPUQuota` / `MemoryMax`, so it can never take resources from
  the JVM and survives application restarts. Its threads count towards the user's `LimitNPROC` (negligible).
- **Data:** written as the app user (e.g. `/var/lib/spot/<user>/`) and aggregated locally (per-minute
  max/p95). Ansible collects it with `become_user: <appuser>`, not root.
- **Blast radius:** a compromised or buggy agent can do what the app user can, including reading the
  application's data and credentials, and signalling or ptracing its JVMs. That's much less than root, but
  not zero. Harden the unit (`NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, only its
  data path writable, no listening port unless needed) and ship a signed RPM.
- **Not recommended:** a dedicated agent user with `CAP_SYS_PTRACE` + `CAP_DAC_READ_SEARCH`. Those
  capabilities are nearly as broad as root. Running as the same user is the narrower option.
- **Root as an add-on:** if short-lived connection capture becomes a requirement, add it as a small,
  separately approved root component (e.g. PCP's bcc PMDA on selected hosts), not by giving the agent root.

### 8.5 Feature privilege, PCP and Geneos coverage matrix

**Privilege levels**

| Level | Meaning on RHEL 8 (default `/proc` mount, no `hidepid`) |
|---|---|
| **Any user** | Readable by any unprivileged account |
| **Same user** | Readable by a process running as the JVM's own user; root is not needed |
| **ROOT** | Needs root, or capabilities nearly equivalent to it |

**PCP sources**

| Source | Package and privilege |
|---|---|
| **base** | `linux` PMDA, part of `pcp` |
| **proc** | `pmdaproc`, part of `pcp`; runs privileged under `pmcd` |
| **bcc** | `pcp-pmda-bcc`; needs root, `bcc-tools` and `kernel-devel` for the running kernel |
| **pmlogger** / **pmie** | archiving / rule-based alerting, part of `pcp` |
| **verify** | not yet confirmed; the PCP pilot must check it with `pminfo` |
| **No** | no standard PCP agent known; would need a custom PMDA |

**Geneos column:** a named plugin means a standard Netprobe plugin; **Toolkit (Spot)** means the Spot probe run
from a Geneos Toolkit sampler (§8.6); *same user* means that Netprobe instance must run as the JVM's
application user; **verify** means it must be confirmed with the Geneos team.

PCP's collectors run with root privileges themselves. Using PCP doesn't avoid root; it moves the root
requirement into a Red Hat-supported component.

| # | Feature (spec ref) | Data source | Privilege needed | C2 same-user agent | PCP | Geneos |
|---|---|---|---|---|---|---|
| **Host** | | | | | | |
| 1 | CPU util, iowait, steal, load (FR-3) | `/proc/stat`, `/proc/loadavg` | Any user | ✅ | ✅ base | ✅ CPU plugin |
| 2 | Memory available, swap, swap-in rate (FR-3) | `/proc/meminfo`, `/proc/vmstat` | Any user | ✅ | ✅ base | ✅ Hardware plugin |
| 3 | Disk space and inodes (FR-3) | `statvfs` | Any user | ✅ | ✅ base (filesys) | ✅ Disk plugin (inodes: verify) |
| 4 | Block device util, latency, MB/s, IOPS (FR-14) | `/proc/diskstats` | Any user | ✅ | ✅ base (disk.dev) | verify (Disk/Hardware) |
| 5 | NIC throughput, errors, drops, link speed (FR-3) | `/proc/net/dev`, `/sys/class/net` | Any user | ✅ | ✅ base | ✅ Network plugin (speed/duplex may need root) |
| 6 | TCP retransmits, listen overflows (FR-3, §5.10) | `/proc/net/snmp`, `/proc/net/netstat` | Any user | ✅ | ✅ base | verify |
| 7 | Conntrack count / max (FR-3) | `/proc/sys/net/netfilter/*` | Any user | ✅ | verify | Toolkit (Spot) |
| 8 | Conntrack *entries* (which flows) | netlink conntrack | **ROOT** | ❌ | No | No |
| 9 | Host TCP state counts | `/proc/net/tcp*` | Any user | ✅ | ✅ base (tcpconn) | Toolkit (Spot) |
| 10 | Ephemeral port usage per destination (§5.10) | `/proc/net/tcp*`, `ip_local_port_range` | Any user | ✅ | No | Toolkit (Spot) |
| 11 | THP mode, swappiness, tuned profile (FR-3) | `/sys`, `/proc/sys`, `/etc/tuned` | Any user | ✅ | No (configuration, not metrics: Spot) | Toolkit (Spot) |
| 12 | PCP readiness: packages, services, archives (FR-20) | `rpm -q`, `systemctl`, `/var/log/pcp` | Any user | ✅ | n/a | Toolkit (Spot) |
| **Per JVM: process** | | | | | | |
| 13 | JVM discovery by exe name (FR-2) | `/proc/<pid>/exe` | **Same user** (ROOT for other users') | ✅ own user | ✅ proc (process name/args) | ✅ Processes plugin |
| 14 | JVM discovery by `libjvm.so` (§5.8) | `/proc/<pid>/maps` | **Same user** | ✅ own user | No | Toolkit (Spot, same user) |
| 15 | CPU cores used (FR-4) | `/proc/<pid>/stat` | Any user | ✅ | ✅ proc | ✅ Processes plugin |
| 16 | RSS, swapped memory, threads (FR-4) | `/proc/<pid>/status` | Any user | ✅ | ✅ proc | ✅ Processes plugin (swap: verify) |
| 17 | Open fd count (FR-4) | `/proc/<pid>/fd` | **Same user** | ✅ own user | verify (proc) | verify |
| 18 | fd soft limit (FR-4) | `/proc/<pid>/limits` | Any user | ✅ | verify | Toolkit (Spot) |
| 19 | JVM flags from command line (FR-5) | `/proc/<pid>/cmdline` | Any user | ✅ | ✅ proc (args, may be truncated) | ✅ Processes plugin |
| 20 | JVM flags from `JAVA_TOOL_OPTIONS` etc. (FR-5) | `/proc/<pid>/environ` | **Same user** | ✅ own user | No | Toolkit (Spot, same user) |
| 21 | Launch context: systemd unit/session, parents (FR-12) | `/proc/<pid>/cgroup`, `stat` | Any user | ✅ | ✅ proc (cgroups, ppid) | Toolkit (Spot) |
| 22 | Working directory for labels (FR-12) | `/proc/<pid>/cwd` | **Same user** | ✅ own user | No | Toolkit (Spot, same user) |
| 23 | Namespace / container detection (§5.8) | `/proc/<pid>/ns/*` | **Same user** | ✅ own user | No | Toolkit (Spot, same user) |
| 24 | Per-JVM disk I/O (FR-13) | `/proc/<pid>/io` | **Same user** | ✅ own user | ✅ proc (io) | verify, else Toolkit (Spot, same user) |
| **Per JVM: heap and GC** | | | | | | |
| 25 | Heap max/used, old-gen floor, GC overhead, full GCs, metaspace (FR-4) | hsperfdata (0600) | **Same user** | ✅ own user | **No** (custom PMDA, or Parfait which needs a JVM agent flag) | JMX plugin (**needs JMX enabled on every JVM**) or Toolkit (Spot, same user, **no JVM change**) |
| 26 | Heap-dump / GC-log target free space (§5.9) | `statvfs` | Any user | ✅ | ✅ base (filesys) | ✅ Disk plugin |
| **Per JVM: network** | | | | | | |
| 27 | Listening ports, inbound/outbound peers, states, queue backlogs (FR-15) | `/proc/<pid>/fd` + `/proc/<pid>/net/tcp*` | **Same user** | ✅ own user | No (bcc `tcplife` covers *closed* sessions only) | Toolkit (Spot, same user) |
| 28 | Approx. per-JVM TCP throughput (FR-16) | `ss -tine` byte counters | Any user (`ss -p` attribution needs same user/ROOT; inode matching doesn't) | ✅ | ✅ bcc (`netproc`, exact) | Toolkit (Spot) |
| 29 | **Exact** per-process network bytes incl. short connections | eBPF | **ROOT** | ❌ | ✅ bcc (`netproc`, `tcptop`) | No |
| 30 | Every TCP session with PID, peer, bytes, duration (short-lived included) | eBPF | **ROOT** | ⚠️ partial: 1 s polling catches only connections lasting > 1 s | ✅ bcc (`tcplife`) | No |
| **Continuous operation** | | | | | | |
| 31 | History and true peaks over 30–90 days | local archive | Depends on what's collected | ✅ (design) | ✅ pmlogger | ✅ Gateway Hub / ITRS Analytics |
| 32 | Alerting on thresholds | rule engine / export | Same as data | ✅ if designed | ✅ pmie | ✅ Gateway rules |
| 35 | Capacity forecasting: days-to-full, what-if | history + forecasting model | n/a | ❌ | No | ✅ ITRS Capacity Planner (licensed product) |
| **Covering several app users** | | | | | | |
| 33 | JVMs of *all* users from one collector | `/proc/<pid>/*` of others | **ROOT** | ❌ one instance per user | ✅ proc (pmcd is privileged) | Processes plugin for world-readable data; one Netprobe instance per app user for hsperfdata/fd data |
| **Remediation** | | | | | | |
| 34 | Tuning (tuned, limits, journald) | config changes | **ROOT** | ❌ | No (Ansible `become`) | No (Ansible) |

**Summary**

- **Needs root:** conntrack entries (#8); exact eBPF network accounting and short-lived session capture
  (#29–30); one collector covering every user's JVMs (#33, and #13 across users); remediation (#34).
  Everything else is either world-readable or readable as the JVM's own user.
- **PCP covers:** all host metrics (#1–6, 9); most per-process metrics (#15–16, 19, 21, 24); exact eBPF
  network (#28–30, via bcc); history and alerting (#31–32).
- **PCP gaps:**
  - **JVM heap/GC from hsperfdata (#25)**, the most important Java signal
  - the live per-JVM **connection map** (#27)
  - `environ`-based flags, cwd and `libjvm.so` discovery (#14, 20, 22)
  - ephemeral-port analysis (#10)
- **Geneos (§8.6) covers** host and process metrics, history, alerting and forecasting (Capacity Planner).
  Its gaps match PCP's, plus a few host network counters, and the Spot probe can fill all of them as a
  Toolkit sampler, run as the JVM's user where needed.
- **These gaps are where a same-user agent (C2) or the Spot snapshot add value.** Rows marked *verify* must
  be confirmed in the PCP pilot.

**Possible combination:** PCP (base + proc, optionally bcc on selected hosts) for host and process history,
plus a small same-user agent, or a custom PMDA, for continuous JVM heap/GC history and connection maps,
plus the Spot snapshot for configuration audit. That covers every row except #8, with root only in
Red Hat-supported components.

### 8.6 Option A in detail: ITRS Geneos

Geneos is common in investment banks and is the monitoring platform Caplin partners with. If it already
covers these hosts, it is the natural continuous collector. Spot then complements it rather than
duplicating it.

**What Geneos provides**

| Need | Geneos component | Notes |
|---|---|---|
| Host CPU, memory, disk, network | Netprobe standard plugins (CPU, Hardware, Disk, Network) | Netprobe is the per-host agent, installable as an RPM with YUM, so Ansible can deploy it |
| Per-process CPU and memory | Processes plugin | Monitors instances of running processes |
| JVM heap/GC, threads | JMX and JMX ThreadInfo plugins | Need each JVM to expose JMX: a remote JMX port and a JVM flag change on every application, plus JMX authentication/TLS |
| Caplin Liberator | Joint ITRS–Caplin integration (JMX-based) | Captures Caplin operating parameters with alerting and historical logging. Liberator 8 also exposes Prometheus metrics (default port 8083), which Geneos can ingest |
| RabbitMQ | RabbitMQ plugin | |
| Alerting | Gateway rules | Core strength |
| History | Gateway Hub or ITRS Analytics | Gateway Hub is in maintenance mode, being replaced by ITRS Analytics. Retention and resolution must be confirmed |
| Capacity forecasting | ITRS Capacity Planner | Gateway Hub can publish CPU, memory and disk data (Disk and Hardware plugins) to a Capacity Planner project. Licensed separately |
| Anything custom | Toolkit plugin | Runs a command or script periodically and turns its CSV output on stdout into a dataview |

**Privilege.** ITRS's guidance is to run the Netprobe as a regular user. Root is needed only for a few
plugin features, e.g. network card speed/duplex where these can't be read otherwise, and the Hardware
plugin's vendor metric. For shared-memory sources ITRS recommends running the Netprobe as the owning
application user. That matches option C2: a Netprobe instance running as the JVMs' user can run the Spot
probe as a Toolkit and read hsperfdata with no root and no JVM change.

**How Spot fits with Geneos**

1. **Spot as a Toolkit sampler (Spot → Geneos).**
   - Output: the probe gains a `--format geneos` mode producing Toolkit CSV (unique first-column row names,
     headline values), with dataviews for JVMs, findings and connections.
   - Coverage: this fills the matrix gaps: hsperfdata heap/GC without JMX (#25), the connection map (#27),
     `environ` flags, launch context, configuration checks and PCP readiness.
   - Sample window: if a Toolkit script returns nothing or times out for five consecutive samples, the
     Netprobe disables that sampler. So the Toolkit mode must use a short window (5–10 s); Geneos provides
     the continuity.
2. **Geneos history into the Spot report (Geneos → Spot).** The report stage reads peak and p95 summaries
   from Gateway Hub / ITRS Analytics instead of PCP archives, combining the snapshot with 30–90 days of history.
3. **Ansible deploys the host side.** The `geneos_netprobe` role (specification §7b) installs the Netprobe
   and creates one hardened systemd unit per instance, including instances running as application users.
   It optionally writes a Self-Announcing setup file supplied by the Gateway team, so no Gateway edits are
   needed per host. **Gateway configuration stays with the monitoring team**; Spot supplies them an include
   file for its Toolkit samplers.
4. **Capacity Planner for sizing decisions**, if licensed. Forecasting then moves out of Spot entirely.

**Caveats**
- Gateway configuration, plugin choices and licences are owned centrally, and some plugins (e.g. StatsD)
  need extra licences.
- JMX-based JVM monitoring means changing every JVM's startup flags and securing a new port. The Toolkit
  route avoids both (risks in §8.6.1, advantages of the alternative in §8.6.3, decision D18).
- Gateway Hub is being phased out; plan history access against ITRS Analytics.
- Neither Geneos nor PCP base provides eBPF-level per-process network accounting (#29–30). PCP's bcc PMDA
  stays an optional add-on for selected hosts.

**Questions for the Geneos / monitoring team**
1. Are Netprobes already on the Java, RabbitMQ and Liberator hosts? As which user, and with which plugins?
2. Is JMX enabled on the Java applications? If not, would a Toolkit hsperfdata reader be accepted instead?
3. Where is history kept (Gateway Hub or ITRS Analytics), at what resolution, and for how long?
4. Is ITRS Capacity Planner licensed?
5. Is the ITRS–Caplin integration, or Liberator's Prometheus endpoint, in use?
6. Are Toolkit samplers permitted, and what is the change process for adding them? Are Self-Announcing
   Netprobes used, and who issues their setup files and TLS certificates?

#### 8.6.1 Risks of JVM monitoring through remote JMX

The Geneos JMX plugins need each JVM to expose a remote JMX endpoint. That means a JVM flag change on every
application, a listening port, and authentication and TLS to secure it. JMX is a *management* interface,
not a monitoring feed, and opening it fleet-wide has security, operational and runtime costs.

**Security**

| Risk | Detail |
|---|---|
| Management interface, not read-only | MBeans expose operations as well as attributes. With write access a client can: write heap dumps to arbitrary paths (secrets on disk, full filesystems); change VM options and log levels; run diagnostic commands (the `jcmd` equivalents); and on older JDKs, load remote classes through the MLet MBean, a known path to remote code execution. A read-write monitoring credential is effectively a remote-admin credential. |
| Read-only access still leaks secrets | Runtime attributes expose JVM input arguments and system properties, so passwords, keystore passwords and tokens passed as `-D` flags are readable. |
| Deserialization attack surface | JMX over RMI uses Java serialization. Pre-authentication deserialization gadget attacks on RMI/JMX endpoints are a known vulnerability class. JDK serialization filters reduce it, depending on version and configuration; Java 8 estates are the most exposed. |
| Misconfiguration-prone | Quick setups often run with `authenticate=false` / `ssl=false`. RMI opens a second, random port unless `rmi.port` is pinned, which leads to wide firewall rules. SSL on the connector but not on the RMI registry allows registry stub spoofing (man-in-the-middle). |
| Credential sprawl | Password and access files (plain text on older JDKs) or JAAS/LDAP across hundreds of JVMs. Shared monitoring credentials stored in the Gateway make Geneos a high-value target with reach into every JVM. Rotation is manual. |
| TLS burden | A keystore and truststore per JVM, certificate issuance and renewal, mutual-TLS and registry-SSL settings. Expiry breaks monitoring, and can break startup if the JVM depends on the files. |
| Network exposure | A new listening port on every application host: firewall changes, segmentation approvals, and vulnerability-scan and pen-test findings (JMX ports are a standard target). |
| No audit trail | JMX doesn't log who read what or invoked which operation by default. |

**Operational and runtime**

| Risk | Detail |
|---|---|
| Change on every JVM | Flags go through each application's config and release process, across different launchers (Tomcat scripts, Caplin deployment framework, vendor launchers, systemd units). That's a change request per app, and drift over time. |
| Restart of every JVM | Flags apply only at startup, so every trading application must be restarted in a change window. |
| Can stop the application starting | A port clash, a password file with permissions that are too open (the JVM refuses to start), or a bad keystore path prevents the *application* from starting. Monitoring becomes a startup dependency. |
| Port management | A unique, fixed connector and RMI port pair per JVM per host, i.e. an allocation registry and a new source of conflicts. |
| Periodic full GCs | With remote JMX, RMI's distributed GC calls `System.gc()` periodically (hourly by default), adding regular full-GC pauses to latency-sensitive JVMs unless tuned (`sun.rmi.dgc.server.gcInterval`, or explicit GC made concurrent). |
| Polling overhead | Thread dumps with lock information and deadlock detection need a safepoint, so with thousands of threads, frequent polling (e.g. a thread-info plugin) can cause latency spikes. Heap histograms can trigger full GCs. |
| Geneos-side complexity | JMX plugins need Java on the Netprobe host and share JVM settings across Java samplers. They're vulnerable to RMI hostname/NAT issues and hung connections. |

**Mitigations if JMX is used anyway:** bind to loopback (`com.sun.management.jmxremote.host=127.0.0.1`) and
monitor from a Netprobe on the same host, which removes network exposure and most of the TLS burden. Also:
- grant a read-only role only
- use mutual TLS including the registry, with `rmi.port` pinned to the connector port
- run a current JDK with strict serialization filters
- keep secrets out of `-D` flags
- tune RMI's distributed GC, and keep thread-dump polling infrequent or off
- template the flags with Ansible, with port allocation in inventory and pre-restart validation

#### 8.6.2 The proposed approach: reading hsperfdata

The JVM publishes its own performance counters (heap and generation capacities and usage, GC counts and
times per collector, metaspace, class loading, uptime) to a small memory-mapped file,
`/tmp/hsperfdata_<user>/<pid>`. This is enabled by default (`-XX:+UsePerfData`) and is the same data
source `jstat` uses. Spot's probe parses this file directly (specification §5.3–§5.4). In continuous mode it
runs as the JVM's own user, as a Geneos Toolkit sampler (§8.6) or a same-user agent (§8.4).

#### 8.6.3 Advantages of the hsperfdata approach

| Advantage | Detail |
|---|---|
| **No change to any JVM** | No flags, no agent, no restart. It works on every JVM already running, including vendor and Caplin JVMs, because the counters are on by default. There's no per-app change request and no release dependency. |
| **Cannot affect the JVM** | It's a read-only file read. Nothing attaches to the JVM, signals it, requests a safepoint or invokes an operation, so monitoring can't pause, slow or reconfigure a trading application. (Unlike `jcmd` or a JMX connection, there's no attach handshake; `jstat` reads this same file.) |
| **No new attack surface** | No listening port, no RMI, no Java deserialization, no firewall rules, nothing for pen tests to find. The file has mode 0600 and is owned by the JVM's user. |
| **No credentials or certificates** | No JMX passwords, no keystores, no TLS renewals, no shared monitoring credential reaching every JVM. |
| **Least privilege** | It needs only the JVM's own user (no root, no capabilities), the narrowest privilege that works (§8.4–§8.5). Its blast radius is the app user's, not a remote-admin channel. |
| **No secret exposure** | It reads only the JVM's performance counters, not its system properties or environment. (The probe reads the command line separately to check flags and doesn't write it to reports.) |
| **Cannot block startup** | Monitoring configuration isn't part of the JVM's launch, so it can't stop an application starting. |
| **No runtime side effects** | No RMI distributed-GC full collections, no thread-dump safepoints, no extra JVM threads or heap. |
| **Uniform across launchers** | Discovery is by process, so systemd, init scripts, `nohup`, `jsvc`, vendor launchers and containers are handled the same way (§5.8). Containers and `PrivateTmp` are reached through `/proc/<pid>/root/tmp`. |
| **Cheap and fast** | Reading a file of a few tens of KB a few times per sample costs negligible CPU, so frequent sampling for true peaks is affordable. |
| **Small, auditable code** | A short, stdlib-only parser, the same in the Ansible probe, a Toolkit sampler or a Go agent, and easy for security to review. |
| **Fits the existing approval path** | It runs under Geneos (already approved) as a Toolkit, or under Ansible with read-only `become`. No new daemon or root component is needed. |

#### 8.6.4 Limitations of hsperfdata and mitigations

| Limitation | Mitigation |
|---|---|
| **Less data than JMX:** no thread states or dumps, no application or Caplin MBeans, no per-pool detail beyond the counters | Covers what capacity needs (heap, live set, GC overhead, metaspace). Use JMX **by exception** where its data is required and an endpoint already exists and is secured (e.g. Caplin's JMX monitoring via KeyMaster). |
| **Internal format:** the file layout and counter names aren't a supported public API and could change between JDK versions | The format and core counter names have been stable for many releases and are what `jstat` relies on. Spot parses defensively (unknown or missing counters give "unavailable", not errors). Validate each JDK version in use (8, 11, 17, 21) in testing (specification §10). |
| **Disabled on some JVMs:** `-XX:-UsePerfData` or `-XX:+PerfDisableSharedMem` (sometimes recommended in performance guides to avoid mmap writeback stalls under heavy disk I/O) | The probe reports these JVMs ("GC metrics unavailable"). For them, fall back to GC logs or a loopback JMX endpoint. |
| **`/tmp` cleaners** that delete `hsperfdata_*` files make the JVM invisible to the reader (and to `jstat`) | Check the tmpfiles configuration on the RHEL 8 build, and exclude `hsperfdata_*` if needed. The probe reports a running JVM with no counter file. |
| **Same-user requirement:** reading needs the JVM's user (or root) | Intended: one Netprobe instance or agent per application user (`geneos_netprobe` role), or Ansible `become` for the snapshot. |
| **Sampling, not events:** counters are cumulative and sampled, so individual GC pauses aren't seen | GC overhead and counts per interval are what capacity needs. GC logs (`-Xlog:gc*`) remain the source for individual pause analysis. |

### 8.7 Recommendation

1. **First**, find out what enterprise monitoring already covers these hosts and JVMs, most likely Geneos
   (§8.6), and whether its data can answer the capacity question directly.
2. **Then prefer PCP (option B) for the gaps**, deployed and configured by Ansible:
   - `pmlogger` at a 10–15 s interval, with a 1 s interval during market-open and close windows if needed
   - `pmdaproc` hotproc for the JVMs
   - the bcc PMDA (`netproc`, `tcplife`, `tcptop`) for per-process network and connections

   Extend Spot to fetch archives, summarise them with `pmrep`, and feed the existing report.
3. **Build a Go agent only for specific gaps** that A and B can't fill, **as the same-user variant (C2, §8.4), not as root (C1)**, and design it to:
   - aggregate locally
   - expose an OpenMetrics endpoint so it can plug into enterprise monitoring
   - run under a hardened systemd unit with `CPUQuota` / `MemoryMax`
   - be packaged as a signed RPM

   The most likely gap is continuous JVM heap/GC data from hsperfdata, which could alternatively be a small PCP PMDA.

**Status:** under review, no decision yet (see D15–D16). The privilege and coverage matrix in §8.5 is the checklist for the PCP pilot and for scoping any agent.

## 9. Recommendations

1. **Use Ansible as the control plane, not the measurement system** (§7). Base sizing on continuous data, and use the Spot snapshot as a cross-check.
2. **Measure before resizing.** Run the fleet assessment during peak trading hours, and put
   continuous metrics (PCP or node_exporter + JMX exporter + RabbitMQ Prometheus plugin) in place with
   30–90 days of retention.
3. **Size for peak plus headroom.** Aim for ≤ 60–70% utilisation at the worst observed peak, and N+1 for clusters.
4. **Alert on saturation, not just utilisation:** GC pause/overhead, swap-in, RabbitMQ alarms, queue
   depth growth, TCP retransmits, CPU steal, and disk days-to-full.
5. **Separate noisy neighbours.** Do not co-locate RabbitMQ, Liberator and heavy JVMs on one host.
6. **Make JVM sizing deliberate.** Set explicit `-Xmx`, enable GC logging and heap dumps, and plan a
   move off Java 8.
7. **Apply a consistent RHEL 8 baseline through Ansible:** tuned profile, THP, swappiness, systemd
   limits, journald caps, logrotate and LV layout.
8. **Scale the right way.** Scale Java services and Liberator horizontally behind the F5. Scale RabbitMQ
   vertically only up to a point, then shard across vhosts or clusters.
9. **Hold regular capacity reviews** (monthly or quarterly) tied to business growth signals such as
   new clients and new instruments.

## 10. Decisions taken in this session

| # | Decision | Rationale |
|---|---|---|
| D1 | Start with the **Java application tier**; RabbitMQ and Liberator follow in phase 2. | Java services are the most business-critical. |
| D2 | Split the solution into a **read-only assessment** playbook and a separate **opt-in tuning** playbook. | Assessment can run in production at any time with no change approval. Changes go through their own review and `--check --diff`. |
| D3 | Collect data with a **self-contained probe script** run by the `script` module under `/usr/libexec/platform-python`, with `gather_facts: false`. | Works on every RHEL 8 host regardless of ansible-core version or installed Python modules. |
| D4 | Read JVM metrics from **hsperfdata** (the shared-memory counters used by `jstat`) instead of running `jcmd`, `jstat` or JMX. | Never attaches to or pauses a production JVM. Works with JRE-only installs. No credentials or ports needed. |
| D5 | Evaluate thresholds **on the host** and render the report on the **controller**. | One consistent rule set. The controller produces a single fleet view (HTML, CSV, JSON). |
| D6 | Make thresholds **overridable variables** with sensible defaults. | Teams can tighten or relax them per environment. |
| D7 | Leave **JVM flags out of automation**; the report gives per-JVM recommendations instead. | Heap and GC settings belong to each application's deployment configuration and release process. |
| D8 | Tuning playbook restarts **no services by default**, runs `serial: 25%`, and stops at the first failure. | Production safety: limits take effect in a planned change window. |
| D9 | Keep generated reports and the real inventory **out of git**. | Reports contain hostnames and process details. |
| D10 | Detect JVMs by executable name **and** by a loaded `libjvm.so`; label them by systemd unit, then `-D` properties, `-jar`, main class, working directory. | Covers every launcher and gives stable, distinct names for JVMs not run by systemd. |
| D11 | Attribute **disk I/O** per JVM from `/proc/<pid>/io`; judge disk **saturation** per device (`/proc/diskstats`), not per JVM. | Per-process rates show who is busy; device utilisation and latency show whether the disk is the bottleneck. |
| D12 | Build the **connection map** from `/proc` in the probe; estimate throughput with `ss -tine`, reported as a lower bound with a coverage figure. | Read-only, no packet capture, works on stock RHEL 8; the user can see how complete the estimate is. |
| D13 | **Name endpoints on the controller** (inventory, user-supplied CIDR map, port labels; reverse DNS off by default). | No DNS load from targets; names match how the team refers to hosts; topology data stays under the controller's access control. |
| D14 | Leave continuous eBPF connection logging to **phase 3**. | It's a monitoring agent, not a point-in-time read-only assessment. |
| D15 | Ansible is the **control plane** (snapshot, audit, remediation, collector deployment), **not** the continuous measurement system. | §7: trends, true peaks, alerting and connection capture need on-host continuous collection. |
| D16 | Continuous collector: **pending**. Proposed order: **Geneos** if it covers these hosts (Spot runs as a Toolkit sampler for JVM heap/GC, connection maps and configuration checks) → PCP (base + proc; bcc only where approved) → a **same-user** Go agent (C2) or custom PMDA for remaining gaps. A root Go agent (C1) is not recommended. | §8.6: Geneos is likely already approved and covers history, alerting and forecasting; §8.5: all remaining gaps can be read as the JVM's own user, so no new root component is needed. |
| D17 | Netprobe deployment is automated in Spot (`geneos_netprobe` role); Gateway configuration is not. | Host-side install and per-user instances are repeatable infrastructure work; Gateway config is owned by the monitoring team. |
| D18 | JVM heap/GC data is collected from **hsperfdata by default**, read as the JVM's own user (Ansible snapshot, Geneos Toolkit sampler or same-user agent). **Remote JMX is used only by exception**, where its extra data is needed and an endpoint already exists and is secured, and then loopback-bound with a read-only role. | §8.6.1–§8.6.3: hsperfdata needs no JVM change, restart, port, credential or root, and can't affect the JVM. Remote JMX adds a management interface, credentials, TLS, ports and runtime side effects to every trading JVM. |
| D19 | The local collector is **`spot-agent`**, written in **Go**, running as the JVMs' own user (option C2, no root). This settles the "Go agent or custom PMDA" part of D16; the Geneos → PCP order of preference in D16 still applies. | Single static binary with no runtime on the host, cross-compiled from the controller, suited to a long-running sampler of `/proc` and hsperfdata. Alternatives considered: Python 3.6 on `platform-python` (reuses the probe, but weak as a daemon and tied to the system Python), custom PCP PMDA (one history store, but usually runs as root), Rust and C (little gain for a file-reading sampler), Java (a JVM monitoring JVMs), shell/awk (cannot parse hsperfdata reliably). |
| D20 | **Geneos is not available in every environment**, so it cannot be the assumed collector. Where it is absent, `spot-agent` with PCP must provide the Geneos-equivalent capabilities: continuous collection (host, process, JVM, connections), threshold alerting, retained history, and capacity forecasting. Where Geneos exists, `spot-agent` feeds it (FR-22 Toolkit output) instead of duplicating it. This changes D16: Geneos is a per-environment option, not the first-choice default. | Geneos's value (§8.6) is collection, Gateway alerting, Gateway Hub/ITRS Analytics history and Capacity Planner forecasting. Environments without it lose all four, and PCP alone covers only collection and history for host metrics. |
| D21 | Geneos is in **Production only**; it is not in test or development. Where Geneos does not exist (test, development), **Prometheus is the proposed alerting layer** (to be confirmed against what each environment already runs): `spot-agent` exposes a Prometheus `/metrics` endpoint and Spot supplies example alert rules, instead of building alerting into the agent. **Forecasting is report-based**: the Spot report projects growth from retained history; there is no forecasting service. |
| D22 | Prometheus and Alertmanager are **not known to be available** in test or development, so **Spot is the stand-in**: Spot deploys and configures them (new opt-in role, as `geneos_netprobe` does for Netprobe), including scrape targets for every `spot-agent`, the example alert rules and Alertmanager routing. Where an environment already runs them, Spot only supplies the scrape config and rules. Prometheus's own retention then provides the history for the report-based forecast in test and development. | Without them D21's alerting has nothing to run on. Deploying a small Prometheus/Alertmanager pair from Ansible follows the established pattern (D17) and gives test and development a history store at no extra component. Receivers (email, chat, ticketing) are environment-specific and are left to configuration. |
| D23 | In test and development Spot is both **collector and store** (`spot-agent` → Spot-deployed Prometheus), and the store keeps **2 weeks by default and 4 weeks at most** to keep storage cost low, enforced with both a time and a size cap. Production history stays in Geneos. Because 4 weeks cannot show a month-end or quarter-end cycle, the report-based forecast must not depend on raw history alone: each assessment/report run keeps a small **rollup** (daily peaks, 95th percentiles and averages per host and JVM, in `summary.json`-style files) that is retained long-term and is the forecast's input. Connection data is exported as aggregates only. | Storage cost is the limit, so raw samples are kept short and only the few numbers a forecast needs are kept long; rollups are kilobytes per host per day against gigabytes of raw samples. Replaces the 90-day / 13-month figures floated earlier, which were an assumption, not a decision. |
| D24 | **Production needs `spot-agent` as well as Geneos.** In Production the agent runs as the Netprobe's Toolkit sampler (`--format geneos`, FR-22) so its JVM heap/GC and connection-aggregate data reach Geneos; in test and development it feeds Prometheus (D21–D23). | Settles whether the agent is needed where Geneos exists: it is. D20's "where present, the agent only fills gaps" now means the agent supplies exactly the data Geneos's own plugins do not (hsperfdata JVM metrics, connection aggregates, Spot's labels). | Prometheus is the common open-source standard for alert rules and Alertmanager routing and has an exporter model that fits a same-user agent (Caplin also exposes Prometheus metrics, see references). Keeping alerting out of the agent keeps it a small sampler. A report-based forecast fits Spot's existing assessment/report pipeline and avoids a Capacity Planner replacement. |

## 11. Validation performed and known limitations

**Validated** in a Linux test environment (Ubuntu 24.04, ansible-core 2.22.1, OpenJDK 21):

- The probe ran end to end against two live JVMs (G1 and Parallel GC) and produced correct heap, old-gen,
  GC-overhead, fd and CPU figures. The G1 double-counting of heap max was found and fixed during testing.
- The full playbook ran end to end, including report generation, an unreachable host shown as "Not
  assessed", `--check` mode, and `jcap_fail_on_critical` gating.
- The probe is compatible with Python 3.4+ (checked with `vermin`), so it runs on RHEL 8 platform-python 3.6.
- `ansible-lint` passes at the `production` profile.

**Not yet validated:**

- Execution on actual RHEL 8 hosts.
- Java 8 and 11 JVMs, and ZGC or Shenandoah collectors (their counters differ from G1/Parallel).
- The tuning playbook: syntax, lint and template rendering checked only, because it requires RHEL.

**Inherent limitations:**

- The assessment is a sample window. It must be run at peak and corroborated with history.
- The old-gen floor is the minimum seen during the window, which approximates (but is not) the true
  post-full-GC live set. GC logs over days give the definitive figure.
- JVMs started with `-XX:-UsePerfData` or `-XX:+PerfDisableSharedMem` expose no GC counters to the probe.
- Per-JVM network throughput is a lower bound. Connections shorter than the sampling interval, and UDP
  flows, are not seen (§5.4).
- The v1.1 additions (§5.4, D10–D14) are specified but **not yet implemented**.

## 12. Next steps

1. Run the assessment against UAT, then production, during market open.
2. Review CRITICAL and WARNING findings with application owners. Agree JVM flag changes in each app's config.
3. Pilot `java_host_tuning.yml` on UAT with `--check --diff`, then apply during a change window.
4. Deploy continuous metrics (PCP role) fleet-wide and set up trend dashboards.
5. Phase 2: extend the probe and report to RabbitMQ and Liberator hosts.
6. Decide the continuous collector (D16). Start with the Geneos questions in §8.6. Then run the assessment: its PCP check (specification §5.11)
   shows which hosts already record PCP history and how much. Then inventory existing monitoring coverage, and run a PCP pilot
   (pmlogger + bcc PMDA) on two UAT Java hosts and compare its coverage against the requirements in the specification's §2.1.
