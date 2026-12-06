# Spot – Java host capacity for RHEL 8

Spot looks for issues with server machines running application services.

Two playbooks for the Java application tier of the fleet:

| Playbook | Changes hosts? | What it does |
|---|---|---|
| `java_capacity_assess.yml` | **No** (read-only, safe in `--check`) | Samples CPU, memory, swap, disk, network and every running JVM (heap, old-gen floor, GC overhead, metaspace, threads, file descriptors, CPU). Produces an HTML + CSV fleet report with findings and recommendations. |
| `geneos_netprobe.yml` | **Yes** (opt-in) | Deploys ITRS Geneos Netprobe(s) from RPM or tarball: one hardened systemd unit per instance (including instances running as a JVM's application user), optional Self-Announcing setup file and TLS. Gateway configuration is not touched. See specification §7b. |
| `java_host_tuning.yml` | **Yes** (opt-in) | Applies the RHEL 8 baseline for Java hosts: custom `tuned` profile (THP=madvise, swappiness 10, accept backlog), systemd `LimitNOFILE`/`LimitNPROC` drop-ins for the Java units, journald size caps. |

RabbitMQ and Caplin Liberator are out of scope for now (planned as phase 2).

Optional collection for the firewall task: `ansible-galaxy collection install -r collections/requirements.yml`.

**Documentation:** [Background analysis](docs/background-analysis.md) · [Specification](docs/specification.md) · [Design session log](docs/session-log.md) · [Tests](tests/README.md)

![Sample fleet report](docs/images/sample-report.png)

## Quick start

```bash
cp inventory/hosts.example.ini inventory/hosts.ini      # or use your own inventory with -i
# 1. Assess - run during peak trading hours
ansible-playbook java_capacity_assess.yml -e jcap_targets=java_app -e jcap_sample_seconds=60
# open reports/<timestamp>/report.html

# 2. Preview tuning, then apply in small batches
ansible-playbook java_host_tuning.yml -e jtune_targets=java_app_uat --check --diff
ansible-playbook java_host_tuning.yml -e jtune_targets=java_app_uat
```

## How the assessment works

* `roles/java_capacity_assess/files/java_capacity_probe.py` is pushed with the `script` module and
  run under `/usr/libexec/platform-python` (Python 3.6, always present on RHEL 8). No facts are
  gathered and no Python modules are needed on the targets, so this works with any ansible-core version.
* It runs as root (`become`) and is **read-only**. It reads `/proc`, `/sys` and each JVM's
  `hsperfdata` file (the shared-memory counters `jstat` uses). It does **not** attach to, signal or
  pause any JVM: no `jcmd`, `jstat`, `jmap` or JMX connections.
* Each host is sampled for `jcap_sample_seconds` (default 30s); all hosts run in parallel (`forks`).
* Results go to `reports/<timestamp>/` on the controller:
  * `report.html` – self-contained fleet report (hosts, JVMs, findings with recommendations)
  * `findings.csv`, `jvms.csv`, `hosts.csv`, `pcp.csv` – for Excel / trend tracking
  * `raw/<host>.json` – everything the probe collected
  * `summary.json` – totals; with `-e jcap_fail_on_critical=true` the run fails on any CRITICAL (for AWX/Jenkins gating)
* Unreachable or failed hosts are listed as "Not assessed" in the report.

### What is checked

| Area | Checks |
|---|---|
| CPU | utilisation, load per vCPU, steal (VM over-commit), iowait |
| Memory | MemAvailable, active swap-in, **sum of JVM max heaps × 1.3 vs RAM** (will the box swap/OOM if every JVM grows to -Xmx?) |
| Each JVM | heap not explicitly sized, old-gen occupancy floor (proxy for live data set), GC overhead during sample and since start, full GCs, metaspace vs MaxMetaspaceSize, JVM pages in swap, fd usage and soft limit, CPU share, GC logging on?, HeapDumpOnOutOfMemoryError on and enough free space for a dump?, Java 8 still in use |
| Disk | space and inodes per local filesystem |
| Network | NIC throughput vs link speed, errors/drops during sample, TCP retransmit %, conntrack table |
| OS baseline | THP mode, active tuned profile |
| PCP readiness | Whether Performance Co-Pilot is installed, `pmcd`/`pmlogger` running, logging interval, per-process logging, days of archive history, bcc PMDA and matching kernel headers |

Thresholds are in `roles/java_capacity_assess/defaults/main.yml`; override any of them in
group_vars or with `-e`, e.g. `-e '{"jcap_thresholds": {"cpu_util_warn": 60}}'` (keys you don't set keep their defaults).

### Reading the results – caveats

* **It is a snapshot.** A 30–60s sample at a quiet time will understate load. Run it at market
  open or end-of-day batch, and use PCP (`pmlogger`) / `sar` history and GC logs to confirm a trend
  before ordering hardware.
* **Old-gen floor** is the lowest old-generation usage seen in the sample. For G1 it is measured against
  the whole heap. Consistently > 70% means the live data set is close to `-Xmx`.
* JVMs started with `-XX:-UsePerfData` or `-XX:+PerfDisableSharedMem` show "GC metrics unavailable";
  host-level and process-level checks still run.

## Tuning role notes

* Set `jtune_service_units` per group/host to the systemd units running your Java apps.
  `/etc/security/limits.conf` does **not** apply to systemd services; the drop-ins do.
* New limits need a service restart. By default the play only lists the services to restart;
  set `jtune_restart_services=true` to restart them (the play runs `serial: 25%`, override with `jtune_serial`).
* The tuned profile inherits `virtual-guest` on VMs and `throughput-performance` on bare metal.
* This role uses normal Ansible modules, so the targets need a Python your ansible-core supports.
  ansible-core 2.17+ no longer supports Python 3.6 on targets: on RHEL 8 either install
  `python39`/`python3.11`/`python3.12` from AppStream and set `ansible_python_interpreter`, or run this
  playbook with ansible-core ≤ 2.16. (The assessment playbook is unaffected.)
* JVM flags (`-Xmx`, GC logging, heap dump path) are not changed. They belong in each application's
  deployment config; the report lists the recommended flags per JVM.

## Layout

```
ansible.cfg
java_capacity_assess.yml
java_host_tuning.yml
inventory/hosts.example.ini
roles/java_capacity_assess/   defaults, tasks (prepare/main/report), files (probe, renderer)
roles/java_host_tuning/       defaults, tasks, handlers, templates (tuned.conf, limits drop-in)
geneos_netprobe.yml
roles/geneos_netprobe/        defaults, tasks (rpm/tarball install, per-instance), templates (systemd unit)
collections/requirements.yml  ansible.posix (only for the optional firewalld task)
tests/                        test harnesses used in development (see tests/README.md)
docs/                         background analysis, specification, session log, images
.claude/skills/html-graphs/   chart skill for Claude Code and GitHub Copilot (reference.html fetched separately)
```
