# SPDX-License-Identifier: GPL-2.0-only
"""Extract test evidence from a local run without executing its module."""
import csv
import hashlib
import json
import re
import subprocess

from . import report

FAULT = re.compile(r"\b(?:Kernel panic|BUG:|Oops:|WARNING:|KML_FAIL\b|KASAN:|KMSAN:|"
                   r"refcount_t: (?:underflow|saturated)|kmemleak: [1-9]\d* new suspected memory leaks?|"
                   r"possible circular locking dependency detected|possible recursive locking detected|"
                   r"inconsistent lock state|held lock freed|INFO: task [^\n]+ blocked for more than)"
                   r"[^\r\n]*")
FRAME = re.compile(r"([\w.]+)\+0x([a-fA-F0-9]+)/0x[a-fA-F0-9]+\s+\[([\w-]+)(?:\s[^]]*)?\]")
URB = re.compile(r"KML_URB (\d+) ([SCE]) ([BCIZ][io]:\d+:\d+:\d+) (s|-?\d+(?::-?\d+)*) (\d+)")
TRACE_LIMIT = report.USB_TRACE_LIMIT
TRACE_BEGIN = re.compile(r"KML_TRACE_BEGIN (\d+) (\d+) ([01])")
TRACE_END = re.compile(r"KML_TRACE_END (\d+) (\d+) ([01])")
FIELDS = ("time_us", "event", "pipe", "status", "length")


def read(path):
    return path.read_text(errors="replace") if path.is_file() else ""


def trace_details(text):
    rows = []
    extra = 0
    begin = end = None
    begins = ends = 0
    framed = inside = invalid = False

    def append_record(match):
        nonlocal extra
        if len(rows) == TRACE_LIMIT:
            extra += 1
            return
        stamp, event, pipe, status, length = match.groups()
        rows.append(dict(zip(FIELDS, (int(stamp), event, pipe, status, int(length)))))

    for line in text.splitlines():
        if match := TRACE_BEGIN.fullmatch(line):
            begins += 1
            if not framed:
                if rows or extra:
                    invalid = True
                framed = inside = True
                rows.clear()
                extra = 0
                begin = tuple(map(int, match.groups()))
            else:
                invalid = True
            continue
        if match := TRACE_END.fullmatch(line):
            ends += 1
            if not framed:
                if rows or extra:
                    invalid = True
                framed = True
                rows.clear()
                extra = 0
                invalid = True
            if end is None:
                end = tuple(map(int, match.groups()))
            else:
                invalid = True
            if inside:
                inside = False
            else:
                invalid = True
            continue
        if line.startswith("KML_TRACE") and line != "KML_TRACE_DONE":
            if not framed:
                if rows or extra:
                    invalid = True
                framed = True
                rows.clear()
                extra = 0
            invalid = True
            continue
        if match := URB.fullmatch(line):
            if not framed or inside:
                append_record(match)
            else:
                invalid = True
            continue
        if line.startswith("KML_URB"):
            invalid = True

    # New captures have exactly one ordered, matching frame around all rows.
    # Legacy records have no trace frame and keep their original reading rules.
    if framed:
        frame_ok = (not invalid and begins == 1 and ends == 1 and begin is not None and
                    end is not None and begin == end and begin[1] == TRACE_LIMIT and
                    begin[0] == len(rows) + extra and begin[0] <= TRACE_LIMIT and
                    (not begin[2] or begin[0] == TRACE_LIMIT))
        incomplete = not frame_ok
        overflow = bool(frame_ok and begin[2])
        captured = begin[0] if begin is not None else (
            end[0] if end is not None else len(rows) + extra)
    else:
        incomplete = invalid
        overflow = False
        captured = len(rows) + extra
    observed = max(captured, len(rows) + extra)
    return {"rows": rows, "captured": captured, "extra": extra, "limit": TRACE_LIMIT,
            "reached": observed >= TRACE_LIMIT or overflow,
            "truncated": overflow or extra > 0 or captured > TRACE_LIMIT,
            "incomplete": incomplete}


def trace(text):
    return trace_details(text)["rows"]


def symbols(module):
    text = subprocess.check_output(["objdump", "-t", module], text=True, errors="replace", timeout=10)
    table = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) == 6 and fields[2] == "F" and fields[3].startswith("."):
            addr, _, _, section, size, name = fields
            # An ambiguous local name cannot identify one source location.
            table[name] = None if name in table else (section, int(addr, 16), int(size, 16))
    return table


def resolve(module, table, name, offset):
    entry = table.get(name)
    if not entry or not 0 <= offset < entry[2]:
        return None
    section, start, _ = entry
    location = subprocess.check_output(
        ["addr2line", "-e", module, "-j", section, hex(start + offset)],
        text=True, errors="replace", timeout=5).strip()
    if not location or location.startswith("??"):
        return None
    return location.removeprefix("/kmodlab/src/")


def frames(text, name):
    seen = set()
    for function, delta, owner in FRAME.findall(text):
        if owner.replace("-", "_") != name.replace("-", "_"):
            continue
        key = (function, int(delta, 16))
        if key not in seen:
            yield key
            seen.add(key)
        if len(seen) == 32:
            return


def analyze(folder, status):
    serial = read(folder / "serial.log")
    gdb = read(folder / "gdb.log")
    module = status["module"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", module):
        raise ValueError("Invalid module name in status.json.")
    lines = serial.splitlines()
    issues = [{"line": i, "message": line[:500]} for i, line in enumerate(lines, 1)
              if FAULT.search(line)][:20]
    if status.get("stage") == "build" and status["status"] == "failed":
        issues += [{"line": i, "message": line[:500]} for i, line in
                   enumerate(read(folder / "build.log").splitlines(), 1) if "error:" in line][:10]
    events = [s for s in lines if s.startswith("KML_") and
              not s.startswith(("KML_URB ", "KML_SECTION ",
                                "KML_TRACE_BEGIN ", "KML_TRACE_END "))][:100]
    hits = re.findall(r"^KML_BREAK (\w+)$", gdb, re.M)
    capture = trace_details(serial)
    rows = capture["rows"]
    csv_path = folder / "usb-trace.csv"
    if rows:
        with csv_path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
    else:
        csv_path.unlink(missing_ok=True)
    evidence = {"events": events, "issues": issues, "frames": [], "breakpoints": hits,
                "usb_records": len(rows), "usb_captured": capture["captured"],
                "usb_dropped": capture["extra"], "usb_trace_limit": capture["limit"],
                "usb_limit_reached": capture["reached"], "usb_truncated": capture["truncated"],
                "usb_incomplete": capture["incomplete"]}
    if status.get("instrumentation"):
        evidence["initialized"] = {
            "kasan": "KernelAddressSanitizer initialized" in serial,
            "lockdep": "Lock dependency validator:" in serial,
            "kmemleak": "kmemleak: Kernel memory leak detector initialized" in serial,
        }
    if status.get("kmemleak_requested") or "KML_KMEMLEAK_READY" in lines:
        scan = "clean" if "KML_KMEMLEAK_CLEAN" in lines else "incomplete"
        if "KML_FAIL kmemleak-found" in lines:
            scan = "suspected leaks"
        evidence["kmemleak_scan"] = scan
    if wireless := status.get("wifi"):
        evidence["wifi"] = wireless
        (folder / "wifi.json").write_text(json.dumps(wireless, indent=2) + "\n")
    if audit := status.get("async"):
        evidence["async"] = audit
        (folder / "async.json").write_text(json.dumps(audit, indent=2) + "\n")
    if network := status.get("ethernet"):
        evidence["ethernet"] = network
        (folder / "ethernet.json").write_text(json.dumps(network, indent=2) + "\n")
    if replay := status.get("protocol"):
        evidence["protocol"] = {
            "model": replay["model"], "cycles": replay["cycles"],
            "matched": len(replay["transfers"]), "cleared": len(replay["clear_halt"]),
            "error": replay["error"],
        }
        if "machine" in replay:
            evidence["protocol"]["machine"] = replay["machine"]
        evidence["protocol"]["control_requests"] = sum("control" in row for row in replay["transfers"])
    stack = list(frames(serial, module))
    requests = stack + [(hit, 0) for hit in hits]
    ko = folder / (module + ".ko")
    table = {}
    if requests:
        if not ko.is_file() or hashlib.sha256(ko.read_bytes()).hexdigest() != status.get("sha256"):
            evidence["symbol_warning"] = "Missing module or SHA-256 mismatch. Source mapping skipped."
        else:
            try:
                table = symbols(ko)
            except (OSError, subprocess.SubprocessError) as error:
                evidence["symbol_warning"] = str(error)
    for index, (name, offset) in enumerate(requests):
        location = None
        try:
            location = resolve(ko, table, name, offset)
        except (OSError, subprocess.SubprocessError) as error:
            evidence["symbol_warning"] = str(error)
        evidence["frames"].append({"function": name, "offset": offset, "source": location,
                                   "kind": "breakpoint" if index >= len(stack) else "stack"})
    if issues and status.get("stage") != "build":
        first = issues[0]["line"] - 1
        excerpt = lines[max(0, first - 8):first + 96]
        if "KML_FAIL kmemleak-found" in lines:
            excerpt = lines[max(0, first - 100):first + 1]
        incident = {"kernel": status.get("kernel"), "module": module, "issues": issues,
                    "frames": evidence["frames"], "context": [s[:1000] for s in excerpt]}
        (folder / "incident.json").write_text(json.dumps(incident, indent=2) + "\n")
    (folder / "diagnostics.json").write_text(json.dumps(evidence, indent=2) + "\n")
    report.render(folder, status, evidence, rows)
    return evidence


def regenerate(folder):
    if (folder / "suite.json").is_file():
        from . import suite
        from .releases import check_release
        data = json.loads((folder / "suite.json").read_text())
        if data.get("status") not in ("passed", "failed"):
            raise ValueError("A complete suite is required.")
        suite.results(folder)
        for row in data["results"]:
            child = folder / suite.case_id(row["case"]) / check_release(row["kernel"])
            if child.is_symlink() or child.parent.is_symlink():
                raise ValueError("Unexpected link in suite results.")
            regenerate(child)
        suite.render(folder, data)
    elif (folder / "matrix.json").is_file():
        matrix = json.loads((folder / "matrix.json").read_text())
        if matrix["status"] == "running":
            raise ValueError("Wait until the matrix has finished.")
        from .releases import check_release
        for row in matrix["results"]:
            regenerate(folder / check_release(row["kernel"]))
        report.matrix(folder, matrix)
    else:
        status = json.loads((folder / "status.json").read_text())
        if status["status"] == "running":
            raise ValueError("Wait until the run has finished before regenerating its report.")
        evidence = analyze(folder, status)
        for frame in evidence["frames"]:
            print(f"{frame['function']}+0x{frame['offset']:x}  {frame['source'] or 'unresolved'}")
    print(f"Report: {folder / 'report.html'}")
