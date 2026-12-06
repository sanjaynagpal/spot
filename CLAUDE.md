# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Spot is an Ansible project for RHEL 8 Java application hosts. Three playbooks at the repo root, each backed by a role in `roles/`:

- `java_capacity_assess.yml` → `java_capacity_assess` (var prefix `jcap_`): **read-only** assessment, produces an HTML/CSV fleet report on the controller. Must stay safe under `--check`.
- `java_host_tuning.yml` → `java_host_tuning` (`jtune_`): opt-in OS baseline (tuned profile, systemd limit drop-ins, journald caps).
- `geneos_netprobe.yml` → `geneos_netprobe` (`jgeneos_`): opt-in ITRS Geneos Netprobe install, one systemd unit per instance.

`docs/specification.md` is the source of truth for requirements (FR-n, section numbers are referenced from code and tests); update it and its change log when behaviour changes. `docs/background-analysis.md` and `docs/session-log.md` hold design rationale.

## Commands

```bash
# Assess / tune (inventory defaults to inventory/hosts.ini; copy from hosts.example.ini)
ansible-playbook java_capacity_assess.yml -e jcap_targets=java_app -e jcap_sample_seconds=60
ansible-playbook java_host_tuning.yml -e jtune_targets=java_app_uat --check --diff

# Lint (production profile) and Python 3.6 compatibility of the probe
ansible-lint --offline java_capacity_assess.yml java_host_tuning.yml geneos_netprobe.yml
vermin -t=3.6- --violations roles/java_capacity_assess/files/java_capacity_probe.py

# Tests (no RHEL needed; outputs go to git-ignored tests/out/)
python3 tests/test_pcp.py            # exit 0 = pass; single test file
python3 tests/render_fleet.py        # then open tests/out/fleet/report.html
sudo sh tests/run_probe_live.sh      # needs a JDK
sudo sh tests/geneos/run.sh          # needs Ansible + root; checks idempotency (2nd run changed=0)
```

See `tests/README.md` for what each test covers and what still needs RHEL 8 UAT.

## Architecture

**Assessment pipeline** (`roles/java_capacity_assess/`): `tasks/prepare.yml` → `main.yml` → `report.yml`.
1. `files/java_capacity_probe.py` is pushed with the `script` module and run on each target under `/usr/libexec/platform-python` (Python 3.6). It must stay **stdlib-only, Python 3.6-compatible, and read-only**: it reads `/proc`, `/sys` and JVM `hsperfdata`; it never uses `jcmd`/`jstat`/`jmap`/JMX or signals a JVM. It evaluates thresholds itself and emits JSON including findings.
2. Per-host JSON lands in `reports/<timestamp>/raw/<host>.json` on the controller.
3. `files/render_report.py` (controller side) aggregates all hosts into `report.html`, the CSVs (`findings`, `jvms`, `hosts`, `pcp`) and `summary.json`. Unreachable hosts are rendered as "Not assessed".
4. Thresholds live in `defaults/main.yml` (`jcap_thresholds`, merged with overrides, so unset keys keep defaults). Adding a check usually means touching the probe, the thresholds, the renderer and the spec.

**Tuning/Geneos roles** use normal Ansible modules, so unlike the assessment they need a Python the installed ansible-core supports on the target (ansible-core 2.17+ drops Python 3.6; see README).

## Conventions

- Each role uses its own short variable prefix (`jcap_`, `jtune_`, `jgeneos_`); `.ansible-lint` skips `var-naming[no-role-prefix]` deliberately.
- JVM flags (`-Xmx`, GC logging, heap dump path) are never changed by Spot; they are only recommended in the report.
- `/etc/security/limits.conf` does not apply to systemd services, so limits are set via systemd drop-ins for the units in `jtune_service_units`. Restarts are opt-in (`jtune_restart_services=true`).
- `reports/` output and `tests/out/` are generated; don't commit them.
