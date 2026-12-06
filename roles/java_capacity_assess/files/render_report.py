#!/usr/bin/env python3
"""
render_report.py - build the fleet capacity report from raw/<host>.json
files written by java_capacity_probe.py. Runs on the Ansible controller.

Writes into --run-dir:
  report.html   self-contained HTML report (no external assets)
  findings.csv  one row per finding, worst first
  jvms.csv      one row per JVM
  pcp.csv       one row per host: PCP installed / recording / history
  hosts.csv     one row per host
  summary.json  fleet totals (used by the playbook for gating)
"""
import argparse
import csv
import glob
import html
import json
import os
import sys
from datetime import datetime

SEV_ORDER = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}


def esc(v):
    return "" if v is None else html.escape(str(v))


def fmt(v, suffix=""):
    return "&ndash;" if v is None else "%s%s" % (esc(v), suffix)


def load(run_dir):
    results = {}
    for path in sorted(glob.glob(os.path.join(run_dir, "raw", "*.json"))):
        name = os.path.splitext(os.path.basename(path))[0]
        with open(path) as fh:
            results[name] = json.load(fh)
    return results


def worst_disk(h):
    disks = h.get("disks") or []
    if not disks:
        return None, None
    d = max(disks, key=lambda x: x.get("used_pct") or 0)
    return d.get("mount"), d.get("used_pct")


def pcp(h):
    """PCP block of a host record (empty for probes older than this feature)."""
    return h.get("pcp") or {}


PCP_BADGE = {"recording": "OK", "installed-not-recording": "WARNING", "absent": "UNREACHABLE"}


def host_status(r):
    s = r["summary"]
    if s.get("CRITICAL"):
        return "CRITICAL"
    if s.get("WARNING"):
        return "WARNING"
    return "OK"


def write_csvs(run_dir, results):
    with open(os.path.join(run_dir, "findings.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["host", "severity", "scope", "check", "value", "detail", "recommendation"])
        rows = []
        for host, r in results.items():
            for f in r["findings"]:
                rows.append([host, f["severity"], f["scope"], f["check"], f["value"],
                             f["detail"], f["recommendation"]])
        rows.sort(key=lambda x: (SEV_ORDER[x[1]], x[0]))
        w.writerows(rows)

    with open(os.path.join(run_dir, "hosts.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["host", "status", "os", "vcpus", "cpu_util_pct", "cpu_steal_pct", "load_per_vcpu",
                    "mem_total_gb", "mem_available_pct", "swap_used_gb", "swap_in_pages_per_sec",
                    "jvm_count", "jvm_projected_footprint_pct", "worst_disk_mount", "worst_disk_used_pct",
                    "tcp_retrans_pct", "thp", "tuned_profile", "pcp_status", "pcp_history_days",
                    "pcp_interval_s", "critical", "warning", "info"])
        for host, r in results.items():
            h = r["host"]
            m, p = worst_disk(h)
            w.writerow([host, host_status(r), h.get("os"), h.get("vcpus"), h.get("cpu_util_pct"),
                        h.get("cpu_steal_pct"), h.get("load_per_vcpu"), h.get("mem_total_gb"),
                        h.get("mem_available_pct"), h.get("swap_used_gb"), h.get("swap_in_pages_per_sec"),
                        len(r["jvms"]), h.get("jvm_projected_footprint_pct"), m, p,
                        h.get("tcp_retrans_pct"), h.get("thp"), h.get("tuned_profile"),
                        pcp(h).get("status"), pcp(h).get("history_days"), pcp(h).get("interval_min_s"),
                        r["summary"]["CRITICAL"], r["summary"]["WARNING"], r["summary"]["INFO"]])

    cols = ["label", "pid", "unit", "user", "java_version", "gc_policy", "uptime_h",
            "heap_max_mb", "heap_used_mb", "old_floor_pct", "gc_overhead_window_pct",
            "gc_overhead_lifetime_pct", "metaspace_used_mb", "rss_mb", "swap_mb", "threads",
            "fds", "fd_limit", "fd_usage_pct", "cpu_cores_used", "cpu_pct_of_host"]
    with open(os.path.join(run_dir, "jvms.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["host"] + cols + ["xmx_mb", "gc_logging", "heap_dump_on_oom"])
        for host, r in results.items():
            for j in r["jvms"]:
                f = j.get("flags", {})
                w.writerow([host] + [j.get(c) for c in cols] +
                           [f.get("xmx_mb"), f.get("gc_logging"), f.get("heap_dump_on_oom")])

    with open(os.path.join(run_dir, "pcp.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["host", "status", "packages", "pmcd", "pmlogger", "pmlogger_enabled", "interval_min_s",
                    "logs_per_process", "history_days", "history_oldest", "archive_mb", "pmdas",
                    "bcc_pmda", "bcc_modules", "kernel", "kernel_devel_matching"])
        for host, r in results.items():
            c = pcp(r["host"])
            act, ena = c.get("services_active") or {}, c.get("services_enabled") or {}
            pk = c.get("packages")
            w.writerow([host, c.get("status"),
                        "rpm unavailable" if pk is None else " ".join("%s-%s" % kv for kv in sorted(pk.items())),
                        act.get("pmcd"), act.get("pmlogger"), ena.get("pmlogger"), c.get("interval_min_s"),
                        c.get("logs_per_process"), c.get("history_days"), c.get("history_oldest"),
                        c.get("archive_mb"), " ".join(c.get("pmdas") or []), c.get("bcc_pmda"),
                        " ".join(c.get("bcc_modules") or []), c.get("kernel"), c.get("kernel_devel_matching")])


CSS = """
body{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;margin:24px;color:#1d2433;background:#f7f8fa}
h1{font-size:22px;margin:0 0 4px} h2{font-size:17px;margin:28px 0 10px}
.sub{color:#5b6478;font-size:13px;margin-bottom:18px}
.cards{display:flex;gap:12px;flex-wrap:wrap}
.card{background:#fff;border:1px solid #e3e6ec;border-radius:8px;padding:12px 16px;min-width:120px}
.card .n{font-size:24px;font-weight:600}.card .l{font-size:12px;color:#5b6478}
table{border-collapse:collapse;width:100%;background:#fff;border:1px solid #e3e6ec;font-size:12.5px}
th,td{padding:6px 8px;border-bottom:1px solid #eef0f4;text-align:left;vertical-align:top}
th{background:#f0f2f6;font-weight:600;position:sticky;top:0}
td.num{text-align:right;font-variant-numeric:tabular-nums}
.CRITICAL{color:#fff;background:#c62828}.WARNING{color:#3b2a00;background:#f9c74f}
.INFO{color:#fff;background:#4a6fa5}.OK{color:#fff;background:#2e7d32}.UNREACHABLE{color:#fff;background:#555}
.badge{display:inline-block;padding:1px 7px;border-radius:10px;font-size:11px;font-weight:600}
.hot{background:#fdecea}.warm{background:#fff6dc}
.note{font-size:12px;color:#5b6478;margin-top:6px}
details{margin-top:4px} summary{cursor:pointer;color:#4a6fa5}
.meters{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}
.hostmeter{background:#fff;border:1px solid #e3e6ec;border-radius:8px;padding:10px 14px}
.hostmeter h3{font-size:13px;margin:0 0 8px;display:flex;justify-content:space-between;align-items:center}
.hostmeter label{display:grid;grid-template-columns:1fr auto;align-items:baseline;gap:3px 10px;margin-bottom:8px;font-size:12px}
.hostmeter label small{color:#5b6478;font-variant-numeric:tabular-nums}
.hostmeter meter{grid-column:1/-1}
meter{display:block;width:100%;height:.6rem;appearance:none;border:0;border-radius:.3rem;background:#e3e6ec;overflow:hidden}
meter::-webkit-meter-bar{height:100%;border:0;border-radius:inherit;background:#e3e6ec}
meter::-webkit-meter-optimum-value{background:#2e7d32}
meter::-webkit-meter-suboptimum-value{background:#e0a100}
meter::-webkit-meter-even-less-good-value{background:#c62828}
meter::-moz-meter-bar{background:#2e7d32}
meter:-moz-meter-sub-optimum::-moz-meter-bar{background:#e0a100}
meter:-moz-meter-sub-sub-optimum::-moz-meter-bar{background:#c62828}
"""


def cell_class(v, warn, crit, higher_bad=True):
    if v is None:
        return ""
    if higher_bad:
        return "hot" if v >= crit else ("warm" if v >= warn else "")
    return "hot" if v <= crit else ("warm" if v <= warn else "")


def pcp_cell(c):
    st = c.get("status")
    if not st:
        return "&ndash;"
    extra = " %sd" % c.get("history_days") if st == "recording" else ""
    return "<span class='badge %s'>%s</span>%s" % (PCP_BADGE.get(st, "INFO"), esc(st), esc(extra))


def meter(label, value, low, high, detail):
    """A <meter> wrapped in its <label> (value against a limit; low/high split the colour regions)."""
    if value is None:
        return "<label>%s<small>n/a</small></label>" % esc(label)
    return ("<label>%s<small>%s</small><meter value='%s' min='0' max='100' low='%s' high='%s' optimum='0'>"
            "</meter></label>" % (esc(label), esc(detail), esc(round(value, 1)), low, high))


def host_meters(results, th):
    cpu_w, cpu_c = th.get("cpu_util_warn", 70), th.get("cpu_util_crit", 85)
    mem_w, mem_c = 100 - th.get("mem_available_warn_pct", 20), 100 - th.get("mem_available_crit_pct", 10)
    out = ["<h2>Host CPU and memory</h2><div class='meters'>"]
    for host, r in sorted(results.items(), key=lambda kv: (SEV_ORDER.get(host_status(kv[1]), 3), kv[0])):
        h = r["host"]
        st = host_status(r)
        cpu = h.get("cpu_util_pct")
        avail, total = h.get("mem_available_pct"), h.get("mem_total_gb")
        used = None if avail is None else 100 - avail
        mem_detail = "%s%% of %s GB" % (fmt(used), fmt(total)) if used is not None else ""
        out.append("<section class='hostmeter'><h3>%s<span class='badge %s'>%s</span></h3>%s%s</section>" % (
            esc(host), st, st,
            meter("CPU", cpu, cpu_w, cpu_c, "%s%% of %s vCPU" % (fmt(cpu), fmt(h.get("vcpus")))),
            meter("Memory", used, mem_w, mem_c, mem_detail)))
    out.append("</div>")
    return "".join(out)


def render_html(run_dir, results, missing):
    th = {}
    for r in results.values():
        th = r.get("thresholds", th)
    total = {"CRITICAL": 0, "WARNING": 0, "INFO": 0}
    for r in results.values():
        for k in total:
            total[k] += r["summary"].get(k, 0)
    jvm_count = sum(len(r["jvms"]) for r in results.values())
    status_counts = {"CRITICAL": 0, "WARNING": 0, "OK": 0}
    for r in results.values():
        status_counts[host_status(r)] += 1

    out = ["<!DOCTYPE html><html><head><meta charset='utf-8'><title>Java host capacity report</title>",
           "<style>%s</style></head><body>" % CSS,
           "<h1>Java host capacity report</h1>",
           "<div class='sub'>Generated %s &middot; %d host(s) assessed &middot; %d JVM(s)</div>"
           % (datetime.now().strftime("%Y-%m-%d %H:%M"), len(results), jvm_count),
           "<div class='cards'>"]
    for label, n, cls in [("Hosts CRITICAL", status_counts["CRITICAL"], "CRITICAL"),
                          ("Hosts WARNING", status_counts["WARNING"], "WARNING"),
                          ("Hosts OK", status_counts["OK"], "OK"),
                          ("Not assessed", len(missing), "UNREACHABLE"),
                          ("Critical findings", total["CRITICAL"], ""),
                          ("Warnings", total["WARNING"], "")]:
        out.append("<div class='card'><div class='n'>%d</div><div class='l'>%s%s</div></div>"
                   % (n, "<span class='badge %s'>&nbsp;</span> " % cls if cls else "", label))
    out.append("</div>")
    out.append("<div class='note'>Figures are a %s-second sample per host. Run during peak trading hours and "
               "confirm trends with PCP/sar history and GC logs before resizing.</div>"
               % next(iter(results.values()))["host"]["sample_seconds"] if results else "")

    if missing:
        out.append("<h2>Not assessed</h2><p>%s</p>" % ", ".join(
            "<span class='badge UNREACHABLE'>%s</span>" % esc(m) for m in missing))

    if results:
        out.append(host_meters(results, th))

    # hosts
    out.append("<h2>Hosts</h2><table><tr><th>Host</th><th>Status</th><th>vCPU</th><th>CPU %</th><th>Steal %</th>"
               "<th>Load/vCPU</th><th>RAM GB</th><th>Avail %</th><th>Swap used GB</th><th>JVMs</th>"
               "<th>JVM heap commit % RAM</th><th>Fullest disk</th><th>TCP retrans %</th><th>THP</th><th>tuned</th>"
               "<th>PCP</th></tr>")
    for host, r in sorted(results.items(), key=lambda kv: (SEV_ORDER.get(host_status(kv[1]), 3), kv[0])):
        h = r["host"]
        st = host_status(r)
        m, p = worst_disk(h)
        out.append(
            "<tr><td>%s</td><td><span class='badge %s'>%s</span></td><td class='num'>%s</td>"
            "<td class='num %s'>%s</td><td class='num'>%s</td><td class='num %s'>%s</td><td class='num'>%s</td>"
            "<td class='num %s'>%s</td><td class='num'>%s</td><td class='num'>%d</td><td class='num %s'>%s</td>"
            "<td class='%s'>%s</td><td class='num'>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                esc(host), st, st, fmt(h.get("vcpus")),
                cell_class(h.get("cpu_util_pct"), th.get("cpu_util_warn", 70), th.get("cpu_util_crit", 85)),
                fmt(h.get("cpu_util_pct")), fmt(h.get("cpu_steal_pct")),
                cell_class(h.get("load_per_vcpu"), th.get("load_per_vcpu_warn", 1), th.get("load_per_vcpu_crit", 1.5)),
                fmt(h.get("load_per_vcpu")), fmt(h.get("mem_total_gb")),
                cell_class(h.get("mem_available_pct"), th.get("mem_available_warn_pct", 20),
                           th.get("mem_available_crit_pct", 10), False),
                fmt(h.get("mem_available_pct")), fmt(h.get("swap_used_gb")), len(r["jvms"]),
                cell_class(h.get("jvm_projected_footprint_pct"), th.get("jvm_footprint_warn_pct", 80),
                           th.get("jvm_footprint_crit_pct", 95)),
                fmt(h.get("jvm_projected_footprint_pct")),
                cell_class(p, th.get("disk_used_warn_pct", 80), th.get("disk_used_crit_pct", 90)),
                "%s %s%%" % (esc(m), esc(p)) if m else "&ndash;",
                fmt(h.get("tcp_retrans_pct")), fmt(h.get("thp")), fmt(h.get("tuned_profile")),
                pcp_cell(pcp(h))))
    out.append("</table>")

    # JVMs
    out.append("<h2>JVMs</h2><table><tr><th>Host</th><th>JVM</th><th>Java</th><th>GC</th><th>Uptime h</th>"
               "<th>Max heap MB</th><th>Old-gen floor %</th><th>GC % (sample)</th><th>GC % (lifetime)</th>"
               "<th>RSS MB</th><th>Swap MB</th><th>Threads</th><th>FD %</th><th>CPU cores</th>"
               "<th>GC log</th><th>Heap dump</th></tr>")
    rows = []
    for host, r in results.items():
        for j in r["jvms"]:
            rows.append((host, j))
    rows.sort(key=lambda hj: -(hj[1].get("old_floor_pct") or 0))
    for host, j in rows:
        f = j.get("flags", {})
        out.append(
            "<tr><td>%s</td><td>%s<br><span class='note'>pid %s &middot; %s</span></td><td>%s</td><td>%s</td>"
            "<td class='num'>%s</td><td class='num'>%s</td><td class='num %s'>%s</td><td class='num %s'>%s</td>"
            "<td class='num %s'>%s</td><td class='num'>%s</td><td class='num %s'>%s</td><td class='num'>%s</td>"
            "<td class='num %s'>%s</td><td class='num'>%s</td><td>%s</td><td>%s</td></tr>" % (
                esc(host), esc(j.get("label")), esc(j.get("pid")), esc(j.get("user")),
                fmt(j.get("java_version")), fmt(j.get("gc_policy")), fmt(j.get("uptime_h")),
                fmt(j.get("heap_max_mb")),
                cell_class(j.get("old_floor_pct"), th.get("old_gen_floor_warn_pct", 70), th.get("old_gen_floor_crit_pct", 85)),
                fmt(j.get("old_floor_pct")),
                cell_class(j.get("gc_overhead_window_pct"), th.get("gc_overhead_warn_pct", 5), th.get("gc_overhead_crit_pct", 10)),
                fmt(j.get("gc_overhead_window_pct")),
                cell_class(j.get("gc_overhead_lifetime_pct"), th.get("gc_overhead_warn_pct", 5), th.get("gc_overhead_crit_pct", 10)),
                fmt(j.get("gc_overhead_lifetime_pct")), fmt(j.get("rss_mb")),
                "hot" if (j.get("swap_mb") or 0) > 0 else "", fmt(j.get("swap_mb")), fmt(j.get("threads")),
                cell_class(j.get("fd_usage_pct"), th.get("fd_usage_warn_pct", 70), th.get("fd_usage_crit_pct", 90)),
                fmt(j.get("fd_usage_pct")), fmt(j.get("cpu_cores_used")),
                "yes" if f.get("gc_logging") else "<b>no</b>", "yes" if f.get("heap_dump_on_oom") else "<b>no</b>"))
    out.append("</table><div class='note'>Old-gen floor = lowest old-generation occupancy seen during the sample, "
               "as % of its maximum: a proxy for the live data set. Sorted highest first.</div>")

    # PCP collection readiness
    pcp_rows = [(host, pcp(r["host"])) for host, r in results.items() if pcp(r["host"])]
    if pcp_rows:
        counts = {}
        for _, c in pcp_rows:
            counts[c.get("status")] = counts.get(c.get("status"), 0) + 1
        min_days = th.get("pcp_history_min_days", 30)
        enough = sum(1 for _, c in pcp_rows if c.get("status") == "recording" and (c.get("history_days") or 0) >= min_days)
        out.append("<h2>PCP collection (continuous history)</h2>")
        out.append("<div class='note'>%d recording &middot; %d installed but not recording &middot; %d absent &middot; "
                   "<b>%d of %d</b> host(s) have the %d+ days of history needed for sizing decisions.</div>" % (
                       counts.get("recording", 0), counts.get("installed-not-recording", 0), counts.get("absent", 0),
                       enough, len(pcp_rows), min_days))
        out.append("<table><tr><th>Host</th><th>Status</th><th>Packages</th><th>pmcd</th><th>pmlogger</th>"
                   "<th>Interval s</th><th>Per-process</th><th>History days</th><th>Oldest</th><th>Archives MB</th>"
                   "<th>bcc PMDA</th><th>Kernel headers</th></tr>")
        for host, c in sorted(pcp_rows, key=lambda hc: ({"installed-not-recording": 0, "absent": 1}.get(hc[1].get("status"), 2), hc[0])):
            act = c.get("services_active") or {}
            pk = c.get("packages")
            pk_txt = "rpm unavailable" if pk is None else (", ".join(sorted(pk)) or "none")
            days = c.get("history_days")
            iv = c.get("interval_min_s")
            out.append(
                "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td class='num %s'>%s</td><td>%s</td>"
                "<td class='num %s'>%s</td><td>%s</td><td class='num'>%s</td><td>%s</td><td>%s</td></tr>" % (
                    esc(host), pcp_cell(c), esc(pk_txt), fmt(act.get("pmcd")), fmt(act.get("pmlogger")),
                    "warm" if (iv or 0) > th.get("pcp_interval_max_s", 15) else "", fmt(iv),
                    {True: "yes", False: "<b>no</b>", None: "&ndash;"}[c.get("logs_per_process")],
                    "warm" if c.get("status") == "recording" and (days or 0) < min_days else "", fmt(days),
                    fmt(c.get("history_oldest")), fmt(c.get("archive_mb")),
                    ("yes (%s)" % esc(", ".join(c.get("bcc_modules") or []))) if c.get("bcc_pmda") else "no",
                    {True: "yes", False: "<b>missing</b>", None: "&ndash;"}[
                        True if c.get("kernel_build_dir") else c.get("kernel_devel_matching")]))
        out.append("</table>")

    # findings
    out.append("<h2>Findings and recommendations</h2><table><tr><th>Severity</th><th>Host</th><th>Scope</th>"
               "<th>Check</th><th>Value</th><th>Recommendation</th></tr>")
    allf = []
    for host, r in results.items():
        for f in r["findings"]:
            allf.append((host, f))
    allf.sort(key=lambda hf: (SEV_ORDER[hf[1]["severity"]], hf[0]))
    for host, f in allf:
        out.append("<tr><td><span class='badge %s'>%s</span></td><td>%s</td><td>%s</td><td>%s"
                   "%s</td><td>%s</td><td>%s</td></tr>" % (
                       f["severity"], f["severity"], esc(host), esc(f["scope"]), esc(f["check"]),
                       "<br><span class='note'>%s</span>" % esc(f["detail"]) if f["detail"] else "",
                       esc(f["value"]), esc(f["recommendation"])))
    out.append("</table></body></html>")

    with open(os.path.join(run_dir, "report.html"), "w") as fh:
        fh.write("\n".join(out))
    return total, status_counts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--expected-hosts", default="")
    a = ap.parse_args()

    results = load(a.run_dir)
    expected = [h for h in a.expected_hosts.split(",") if h]
    missing = sorted(set(expected) - set(results))

    write_csvs(a.run_dir, results)
    total, status_counts = render_html(a.run_dir, results, missing)
    summary = {
        "hosts_assessed": len(results), "hosts_not_assessed": missing,
        "critical": total["CRITICAL"], "warning": total["WARNING"], "info": total["INFO"],
        "hosts_with_critical": sorted(h for h, r in results.items() if r["summary"]["CRITICAL"]),
        "host_status": status_counts,
        "pcp_status": dict((st, sum(1 for r in results.values() if pcp(r["host"]).get("status") == st))
                           for st in ("recording", "installed-not-recording", "absent")),
    }
    with open(os.path.join(a.run_dir, "summary.json"), "w") as fh:
        json.dump(summary, fh, indent=1)

    print("Report: %s" % os.path.join(a.run_dir, "report.html"))
    print("Hosts assessed: %d, not assessed: %d (%s)" % (len(results), len(missing), ", ".join(missing) or "-"))
    print("Findings: CRITICAL=%d WARNING=%d INFO=%d" % (total["CRITICAL"], total["WARNING"], total["INFO"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
