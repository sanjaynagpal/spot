"""
Render a sample fleet report from simulated hosts (no inventory or RHEL needed).

Runs the real probe once on this machine, then clones its output for four
hosts with different PCP states (recording 40 d, recording 6 d / 60 s,
installed-not-recording, absent) and one unreachable host, and renders:

    python3 tests/render_fleet.py      # -> tests/out/fleet/report.html, *.csv, summary.json
"""
import copy, json, os, shutil, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
FILES = os.path.join(HERE, "..", "roles", "java_capacity_assess", "files")
sys.path.insert(0, FILES); sys.path.insert(0, HERE)
import java_capacity_probe as p
import test_pcp as t

base = json.loads(subprocess.check_output(
    [sys.executable, os.path.join(FILES, "java_capacity_probe.py"), "--sample-seconds", "1", "--samples", "1"]))
run = os.path.join(HERE, "out", "fleet")
shutil.rmtree(run, ignore_errors=True); os.makedirs(os.path.join(run, "raw"))
scenarios = {
    "javaapp01": (lambda r: t.setup(r, t.ZEROCONF_CFG, ["root", "pmcd", "proc", "linux"], days=40),
                  t.fake_cmd({"pcp", "pcp-zeroconf"}, {"pmcd": "active", "pmlogger": "active"}, True)),
    "javaapp02": (lambda r: t.setup(r, t.DEFAULT_CFG, ["root", "pmcd", "proc", "linux"], days=6),
                  t.fake_cmd({"pcp"}, {"pmcd": "active", "pmlogger": "active"}, True)),
    "javaapp03": (lambda r: t.setup(r, t.ZEROCONF_CFG, ["root", "pmcd"], days=3, age_h=50),
                  t.fake_cmd({"pcp"}, {"pmcd": "active", "pmlogger": "inactive"}, True)),
    "javaapp04": (lambda r: t.setup(r), t.fake_cmd(set(), {}, True)),
}
for host, (fs, cmd) in scenarios.items():
    root = tempfile.mkdtemp()
    try:
        fs(root); p.run_cmd = cmd
        d = copy.deepcopy(base); th = d["thresholds"]
        d["host"]["pcp"] = p.pcp_status(th)
        d["findings"] = p.evaluate(d["host"], d["jvms"], th)
        d["summary"] = {s: sum(1 for f in d["findings"] if f["severity"] == s) for s in ("CRITICAL", "WARNING", "INFO")}
        with open(os.path.join(run, "raw", host + ".json"), "w") as fh:
            json.dump(d, fh)
    finally:
        shutil.rmtree(root)
subprocess.check_call([sys.executable, os.path.join(FILES, "render_report.py"), "--run-dir", run,
                       "--expected-hosts", ",".join(list(scenarios) + ["javaapp05-unreachable"])])
