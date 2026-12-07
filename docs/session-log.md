# Spot – Design Session Log

| | |
|---|---|
| **Sessions** | 2026-12-05 – 2026-12-06 (items 19–20 added later) |
| **Participants** | Sanjay (with Claude) |
| **Purpose** | Record of the design discussion that produced this repository: each question, the conclusion, and where it is recorded |
| **Related** | [Background analysis](background-analysis.md) · [Specification](specification.md) · [Tests](../tests/README.md) |

This is a summary of the discussion, not a transcript. The analysis and specification are the
authoritative documents; this log explains how they got there.

---

## 1. Chronology

| # | Question / request | Outcome | Recorded in |
|---|---|---|---|
| 1 | Does the Ansible-managed fleet (Java services, RabbitMQ cluster, Caplin Liberator) have enough CPU, memory, network I/O and disk? What should be done? | Measure before resizing: look at utilisation, **saturation** and errors per resource (USE method), size for the worst trading peak with ≤ 60–70% utilisation and N+1, alert on saturation, separate noisy neighbours, make JVM sizing deliberate, hold regular capacity reviews. | Background analysis §3–§5, §9 |
| 2 | The servers are RHEL 8. | RHEL 8 specifics: PCP is the supported metrics stack (with an Ansible system role); `sar` defaults to 10-minute samples and 28 days; `limits.conf` doesn't apply to systemd services (use unit drop-ins); tuned profiles per role; THP defaults to `always` (prefer `madvise`); sysctl backlog settings; XFS can't shrink (separate LVs); OpenJDK 8/11/17/21 available; RHEL 8 is in Maintenance Support. | Background analysis §6 |
| 3 | Build an Ansible playbook, Java applications first. | Two playbooks: a **read-only assessment** (probe pushed with the `script` module under `platform-python`, JVM heap/GC read from **hsperfdata**, HTML/CSV fleet report) and an **opt-in tuning** playbook (tuned, THP, limits drop-ins, journald). Testing found and fixed G1 heap double-counting. | Spec §4–§7; decisions D1–D9 |
| 4 | Use the cloned repo `spot`. | Project placed at the repo root; `.gitignore` (reports, real inventory), `.gitattributes` (LF endings). Note: run Ansible from WSL's own filesystem, because Ansible ignores `ansible.cfg` in a world-writable directory such as `/mnt/c/...`. | README |
| 5 | Write the background analysis and the specification. | `docs/background-analysis.md`, `docs/specification.md`. | — |
| 6 | How is every JVM tracked for CPU, memory, network I/O and disk? | CPU and memory are per JVM. **Network and disk were host-level only**, which was a gap. Proposed per-JVM disk I/O (`/proc/<pid>/io`), device-level disk saturation, a per-JVM connection map and approximate throughput. | Spec v1.1 FR-13 – FR-16, §5.9–§5.10 |
| 7 | What if the JVM isn't started by systemd? Can all its network peers be found? | Discovery is by process, so systemd isn't required. Gaps: launchers not named `java` (e.g. `jsvc`) → detect by `libjvm.so`; ambiguous labels → `-D` properties and working directory; limits for non-systemd JVMs → `limits.d`. Peers: socket fds matched to `/proc/<pid>/net/tcp*`, classified as listen, inbound or outbound, named on the controller from the inventory. Limits: short-lived connections, UDP, F5 SNAT. | Spec v1.1 §5.8, §5.10, FR-12, FR-17 – FR-19; analysis §5.4, D10–D14 |
| 8 | Install the `html-graphs` skill (Keith Cirkel) and make it available to GitHub Copilot. | The page was blocked by the workspace proxy, so Sanjay saved it locally. It was read in full before use, then packaged as a skill. The saved page was then **removed from `docs/`** (third-party content). The skill lives at `.claude/skills/html-graphs/` with `reference.html` **git-ignored** (fetch instructions in its README). Copilot also loads project skills from `.claude/skills`, so it isn't duplicated in `.github/skills`. | `.claude/skills/html-graphs/README.md` |
| 9 | Is Ansible an appropriate solution? | **Partly.** Good for snapshot assessment, configuration audit, remediation and deploying collectors. Poor or unsuitable for trends, true peaks, alerting and connection capture. Ansible should be the **control plane**, with sizing decisions based on continuous data. | Analysis §7, D15; spec §2.1 |
| 10 | Review a Go agent that collects locally, with Ansible assembling the report. | The architecture is sound and Go suits it, **but** PCP already does collect-locally/pull-later on RHEL with vendor support; a root daemon on trading hosts is a product to own and a long approval path; pulling via Ansible gives no alerting; and existing enterprise monitoring should be checked first. | Analysis §8.1–§8.3 |
| 11 | Is PCP always available on RHEL? | It's always *available* in RHEL's repositories, but not necessarily *installed* or running. `pcp-zeroconf` is recommended (10 s logging, per-process data, services enabled). The bcc PMDA needs root and `kernel-devel` matching the running kernel, which must be re-checked after kernel updates. | Analysis §8.5 legend; spec §5.11 |
| 12 | Add a check for PCP. | **Implemented**: read-only PCP readiness check (packages, services, interval, per-process logging, days of history, bcc/kernel headers), findings, report section, `pcp.csv`. | Spec v1.3 FR-20, §5.11; `tests/test_pcp.py` |
| 13 | What would a Go agent cover if it ran only as the JVMs' own user? | Everything in spec v1.0–v1.3 for its own user's JVMs, plus continuous history. It misses only eBPF-level network accounting, very short-lived connections and other users' JVMs. No root daemon needed. | Analysis §8.4 (option C2) |
| 14 | Mark all features requiring root, and which PCP can provide. | Privilege and coverage matrix of 35 features (Any user / Same user / ROOT; PCP source). Root is only needed for conntrack entries, eBPF network accounting, one collector covering all users, and remediation. PCP's gaps (notably JVM heap/GC from hsperfdata and the connection map) are all readable as the JVM's user. | Analysis §8.5 |
| 15 | How can Geneos be used? Add an Ansible Geneos install. | Geneos is the likely continuous collector: Netprobe plugins for host and process metrics, the Caplin integration, Gateway rules for alerting, Gateway Hub / ITRS Analytics for history, Capacity Planner for forecasting. Spot complements it as a **Toolkit sampler** (planned FR-22). **Implemented** the `geneos_netprobe` role: RPM or tarball install, one hardened systemd unit per instance (including app-user instances), optional Self-Announcing setup file and TLS, no Gateway changes. | Analysis §8.6, matrix Geneos column, D16–D17; spec v1.4 FR-21, §7b; `tests/geneos/` |
| 16 | Risks of a remote JMX port, a JVM flag change and auth/TLS on every app? | JMX is a management interface (operations, secrets readable via arguments and properties, deserialization surface, credential sprawl, TLS upkeep, new ports, no audit trail). Operationally: a change and restart for every JVM, startup failures from bad monitoring config, port management, periodic full GCs from RMI distributed GC, and thread-dump safepoints. | Analysis §8.6.1 |
| 17 | Record the advantages of the hsperfdata approach. | Twelve advantages, including: no JVM change or restart, can't affect the JVM, no port or credentials, least privilege, no secret exposure. Limitations and mitigations are listed alongside. **Decision: hsperfdata by default, JMX by exception.** | Analysis §8.6.2–§8.6.4, D18 |
| 18 | Move all artifacts and discussion into the repo. | Added this log, `tests/` (all harnesses used during development) and `docs/images/` (sample report screenshots). | This file |
| 19 | `/init`: create a `CLAUDE.md` for future Claude Code sessions. | Added `CLAUDE.md` at the repo root: commands (playbooks, lint, tests), the assessment pipeline (probe → per-host JSON → controller-side renderer) and conventions (role variable prefixes, JVM flags never changed). | `CLAUDE.md` |
| 20 | Using html-graphs, add a CPU/memory meter per host to the report. | New **Host CPU and memory** section above the Hosts table: one card per host (worst status first) with a native `<meter>` for CPU and for memory used, coloured from the same thresholds as the Hosts table. Written for a self-contained report, so the reference page's colour tokens and gauge CSS were not used. Checked by calling the renderer with fake hosts; not yet viewed in a browser (`tests/render_fleet.py` needs Linux). | `render_report.py` (`host_meters`); spec change log **not yet updated** |

| 21 | How does a local collector agent complement PCP, and what languages besides Go should be considered? | The agent fills PCP's gaps (JVM heap/GC from hsperfdata, the connection map, labels and findings), all readable as the JVM's user. Alternatives weighed: Python 3.6 on `platform-python`, custom PCP PMDA, Rust, C, Java, shell/awk. **Decision: `spot-agent`, written in Go, running as the JVMs' user (D19).** | Analysis §8.4, §10 D19 |

| 22 | Geneos is not available in all environments, and its features still need a replacement. | `spot-agent` plus PCP must replace what Geneos provides where it is absent: continuous collection, alerting, retained history and forecasting. Where Geneos exists, `spot-agent` feeds it. **Decision D20.** Open: which backend provides alerting, history and forecasting without Geneos (Q4). | Analysis §10 D20 |

| 23 | Consider Prometheus for alerting where Geneos does not exist; forecasting is report-based. | `spot-agent` exposes a Prometheus `/metrics` endpoint; Spot ships example alert rules; no alerting inside the agent. Forecasting is produced in the Spot report from retained history. **Decision D21** (Prometheus proposed, to confirm per environment). Narrows Q4. | Analysis §10 D21 |

| 24 | Geneos is in Production, not in test or development. | Environment split fixed: **Production** uses Geneos (`spot-agent` feeds it via FR-22 Toolkit output, covering only its gaps); **test and development** use `spot-agent` + Prometheus for alerting and report-based forecasting (D20, D21). Closes the "which environments" part of Q4. | Analysis §10 D21 |

| 25 | Prometheus with Alertmanager is not known to be available yet, so Spot must be the stand-in. | Spot deploys and configures Prometheus and Alertmanager in test and development through a new opt-in role (scrape targets for `spot-agent`, example alert rules, routing); where they already exist it only supplies scrape config and rules. Prometheus retention supplies test/dev history for the report forecast. **Decision D22.** Narrows Q4. | Analysis §10 D22 |

| 26 | What collects history and for how long? Spot may be collector and store, kept to 2 weeks, 4 at most, to keep storage cost low. | Test/dev: `spot-agent` → Spot-deployed Prometheus, **2 weeks default, 4 weeks maximum**, with time and size caps. Production stays on Geneos. Raw history this short cannot show month-end or quarter-end peaks, so a small long-retained **rollup** (daily peaks, p95, averages) feeds the report-based forecast. Connection data exported as aggregates only. **Decision D23.** Closes the retention part of Q4. | Analysis §10 D23 |

| 27 | Hold on to these decisions and write the `spot-agent` specification. | New [spot-agent-specification.md](spot-agent-specification.md) (draft v0.1): requirements FR-23 – FR-32 and agent NFRs, architecture, collectors, Prometheus endpoint and metric catalogue, Geneos one-shot mode, security, milestones M1–M5, tests, and 10 open items. Main specification updated to v1.5 (change log, FR pointer, §2.1, §4.1, §12). Items not decided by you are marked **Proposed**. | Spot-agent spec; spec v1.5 |

| 28 | Production will also need the agent. | Production runs `spot-agent` as the Netprobe Toolkit sampler (`once --format geneos`), so milestone M4 is committed, not conditional. **Decision D24.** Closes agent-spec open item 7 apart from whether Production also runs daemon mode. | Analysis §10 D24; agent spec §1.1, §10 |

| 29 | Is hsperfdata always available, or must it be requested? And the JVM versions in use are 8 through 21. | HotSpot writes it by default (`UsePerfData`); it is missing with `-XX:-UsePerfData` or `-XX:+PerfDisableSharedMem`, after `/tmp` cleaning, on non-HotSpot JVMs, and for other users' JVMs. **Supported range recorded as Java 8–21** in the agent spec §1.3 (with the version differences to handle and a version-matrix test) and in spec §8. Differences listed are my understanding, to be validated on real JVMs. | Agent spec §1.3, §8; spec §8 |

## 2. Decisions

D1–D24 are recorded with their rationale in [background analysis §10](background-analysis.md). In brief:

| # | Decision |
|---|---|
| D1 | Java application tier first; RabbitMQ and Liberator in phase 2 |
| D2 | Separate read-only assessment from opt-in tuning |
| D3 | Self-contained probe via the `script` module on `platform-python`, no fact gathering |
| D4 | Read JVM metrics from hsperfdata, never attach to a JVM |
| D5–D9 | Thresholds evaluated on the host and the report on the controller; thresholds overridable; JVM flags not automated; no restarts by default in tuning; reports and real inventory kept out of git |
| D10–D14 | `libjvm.so` discovery and labels; per-JVM disk I/O and device-level saturation; connection map from `/proc` with `ss` throughput as a lower bound; endpoint naming on the controller; eBPF connection logging deferred |
| D15 | Ansible is the control plane, not the measurement system |
| D16 | Continuous collector **pending**: Geneos → PCP → same-user Go agent or custom PMDA for gaps; no root Go agent |
| D17 | Netprobe deployment automated in Spot; Gateway configuration not |
| D18 | hsperfdata by default; remote JMX only by exception, loopback-bound and read-only |
| D19 | Local collector is `spot-agent`, written in Go, running as the JVMs' own user (no root); settles Go vs PMDA in D16 |
| D20 | Geneos is not in every environment: `spot-agent` plus PCP must replace its collection, alerting, history and forecasting where absent, and feed Geneos where present. Overrides D16's Geneos-first order |
| D21 | Geneos is in Production only. Without Geneos (test, development): Prometheus for alerting (agent exposes `/metrics`, Spot ships example rules); forecasting is report-based |
| D22 | Prometheus and Alertmanager are not known to exist in test/dev, so Spot deploys and configures them (new opt-in role); its Prometheus retention is the test/dev history |
| D23 | Test/dev: Spot is collector and store; Prometheus keeps 2 weeks (max 4) with time and size caps. A small long-retained rollup of daily peaks/p95/averages feeds the report forecast. Connections exported as aggregates |
| D24 | Production needs `spot-agent` too: it runs as the Netprobe Toolkit sampler (M4 committed) |

## 3. Implementation status

| Component | Status |
|---|---|
| Assessment playbook and probe (spec v1.0) | Implemented; tested off-RHEL |
| PCP readiness check (spec v1.3) | Implemented; tested with simulated hosts |
| Tuning playbook | Implemented; syntax, lint and templates checked only (needs RHEL) |
| `geneos_netprobe` role (spec v1.4) | Implemented; tested with a fake Netprobe (needs RHEL and the real RPM) |
| Per-host CPU/memory meters in the report | Implemented; HTML output checked, not yet viewed in a browser; not yet in the specification |
| Spec v1.1 additions (per-JVM disk/network I/O, `libjvm.so` discovery, labels, connection map, dependency report, non-systemd limits) | **Specified, not implemented**: awaiting review |
| FR-22 Geneos Toolkit output (`--format geneos`) | **Planned** |
| `spot-agent` (Go, same-user collector, D19) | **Specified (draft v0.1), not implemented** |
| `spot_agent` and `spot_prometheus` roles, alert rules, rollup and forecast stage (D21–D23) | **Decided, not specified** in detail (listed in spot-agent spec §9) |

## 4. Open items

1. **Review** the analysis and specification v1.1–v1.4, and answer these open questions (all feed the spec v1.1 network additions):
   - **Q1 – JVM labels (`jcap_label_properties`):** Which `-D` system properties do your Java apps set that identify the service (app name, environment, instance id)? The report uses them to tell JVMs apart when process name and working directory are ambiguous.
   - **Q2 – Port labels (`jcap_port_labels`):** Which TCP ports map to which services (Caplin Liberator, RabbitMQ, in-house services)? The connection map uses them to name peers.
   - **Q3 – Network thresholds:** At what level should the report flag network trouble: how many `CLOSE_WAIT` sockets, and how large a send/receive queue backlog? No defaults are set yet.
   - **Q4 – Replacing Geneos (D20, D21):** Alerting is proposed as Prometheus and forecasting as report-based. Geneos is in Production only; test and development have none. Prometheus and Alertmanager are not known to exist, so Spot deploys them (D22). Still open: Do any test or development environments already run them (Spot then supplies only config and rules)? Retention is settled (2 weeks, max 4: D23); open: where are the long-term rollups stored and for how long (controller `reports/`, a file on the Prometheus host), and who produces them (the renderer, or a scheduled Spot run)? Where does Alertmanager send alerts (email, chat, ticketing)? Production history comes from Geneos (Gateway Hub / ITRS Analytics), so should the forecast read from it there?
2. **Geneos questions** for the monitoring team (analysis §8.6): Netprobe coverage and user, JMX status, history store and retention, Capacity Planner licence, Caplin integration, Toolkit and Self-Announcing process.
3. **Confirm the continuous collector scope (D16/D19).** `spot-agent` in Go is decided (D19), and D20 requires it to cover Geneos's features where Geneos is absent; where Geneos is present, its scope shrinks to the gaps. Run the assessment first: its PCP check shows existing history. Then specify `spot-agent` (requirements, output format, deployment role).
4. **Check the RHEL 8 build** for `/tmp` cleaning of `hsperfdata_*`, and for JVMs started with `-XX:+PerfDisableSharedMem` / `-XX:-UsePerfData` (the assessment reports these).
5. **Validate on RHEL 8 UAT** (spec §10 "To do" rows):
   - the assessment on real hosts and JDKs
   - the tuning apply and rollback
   - the Geneos role with the real RPM and a Gateway
   - the PCP check on real hosts
6. **Implement** spec v1.1 after review, then FR-22.
7. **Push** the local commits, and commit this log update.
8. **Spec and test for the meters:** add a spec change-log entry, check the report in a browser, and run `tests/render_fleet.py` on Linux/WSL.

## 5. Not in the repository, by design

| Item | Why |
|---|---|
| `reference.html` for the html-graphs skill | Third-party page (Keith Cirkel); git-ignored. Fetch it as described in `.claude/skills/html-graphs/README.md` |
| `html-graphs.skill` package | Contains the same third-party page; delivered separately in the chat |
| `java-capacity.zip` (first delivery) | Superseded by the repository contents |
| Generated reports (`reports/`, `tests/out/`) | Contain hostnames and process details; git-ignored |

## 6. References consulted

**Red Hat**
- PCP with eBPF (bcc PMDA): https://redhat.com/en/blog/monitoring-ebpf-based-metrics
- Tracing TCP sessions with bcc on RHEL 8: https://docs.redhat.com/ja/documentation/red_hat_enterprise_linux/8/html/configuring_and_managing_networking/tracing-tcp-sessions_network-tracing-using-the-bpf-compiler-collection
- Logging performance data with pmlogger (RHEL 8): https://access.redhat.com/documentation/en/red_hat_enterprise_linux/8/html/monitoring_and_managing_system_status_and_performance/logging-performance-data-with-pmlogger_monitoring-and-managing-system-status-and-performance
- Logging performance data with pmlogger (RHEL 9): https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/monitoring_and_managing_system_status_and_performance/logging-performance-data-with-pmlogger_monitoring-and-managing-system-status-and-performance
- Setting up PCP (RHEL 10): https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/10/html/monitoring_and_managing_system_status_and_performance/setting-up-pcp
- pcp-zeroconf: https://access.redhat.com/kb/3115691
- PCP data sheet: https://access.redhat.com/kb/3119481
- pmdaproc man page: https://man.archlinux.org/man/pmdaproc.1.en

**ITRS Geneos**
- JMX plugin: https://docs.itrsgroup.com/docs/geneos/7.9.0/collection/jmx-server/
- Netprobe plugins: https://devdocs.itrsgroup.com/docs/geneos/5.0.0/Netprobe/netprobe_accord_links.htm
- Netprobe Linux install: https://docs.itrsgroup.com/docs/geneos/6.1.0/Netprobe/install/quickstart-linux-and-other-platforms.html
- Netprobe command-line options: https://docs.itrsgroup.com/docs/geneos/7.8.0/collection/netprobe/configuration/netprobe-command-line-options/
- Gateway Hub: https://docs.itrsgroup.com/docs/geneos-gateway-hub/current/index.html
- Geneos and Caplin: https://www.itrsgroup.com/products/geneos/integrations-and-plugins/monitoring-caplin

**Caplin**
- Prometheus metrics: https://docs.caplin.com/developer/caplin-platform/datasource/datasource-monitoring-liberator-prometheus-alerting

**Other**
- GitHub Copilot skills (CLI): https://docs.github.com/ja/copilot/how-tos/copilot-cli/customize-copilot/add-skills
- GitHub Copilot skills (cloud agent): https://docs.github.com/ja/copilot/how-tos/use-copilot-agents/cloud-agent/create-skills
- html-graphs: https://www.keithcirkel.co.uk/html-graphs/
