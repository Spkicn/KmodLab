# SPDX-License-Identifier: GPL-2.0-only
"""Self-contained HTML reports. Escape all data from the guest and run files."""
from collections import Counter
from html import escape
from pathlib import Path

from .ethernet import COUNTERS
from .wifi import STEPS
from .releases import check_release

# 8192 guest rows leave room for enumeration before 2048 complete transfer pairs.
# Protocol clipping is presentation-only; protocol.json keeps the full transcript.
USB_TRACE_LIMIT = 8192
PROTOCOL_DISPLAY_LIMIT = 2048


def e(value):
    return escape(str(value))


def outcome(state):
    tone = "ok" if state == "passed" else "bad" if state == "failed" else "muted"
    return f'<span class="result {tone}">{e(state.capitalize())}</span>'


def page(folder, title, state, subtitle, body, filename="report.html", *, kind):
    style = Path(__file__).with_name("report.css").read_text()
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{e(title)} | KmodLab</title><style>{style}</style></head>
<body><main>
<header><div><b>KmodLab</b><span>{e(kind)}</span></div>{outcome(state)}</header>
<div class="heading"><h1>{e(title)}</h1><span>{e(subtitle)}</span></div>
{body}</main></body></html>"""
    (folder / filename).write_text(html, encoding="utf-8")


def facts(items):
    return '<dl>' + "".join(
        f'<div><dt>{e(label)}</dt><dd>{e(value)}</dd></div>' for label, value in items
    ) + "</dl>"


def transfers(rows, *, limit=USB_TRACE_LIMIT, limit_reached=None, truncated=False,
              incomplete=False, captured=None):
    shown = rows[:limit]
    captured = len(rows) if captured is None else captured
    truncated = truncated or len(rows) > limit
    if limit_reached is None:
        limit_reached = max(len(rows), captured) >= limit
    groups = Counter(row["event"] for row in shown)
    failures = sum(row["event"] == "C" and row["status"].split(":")[0].startswith("-")
                   for row in shown)
    summary = facts([("Submitted", groups["S"]), ("Completed", groups["C"]),
                     ("Submission errors", groups["E"]), ("Capture limit", limit)])
    records = "".join("<tr>" + "".join(f"<td>{e(row[key])}</td>" for key in
                      ("time_us", "event", "pipe", "status", "length")) + "</tr>" for row in shown)
    notice = ""
    if incomplete:
        if captured != len(shown):
            notice += (f" Trace output is incomplete: the guest captured {captured} events, "
                       f"but {len(shown)} were received.")
        else:
            notice += " Trace output is incomplete; its framing markers do not match the records."
    if truncated:
        notice += f" Capture is truncated at {limit} events; later events were omitted."
    elif limit_reached:
        notice += f" Capture limit {limit} reached without an overflow record."
    if truncated or incomplete:
        notice += " Summary counts cover only the recorded rows."
    noun = "completion" if failures == 1 else "completions"
    return f"""<section><h2>USB transfers</h2>{summary}
    <p>{failures} {noun} with negative status. Includes root hubs.{e(notice)}</p>
    <details><summary>usbmon events ({len(shown)})</summary>
    <p>S = submit, C = complete, E = submission error. A status of s denotes a setup request.</p>
    <div class="scroll trace"><table><thead><tr><th>Time (us)</th><th>Event</th><th>Pipe</th><th>Status</th>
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
    return f"""<section><h2>USB Ethernet &middot; {e(data['interface'])}</h2>
    <p>{e(data['mac'])} &nbsp;&middot;&nbsp; MTU {e(data['mtu'])} &nbsp;&middot;&nbsp;
    {e(data['frame_size'])} bytes per frame</p><p>Injected faults &middot; {injection}</p>
    <div class="scroll"><table class="numbers"><thead><tr><th>Session</th>{header}</tr></thead>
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
    <p>{e(audit['unloaded'])} of {e(audit['requested'])} unloads confirmed &nbsp;&middot;&nbsp;
    Peak in flight <b>{e(audit['peak_pending'])}</b> &nbsp;&middot;&nbsp;
    Pending at exit <b>{e(audit['pending'])}</b></p>
    <div class="scroll"><table class="numbers"><thead><tr><th>Cycle</th><th>Peak</th><th>Alloc</th><th>Free</th>
    <th>Submit</th><th>Callbacks</th><th>Cancelled</th><th>Retry</th><th>Audit</th></tr></thead>
    <tbody>{''.join(rows)}</tbody></table></div><p>{e(audit['scope'])}</p></section>"""


def protocol(data):
    cleared = {(r["cycle"], r.get("stall_step", r["after_step"])) for r in data.get("clear_halt", [])}
    rows = []
    transfers_all = data["transfers"]
    total = len(transfers_all)
    display_limited = total > PROTOCOL_DISPLAY_LIMIT
    machine = data.get("machine")
    state_heading = "<th>Transition</th>" if machine else ""
    description = ""
    if machine:
        description = facts([("Current state", machine["current"]), ("Expected", machine["final"])])
    for event in transfers_all[:PROTOCOL_DISPLAY_LIMIT]:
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
        separator = ' class="cycle"' if rows and key[1] == 1 else ""
        rows.append(f"<tr{separator}><td>{e(key[0])}.{e(key[1])}</td><td>{operation}</td>{transition}"
                    + "".join(f"<td>{e(value)}</td>" for value in cells) + "</tr>")
    notice = ""
    if display_limited:
        notice = (f'<p class="display-limit">HTML display is limited to the first '
                  f'{PROTOCOL_DISPLAY_LIMIT} of {total} matched transfers. '
                  f'protocol.json keeps the complete transcript.</p>')
    return f"""<section><h2>Protocol replay</h2>
    <p>{e(data['model'])} &nbsp;&middot;&nbsp; {e(data['id'])} &nbsp;&middot;&nbsp;
    {e(data['cycles'])} {"session" if data['cycles'] == 1 else "sessions"}, {total} matched transfers</p>{description}{notice}
    <div class="scroll"><table class="protocol"><thead><tr><th>Step</th><th>Operation</th>{state_heading}<th>Pipe</th>
    <th>Flow</th><th>Requested</th><th>Bytes</th><th>Result</th></tr></thead>
    <tbody>{''.join(rows)}</tbody></table></div></section>"""


def findings(status, data):
    body = ""
    if status.get("error") or data["issues"]:
        source = "build.log" if status.get("stage") == "build" else "serial.log"
        message = status.get("error", "")
        body = '<section class="failure"><h2>Failure details</h2>'
        if message:
            body += f'<code>{e(message)}</code>'
        detail = message.removeprefix("Guest failure: ")
        for issue in data["issues"]:
            line = issue["message"]
            # Avoid repeating a quoted warning while retaining the log timestamp.
            if detail and line.endswith(detail):
                line = line.removesuffix(detail).rstrip()
            excerpt = f' <code>{e(line)}</code>' if line else ""
            body += f'<p>{source} line {e(issue["line"])}{excerpt}</p>'
        body += "</section>"
    if data["frames"]:
        body += '<section><h2>Source locations</h2>'
        if data.get("symbol_warning"):
            body += f'<p>{e(data["symbol_warning"])}</p>'
        for frame in data["frames"]:
            body += (f'<div class="frame"><span>{e(frame["kind"])}</span>'
                     f'<code>{e(frame["function"])}+0x{frame["offset"]:x}</code>'
                     f'<code>{e(frame["source"] or "Unresolved")}</code></div>')
        body += "</section>"
    return body


def render(folder, status, data, rows):
    body = facts([("Stage", status["stage"]), ("Modules", len(status.get("modules", []))),
                  ("Breakpoints hit", len(data["breakpoints"])), ("USB events", len(rows))])
    body += findings(status, data)
    if status["action"] == "prepare":
        body += "<section><h2>Image preparation only</h2><p>No guest boot, USB attachment or network test.</p>"
        body += facts([("Image bytes", status.get("image_bytes", "-")),
                       ("Security", status.get("wifi", {}).get("security", "-"))]) + "</section>"
    elif wireless := status.get("wifi"):
        labels = ("Radio isolation", "Access point", "Scan", "Association", "DHCP lease",
                  "Three ICMP replies", "Disconnect")
        physical = wireless["backend"] == "usb"
        steps = ("OWNED", *STEPS[2:]) if physical else STEPS
        if physical:
            labels = ("USB driver ownership", *labels[2:])
        if wireless.get("security") == "wpa2":
            pos = steps.index("ASSOCIATED")
            steps = (*steps[:pos], "WPA2", *steps[pos:])
            labels = (*labels[:pos], "WPA2-PSK / CCMP", *labels[pos:])
        checks = []
        for step, label in zip(steps, labels):
            observed = step in wireless["completed"]
            if step == "PING":
                observed = observed and sorted(wireless["reply_sequences"]) == [0, 1, 2]
            result = "Confirmed" if observed else "Unconfirmed"
            tone = "ok" if observed else "muted"
            checks.append(f'<li>{label} <span class="{tone}">{result}</span></li>')
        if physical:
            body += "<section><h2>USB Wi-Fi station</h2><p>Driver test with a local AP profile.</p>"
        else:
            body += "<section><h2>Simulated Wi-Fi</h2>"
            body += "<p>Two mac80211_hwsim radios in separate guest network namespaces. No physical adapter.</p>"
        body += facts([("Station", wireless["station"]), ("Access point", wireless["access_point"]),
                       ("ICMP replies", len(wireless["reply_sequences"])),
                       ("Injected fault", wireless["fault"] or "none")])
        body += "<ol>" + "".join(checks) + "</ol>"
        for direction, field in (("download", "minimum_mbps"), ("upload", "minimum_upload_mbps")):
            if field not in wireless:
                continue
            transfer = wireless.get(direction, {})
            rate = transfer.get("mbps")
            minimum = wireless[field]
            body += f"<h3>TCP {direction}</h3>"
            body += facts([("Verified bytes", transfer.get("bytes", 0)),
                           ("Elapsed (ms)", transfer.get("milliseconds", "-")),
                           ("Mbit/s", rate if rate is not None else "Unconfirmed"),
                           ("Minimum (Mbit/s)", minimum if minimum is not None else "None")])
        if "minimum_mbps" in wireless:
            body += "<p>Includes connection setup and guest overhead. Small samples vary with host load.</p>"
        body += "</section>"
    if lifecycle := status.get("usb", {}).get("lifecycle"):
        steps = "".join(f"<li>{e(step)}</li>" for step in lifecycle)
        body += f"<section><h2>Physical USB lifecycle</h2><ol>{steps}</ol></section>"
    if params := status.get("parameters"):
        body += "<section><h2>Requested module parameters</h2>"
        body += "<p>Each KML_PARAM_OK checkpoint confirms a guest sysfs readback.</p>"
        body += "<pre>" + e("\n".join(f"{key}={value}" for key, value in params.items())) + "</pre></section>"
    if files := status.get("firmware"):
        events = set(data["events"])
        entries = []
        for item in files:
            checked = f"KML_FIRMWARE_OK {item['name']}" in events
            cells = (item["name"], item["bytes"], item["sha256"], "Verified" if checked else "Unconfirmed")
            entries.append("<tr>" + "".join(f"<td>{e(value)}</td>" for value in cells) + "</tr>")
        body += f"""<section><h2>Local firmware</h2>
        <p>Host SHA-256 verified. Guest verification checks the files before module loading.
        A device may still reject or never request them.</p>
        <div class="scroll"><table><thead><tr><th>Guest name</th><th>Bytes</th><th>SHA-256</th>
        <th>Guest</th></tr></thead><tbody>{''.join(entries)}</tbody></table></div></section>"""
    if settings := status.get("instrumentation"):
        names = {"kasan": "KASAN", "kmemleak": "kmemleak", "lockdep": "Lockdep"}

        def enabled(flags):
            return ", ".join(label for key, label in names.items() if flags.get(key))

        checks = [("Configured", enabled(settings) or "none"),
                  ("Initialized", enabled(data.get("initialized", {})) or "no markers"),
                  ("kmemleak scan", data.get("kmemleak_scan", "not requested"))]
        body += '<section><h2>Kernel checks</h2><div class="checks">' + facts(checks) + '</div></section>'
    if status.get("async"):
        body += async_report(status["async"])
    if status.get("ethernet"):
        body += ethernet(status["ethernet"])
    if status.get("protocol"):
        body += protocol(status["protocol"])
    if rows or data.get("usb_incomplete") or data.get("usb_truncated"):
        body += transfers(rows, limit=data.get("usb_trace_limit", USB_TRACE_LIMIT),
                          limit_reached=data.get("usb_limit_reached"),
                          truncated=data.get("usb_truncated", False),
                          incomplete=data.get("usb_incomplete", False),
                          captured=data.get("usb_captured"))
    if data["events"]:
        items = "".join(f'<li>{e(event.removeprefix("KML_"))}</li>' for event in data["events"])
        body += f'<section><h2>Guest checkpoints</h2><ol>{items}</ol></section>'
    if status.get("sha256"):
        body += f'<footer>Module SHA-256 <code>{e(status["sha256"])}</code></footer>'
    title = "Wi-Fi lab" if status["action"] == "wifi" else status["module"] + ".ko"
    page(folder, title, status["status"],
         f"Linux {status.get('kernel', 'undetermined')}", body,
         kind="Wireless test" if status.get("wifi") else "Module " + status["action"])


def matrix(folder, data):
    results = data["results"]
    passed = sum(r["status"] == "passed" for r in results)
    body = facts([("Requested", len(data["requested"])), ("Finished", len(results)),
                  ("Passed", passed), ("Failed", len(results) - passed)])
    body += ('<section><h2>Kernel results</h2><div class="scroll"><table><thead><tr>'
             '<th>Kernel</th><th>Final stage</th><th>Result</th></tr></thead><tbody>')
    for row in results:
        kernel = check_release(row["kernel"])
        body += (f'<tr><td><a href="{kernel}/report.html">{kernel}</a></td>'
                 f'<td>{e(row["stage"])}</td><td>{outcome(row["status"])}</td></tr>')
    page(folder, data["module"] + ".ko", data["status"], "Kernel matrix",
         body + "</tbody></table></div></section>", kind="Kernel tests")
