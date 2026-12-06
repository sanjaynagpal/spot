# Spot tests

None of these need RHEL, real target hosts or a Geneos licence. Results and reports are written to
`tests/out/`, which is git-ignored.

| Test | What it checks | Needs | Run |
|---|---|---|---|
| `test_pcp.py` | PCP readiness check (spec §5.11) on five simulated hosts: PCP absent; plain `pcp` (60 s, 5 days, no per-process); `pcp-zeroconf` (10 s, 40 days, per-process); installed but `pmlogger` inactive; bcc PMDA without kernel headers and a `-t` interval in `control.d` | Python 3.6+ | `python3 tests/test_pcp.py` (exit code 0 = pass) |
| `render_fleet.py` | Report rendering for a simulated 4-host fleet with different PCP states plus one unreachable host: HTML sections, `pcp.csv`, `summary.json` | Python 3.6+ | `python3 tests/render_fleet.py`, then open `tests/out/fleet/report.html` |
| `run_probe_live.sh` | The probe against two real JVMs (G1 with `-Xmx128m`; Parallel with default heap and heap-dump flags): heap max for both collector layouts, old-gen floor, GC overhead, findings | JDK (`java`, `javac`); root to see other users' JVMs | `sudo sh tests/run_probe_live.sh` |
| `geneos/run.sh` | `geneos_netprobe` role with a fake Netprobe tarball, two instances (created `geneos` user, existing `tomcat` user), TLS and a Self-Announcing setup file: install, **idempotency** (second run `changed=0`), per-instance directory isolation, unit contents, and `--check` on a clean tree creating nothing | Ansible, root; no systemd needed (service start disabled) | `sudo sh tests/geneos/run.sh` |
| `inventory-localhost.ini` | Full assessment playbook against this machine | Ansible | see the comment in the file |

Static checks used during development:

```bash
ansible-lint --offline java_capacity_assess.yml java_host_tuning.yml geneos_netprobe.yml   # production profile
pip install vermin && vermin -t=3.6- --violations roles/java_capacity_assess/files/java_capacity_probe.py
```

**Not covered here (needs RHEL 8 UAT):**
- the assessment against real RHEL 8 hosts and JDK 8/11/17
- the tuning playbook apply and rollback
- the Geneos role with the real RPM, service start and Gateway connection
- the PCP check against real `pcp-zeroconf` hosts

See specification §10.
