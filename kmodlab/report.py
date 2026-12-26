# SPDX-License-Identifier: GPL-2.0-only
"""Self-contained HTML reports. Escape all data from the guest and run files."""
from collections import Counter
from html import escape
from pathlib import Path

from .ethernet import COUNTERS
from .releases import check_release


def e(value):
    return escape(str(value))


def page(folder, title, state, subtitle, body, filename="report.html"):
    style = Path(__file__).with_name("report.css").read_text()
    tone = "ok" if state == "passed" else "bad"
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{e(title)} | KmodLab</title><style>{style}</style></head>
<body><main><header><b><i></i>KmodLab</b><span>DRIVER TEST REPORT</span></header>
<section class="hero"><div><h1>{e(title)}</h1><p>{e(subtitle)}</p></div>
<strong class="{tone}">{e(state.upper())}</strong></section>
{body}<footer>KmodLab &nbsp; / &nbsp; Local diagnostics</footer></main></body></html>"""
    (folder / filename).write_text(html, encoding="utf-8")


def metrics(items):
    return '<div class="metrics">' + "".join(
        f'<div><small>{e(label)}</small><b>{e(value)}</b></div>' for label, value in items
    ) + "</div>"


def transfers(rows):
    phases = {"S": "Submitted", "C": "Completed", "E": "Submission errors"}
    groups = Counter(row["event"] for row in rows)
    failures = sum(row["event"] == "C" and row["status"].split(":")[0].startswith("-") for row in rows)
    bars = "".join(f'<div class="bar"><span>{label}</span><div><div class="fill {key}" '
                   f'style="width:{100 * groups[key] / len(rows):.2f}%"></div></div>'
                   f'<code>{groups[key]}</code></div>' for key, label in phases.items())
    records = "".join("<tr>" + "".join(f"<td>{e(row[key])}</td>" for key in
                      ("time_us", "event", "pipe", "status", "length")) + "</tr>" for row in rows)
    limit = " Capture limit reached." if len(rows) == 256 else ""
    noun = "completion" if failures == 1 else "completions"
    return f"""<section><h2>USB transfers</h2><p>Guest buses including root hubs.
    {failures} {noun} with negative status.{limit}</p>{bars}
    <details><summary>Inspect {len(rows)} usbmon events</summary>
    <p>S = submit, C = complete, E = submission error. A status of s denotes a setup request.</p>
    <div class="scroll"><table><thead><tr><th>Time (us)</th><th>Event</th><th>Pipe</th><th>Status</th>
    <th>Bytes</th></tr></thead><tbody>{records}</tbody></table></div></details></section>"""


def ethernet(data):
    labels = ("TX", "RX", "TX bytes", "RX bytes", "RX drop", "RX err", "TX drop", "TX err")

    def row(label, counts):
        cells = "".join(f"<td>{e(counts.get(field, '-'))}</td>" for field in COUNTERS)
        return f"<tr><td>{e(label)}</td>{cells}</tr>"

    rows = row("Expected", data["expected"])
    for session in data["sessions"]:
        rows += row(f"Cycle {session['cycle']}", session.get("counters", {}))
    header = "".join(f"<th>{label}</th>" for label in labels)
    faults = [f"{kind} #{seq}" for kind, frames in data["faults"].items() for seq in frames]
    injection = e(", ".join(faults)) if faults else "none"
    return f"""<section><h2>USB Ethernet &nbsp; / &nbsp; {e(data['interface'])}</h2>
    <p>{e(data['mac'])} &nbsp; / &nbsp; MTU {e(data['mtu'])} &nbsp; / &nbsp;
    {e(data['frame_size'])} bytes per frame</p><p>Injected faults &nbsp; {injection}</p>
    <div class="scroll"><table><thead><tr><th>Session</th>{header}</tr></thead>
    <tbody>{rows}</tbody></table></div></section>"""


def async_report(audit):
    rows = []
    for session in audit["sessions"]:
        driver = session.get("driver") or {}
        result = "Pending"
        if driver:
            result = "OK" if session["counts_match"] and session["unloaded"] else "Check"
        cells = (session["cycle"], session["peak_pending"],
                 *(driver.get(key, "-") for key in ("allocated", "released", "submitted", "callbacks",
                                                    "cancelled", "retries")), result)
        rows.append("<tr>" + "".join(f"<td>{e(value)}</td>" for value in cells) + "</tr>")
    return f"""<section><h2>Asynchronous USB</h2>
    <p>{e(audit['unloaded'])} of {e(audit['requested'])} unloads confirmed &nbsp; / &nbsp;
    Peak in flight <b>{e(audit['peak_pending'])}</b> &nbsp; / &nbsp;
    Pending at exit <b>{e(audit['pending'])}</b></p>
    <div class="scroll"><table><thead><tr><th>Cycle</th><th>Peak</th><th>Alloc</th><th>Free</th>
    <th>Submit</th><th>Callbacks</th><th>Cancelled</th><th>Retry</th><th>Audit</th></tr></thead>
    <tbody>{''.join(rows)}</tbody></table></div><p>{e(audit['scope'])}</p></section>"""


def protocol(data):
    cleared = {(r["cycle"], r.get("stall_step", r["after_step"])) for r in data.get("clear_halt", [])}
    rows = []
    machine = data.get("machine")
    state_heading = "<th>Transition</th>" if machine else ""
    description = ""
    if machine:
        description = (f"<p>Current state <b>{e(machine['current'])}</b> &nbsp; / &nbsp; "
                       f"Expected final state <b>{e(machine['final'])}</b></p>")
    for event in data["transfers"]:
        key = (event["cycle"], event["step"])
        result = event["result"].upper()
        if "reply_order" in event:
            result += f" / REPLY {event['reply_order']}"
        if key in cleared:
            result += " / CLEARED"
        pipe = event["endpoint"]
        operation = e(event["label"])
        if ctrl := event.get("control"):
            pipe = "EP0"
            operation += (f'<br><span class="setup">type {ctrl["type"]:#04x} req {ctrl["request"]:#04x}'
                          f'<br>value {ctrl["value"]:#06x} index {ctrl["index"]:#06x}</span>')
        if event.get("register"):
            operation += f'<br><span class="reg">Register {e(event["register"])}</span>'
        transition = ""
        if machine:
            transition = f'<td>{e(event["state"])} &rarr; {e(event["next"])}</td>'
        cells = (pipe, event["direction"], event["requested"], event["bytes"], result)
        rows.append(f"<tr><td>{e(key[0])}.{e(key[1])}</td><td>{operation}</td>{transition}"
                    + "".join(f"<td>{e(value)}</td>" for value in cells) + "</tr>")
    return f"""<section><h2>Protocol replay</h2>
    <p>{e(data['model'])} &nbsp; / &nbsp; {e(data['id'])} &nbsp; / &nbsp;
    {e(data['cycles'])} session(s), {len(rows)} matched transfers</p>{description}
    <div class="scroll"><table><thead><tr><th>Step</th><th>Operation</th>{state_heading}<th>Pipe</th>
    <th>Flow</th><th>Requested</th><th>Bytes</th><th>Result</th></tr></thead>
    <tbody>{''.join(rows)}</tbody></table></div></section>"""


def render(folder, status, data, rows):
    state = status["status"]
    body = metrics([("Final stage", status["stage"]), ("Modules", len(status.get("modules", []))),
                    ("Breakpoints hit", len(data["breakpoints"])), ("USB events", len(rows))])
    if settings := status.get("instrumentation"):
        flags = ", ".join(key for key, enabled in settings.items() if enabled) or "none"
        seen = ", ".join(key for key, value in data.get("initialized", {}).items() if value)
        scan = data.get("kmemleak_scan", "not requested")
        body += (f'<section><h2>Kernel checks</h2><p>Configured &nbsp; {e(flags)}</p>'
                 f'<p>Initialization observed &nbsp; {e(seen or "no markers")}</p>'
                 f'<p>kmemleak scan &nbsp; {e(scan)}</p></section>')
    if status.get("error") or data["issues"]:
        source = "build.log" if status.get("stage") == "build" else "serial.log"
        issues = "".join(f'<li>{source} line {i["line"]} &nbsp; {e(i["message"])}</li>' for i in data["issues"])
        body += f'<section class="failure"><h2>Failure details</h2><code>{e(status.get("error",""))}</code>'
        body += f"<ul>{issues}</ul></section>"
    if status.get("async"):
        body += async_report(status["async"])
    if status.get("ethernet"):
        body += ethernet(status["ethernet"])
    if status.get("protocol"):
        body += protocol(status["protocol"])
    if data["frames"]:
        body += '<section><h2>Source locations</h2>'
        if data.get("symbol_warning"):
            body += f'<p>{e(data["symbol_warning"])}</p>'
        for f in data["frames"]:
            body += (f'<div class="frame"><small>{e(f["kind"])}</small>'
                     f'<code>{e(f["function"])}+0x{f["offset"]:x}</code>'
                     f'<b>{e(f["source"] or "Unresolved")}</b></div>')
        body += "</section>"
    if rows:
        body += transfers(rows)
    if data["events"]:
        items = "".join(f'<li>{e(event.removeprefix("KML_"))}</li>'
                        for event in data["events"])
        body += f'<section><h2>Guest checkpoints</h2><ol>{items}</ol></section>'
    if status.get("sha256"):
        body += f'<section><small>Module SHA-256</small><code>{e(status["sha256"])}</code></section>'
    page(folder, status["module"] + ".ko", state,
         f"{status['action'].capitalize()}  /  Linux {status.get('kernel', 'undetermined')}", body)


def matrix(folder, data):
    results = data["results"]
    passed = sum(r["status"] == "passed" for r in results)
    body = metrics([("Requested", len(data["requested"])), ("Finished", len(results)),
                    ("Passed", passed), ("Failed", len(results) - passed)])
    body += "<section><h2>Kernel results</h2>"
    for row in results:
        kernel = check_release(row["kernel"])
        color = "ok" if row["status"] == "passed" else "bad"
        body += (f'<div class="frame"><a href="{kernel}/report.html">{kernel}</a>'
                 f'<code>{e(row["stage"])}</code><strong class="{color}">{e(row["status"])}</strong></div>')
    page(folder, data["module"] + ".ko", data["status"], "Kernel matrix", body + "</section>")
