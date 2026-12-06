"""
Unit tests for the probe's PCP collection-readiness check (specification §5.11).

Simulates PCP files, archives and rpm/systemctl output in a temp directory, so it
runs on any Linux/macOS machine with Python 3.6+ (no RHEL, PCP or root needed):

    python3 tests/test_pcp.py
"""
import datetime, os, sys, time, tempfile, shutil
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "roles", "java_capacity_assess", "files"))
import java_capacity_probe as p

def setup(root, cfg=None, pmdas=None, days=0, age_h=0.2, bcc_modules=None, sysconfig=None):
    for d in ["log", "etc/pmcd", "etc/pmlogger/control.d", "cfg", "bcc"]:
        os.makedirs(os.path.join(root, d), exist_ok=True)
    p.PCP_LOG_ROOT = os.path.join(root, "log")
    p.PCP_LOGGER_CONFIG = os.path.join(root, "cfg/config.default")
    p.PCP_PMCD_CONF = os.path.join(root, "etc/pmcd/pmcd.conf")
    p.PCP_CONTROL_FILES = [os.path.join(root, "etc/pmlogger/control")]
    p.PCP_CONTROL_DIR = os.path.join(root, "etc/pmlogger/control.d")
    p.PCP_SYSCONFIG = os.path.join(root, "sysconfig")
    p.PCP_BCC_CONF = os.path.join(root, "bcc/bcc.conf")
    if cfg is not None: open(p.PCP_LOGGER_CONFIG, "w").write(cfg)
    if pmdas is not None: open(p.PCP_PMCD_CONF, "w").write("# comment\n" + "\n".join(f"{x}\t1\tpipe\tbinary\t/x" for x in pmdas) + "\n[access]\n")
    if bcc_modules: open(p.PCP_BCC_CONF, "w").write("[pmda]\nmodules = " + ",".join(bcc_modules) + "\n")
    if sysconfig: open(p.PCP_SYSCONFIG, "w").write(sysconfig)
    if days:
        h = os.path.join(p.PCP_LOG_ROOT, "app01"); os.makedirs(h)
        now = time.time()
        today = datetime.date.today()
        for i in range(days):
            ds = (today - datetime.timedelta(days=i)).strftime("%Y%m%d")
            for ext in ("0.xz", "index", "meta.xz"):
                fn = os.path.join(h, f"{ds}.00.10.{ext}"); open(fn, "w").write("x" * 1000)
                t = now - i * 86400 - age_h * 3600; os.utime(fn, (t, t))
        open(os.path.join(h, "Latest"), "w").write("x")   # non-archive file ignored

def fake_cmd(pkgs, active, kdevel):
    def run(cmd, timeout=10):
        if cmd[0] == "rpm" and cmd[2] == "--qf":
            if pkgs is None: return None, ""
            return 0, "".join(f"{n} 5.3.7-20.el8_10\n" if n in pkgs else f"package {n} is not installed\n" for n in cmd[4:])
        if cmd[0] == "rpm":  # kernel-devel-<ver>
            return (0 if kdevel else 1), ""
        if cmd[0] == "systemctl":
            if active is None: return None, ""
            return 0, "\n".join(active.get(u, "inactive") for u in cmd[2:]) + "\n"
        return None, ""
    return run

ZEROCONF_CFG = """# pmlogger config
log mandatory on default { hinv.ncpu }
log advisory on every 10 sec {
    kernel.all.cpu
    proc.psinfo.utime
    hotproc.psinfo.rss
}
"""
DEFAULT_CFG = "log mandatory on default {\n kernel.all.cpu\n}\n# proc.psinfo is commented out\n"

def check(name, pcp_setup, cmd, expect_status, expect_checks):
    root = tempfile.mkdtemp()
    try:
        pcp_setup(root); p.run_cmd = cmd
        th = dict(p.DEFAULT_THRESHOLDS)
        host = {"pcp": p.pcp_status(th), "cpu_util_pct": 0, "load_per_vcpu": 0, "load_avg": [0,0,0], "vcpus": 1,
                "sample_seconds": 1, "cpu_steal_pct": 0, "cpu_iowait_pct": 0, "mem_available_pct": 90,
                "mem_available_gb": 1, "mem_total_gb": 1, "swap_in_pages_per_sec": 0, "thp": "madvise",
                "tuned_profile": "java-server", "disks": [], "nics": [], "tcp_retrans_pct": 0,
                "conntrack_count": None, "conntrack_max": None}
        f = [x for x in p.evaluate(host, [], th) if "PCP" in x["check"]]
        got = sorted((x["severity"], x["check"]) for x in f)
        ok = host["pcp"]["status"] == expect_status and got == sorted(expect_checks)
        print(("PASS" if ok else "FAIL"), name, "| status:", host["pcp"]["status"],
              "| days:", host["pcp"]["history_days"], "| interval:", host["pcp"]["interval_min_s"],
              "| per-proc:", host["pcp"]["logs_per_process"], "\n     findings:", got)
        if not ok: print("     expected:", expect_status, sorted(expect_checks)); return False
        return True
    finally:
        shutil.rmtree(root)

if __name__ != "__main__":
    results = []   # imported as fixtures (tests/render_fleet.py)
else:
  results = [
    check("1 absent (no rpm, no PCP files)", lambda r: setup(r), fake_cmd(None, None, None), "absent",
          [("INFO", "PCP not installed")]),
    check("2 plain 'pcp', 5 days, 60s default, no per-process", lambda r: setup(r, DEFAULT_CFG, ["root","pmcd","proc","linux"], days=5),
          fake_cmd({"pcp"}, {"pmcd":"active","pmlogger":"active"}, True), "recording",
          [("INFO","PCP history"),("INFO","PCP logging interval"),("INFO","PCP per-process logging off")]),
    check("3 pcp-zeroconf, 40 days, 10s, per-process", lambda r: setup(r, ZEROCONF_CFG, ["root","pmcd","proc","linux"], days=40, sysconfig='PMLOGGER_INTERVAL=10\n'),
          fake_cmd({"pcp","pcp-zeroconf"}, {"pmcd":"active","pmlogger":"active"}, True), "recording", []),
    check("4 installed, pmlogger inactive, stale archives", lambda r: setup(r, ZEROCONF_CFG, ["root","pmcd"], days=3, age_h=50),
          fake_cmd({"pcp"}, {"pmcd":"active","pmlogger":"inactive"}, True), "installed-not-recording",
          [("WARNING","PCP installed but not recording")]),
    check("5 bcc PMDA, no kernel-devel, -t 10s in control", lambda r: (setup(r, DEFAULT_CFG + "log advisory on every 1 min { proc.psinfo.rss }\n", ["root","pmcd","proc","bcc"], days=35, bcc_modules=["netproc","tcplife"]),
                                                                      open(os.path.join(r,"etc/pmlogger/control.d/local"),"w").write("LOCALHOSTNAME y n PCP_ARCHIVE_DIR/x -r -T24h10m -c config.default -t 10s\n")),
          fake_cmd({"pcp","pcp-pmda-bcc","bcc-tools"}, {"pmcd":"active","pmlogger":"active"}, False), "recording",
          [("WARNING","PCP bcc PMDA without kernel headers")]),
  ]
if __name__ == "__main__":
    print("\nALL PASS" if all(results) else "\nSOME FAILED")
    sys.exit(0 if all(results) else 1)
