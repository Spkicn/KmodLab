# SPDX-License-Identifier: GPL-2.0-only
"""Run virtual fixtures across kernels and compare completed local results."""
import json
import re
import subprocess
import tempfile
import tomllib
from dataclasses import replace
from pathlib import Path

from . import model, project, report, runner, sdk, usb
from .releases import check_release, targets


def case_id(value):
    if not isinstance(value, str) or not re.fullmatch("[a-z][a-z0-9_-]{0,47}", value):
        raise ValueError("Use a short lowercase case name without spaces.")
    if re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", value):
        raise ValueError(f"Reserved Windows path: {value}")
    return value


def load(path):
    with path.open("rb") as stream:
        doc = tomllib.load(stream)
    cases = doc.get("case")
    if doc.keys() != {"case"} or not isinstance(cases, list) or not 1 <= len(cases) <= 32:
        raise ValueError("Supply 1 to 32 [[case]] tables.")
    result = {}
    for item in cases:
        if not isinstance(item, dict) or item.keys() - {"name", "config", "model", "cycles", "replug", "usb_trace"}:
            raise ValueError("Invalid test case fields.")
        key = case_id(item.get("name"))
        if key in result:
            raise ValueError(f"Duplicate case name: {key}")
        for field in ("replug", "usb_trace"):
            if type(item.get(field, False)) is not bool:
                raise ValueError(f"{key}.{field} must be a boolean.")
        for field in ("config", "model"):
            if field == "config" or field in item:
                if not isinstance(item.get(field), str) or not item[field].strip():
                    raise ValueError(f"Expected a path for {key}.{field}.")
        cfg = project.parse(project.config_path(item["config"], path.parent))
        spec = model.load(project.config_path(item["model"], path.parent)) if "model" in item else None
        opts = usb.Options(model=spec, replug=item.get("replug", False), cycles=item.get("cycles"))
        trace = item.get("usb_trace", False)
        if trace and not spec:
            raise ValueError(f"{key}: usb_trace needs a model.")
        project.validate_device(cfg, opts)
        result[key] = replace(cfg, usb=opts, usb_trace=trace)
    return result


def execute(path, output, selected=None, all_cached=False, offline=False, kmemleak=False):
    cases = load(path)
    if all_cached:
        sdk.preflight()
        selected = sdk.cached_releases()
        if not selected:
            raise RuntimeError("No kernels cached. Run setup first.")
    plan = [(key, replace(cfg, kmemleak=kmemleak), version)
            for key, cfg in cases.items() for version in targets(selected, cfg.releases)]
    if any(version is None for _, _, version in plan):
        default = sdk.setup(offline=offline)
        plan = [(key, cfg, version or default) for key, cfg, version in plan]
    output.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="suite-", dir=output))
    print(f"Results: {folder}", flush=True)
    data = {"status": "running", "requested": len(plan), "results": []}
    summary = folder / "suite.json"
    runner.save_json(summary, data)
    try:
        for key, cfg, version in plan:
            dest = folder / key / version
            dest.mkdir(parents=True)
            print(f"Case {key} on {version}", flush=True)
            try:
                runner.run_one("test", cfg, dest, version, offline or all_cached)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                if not (dest / "status.json").exists():
                    raise
                print(f"FAIL {key} {error}", flush=True)
            row = json.loads((dest / "status.json").read_text())
            if row["status"] not in ("passed", "failed"):
                raise RuntimeError(f"Unfinished result for {key}.")
            data["results"].append({"case": key, **row})
            runner.save_json(summary, data)
    except (Exception, KeyboardInterrupt):
        data["status"] = "interrupted"
        runner.save_json(summary, data)
        raise
    passed = sum(row["status"] == "passed" for row in data["results"])
    data["status"] = "passed" if passed == len(plan) else "failed"
    runner.save_json(summary, data)
    render(folder, data)
    print(f"Suite: {passed}/{len(plan)} passed. Report: {folder / 'report.html'}")
    if passed != len(plan):
        raise RuntimeError("Suite failed. See suite.json for individual results.")
    return folder


def render(folder, data):
    cases = {}
    kernels = {}
    for row in data["results"]:
        key = case_id(row["case"])
        version = check_release(row["kernel"])
        kernels[version] = None
        cases.setdefault(key, {})[version] = row
    columns = "".join(f'<th scope="col">{version}</th>' for version in kernels)
    body = ['<section><h2>Scenarios and kernels</h2><div class="scroll"><table class="suite">',
            f'<thead><tr><th scope="col">Case</th>{columns}</tr></thead><tbody>']
    for key, targets_for_case in cases.items():
        body.append(f'<tr><th scope="row">{key}</th>')
        for version in kernels:
            if version not in targets_for_case:
                body.append(f'<td data-kernel="{version}" class="muted">Not targeted</td>')
                continue
            result = report.outcome(targets_for_case[version]["status"])
            body.append(f'<td data-kernel="{version}"><a href="{key}/{version}/report.html">{result}</a></td>')
        body.append('</tr>')
    body.append('</tbody></table></div></section>')
    passed = sum(row["status"] == "passed" for row in data["results"])
    report.page(folder, "Regression suite", data["status"], f"{passed}/{data['requested']} passed",
                "".join(body), kind="Test results")


def results(folder):
    for filename in ("suite.json", "matrix.json", "status.json"):
        path = folder / filename
        if path.is_file():
            data = json.loads(path.read_text())
            break
    else:
        raise ValueError(f"No saved run found in {folder}.")
    if not isinstance(data, dict) or data.get("status") not in ("passed", "failed"):
        raise ValueError("Only completed runs can be compared.")
    indexed = {}
    rows = [data] if filename == "status.json" else data.get("results")
    if not isinstance(rows, list):
        raise ValueError("Invalid result list.")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid result row.")
        label = case_id(row.get("case")) if filename == "suite.json" else ""
        key = (label, row.get("module"), row.get("action"), row.get("kernel", "unknown"))
        if (not all(isinstance(part, str) and part for part in key[1:])
                or not all(isinstance(row.get(k, {}), dict) for k in ("protocol", "wifi"))):
            raise ValueError("Invalid result identity or protocol metadata.")
        if key in indexed or row.get("status") not in ("passed", "failed"):
            raise ValueError("Ambiguous or incomplete result.")
        indexed[key] = row
    if not indexed:
        raise ValueError("No results to compare.")
    if filename == "suite.json" and data.get("requested") != len(indexed):
        raise ValueError("Incomplete suite results.")
    if filename == "matrix.json":
        requested = data.get("requested")
        if not isinstance(requested, list) or sorted(key[3] for key in indexed) != sorted(
                check_release(release) for release in requested):
            raise ValueError("Incomplete matrix results.")
    expected = "passed" if all(row["status"] == "passed" for row in rows) else "failed"
    if data["status"] != expected:
        raise ValueError("Summary disagrees with individual results.")
    return indexed


def wireless_inputs(row):
    data = row.get("wifi", {})
    return (data.get("backend"), data.get("fault"), data.get("security", "open"),
            "minimum_mbps" in data, data.get("minimum_mbps"),
            "minimum_upload_mbps" in data, data.get("minimum_upload_mbps"))


def rate_delta(old, new, direction="download"):
    left, right = old.get("wifi", {}), new.get("wifi", {})
    if (not left.get("backend") or left.get("backend") != right.get("backend")
            or left.get("security", "open") != right.get("security", "open")):
        return None
    rates = []
    for data in (left, right):
        transfer = data.get(direction)
        if not isinstance(transfer, dict) or transfer.get("bytes") != 1048576:
            return None
        rate = transfer.get("mbps")
        if type(rate) not in (int, float) or not 0 < rate <= 100000:
            return None
        rates.append(rate)
    return round(100 * (rates[1] / rates[0] - 1), 2)


def differences(before, after):
    changes = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key, {}), after.get(key, {})
        left, right = old.get("status"), new.get("status")
        if not old:
            change = "added"
        elif not new:
            change = "missing"
        elif left == right:
            change = "unchanged"
        else:
            change = "regressed" if left == "passed" else "fixed"
        paired = bool(old and new)
        changes.append({"case": key[0], "module": key[1], "action": key[2], "kernel": key[3],
                        "before": left, "after": right, "change": change,
                        "model_changed": paired and (old.get("protocol", {}).get("sha256") !=
                                                     new.get("protocol", {}).get("sha256")),
                        "wifi_changed": paired and wireless_inputs(old) != wireless_inputs(new),
                        "download_delta_percent": rate_delta(old, new),
                        "upload_delta_percent": rate_delta(old, new, "upload"),
                        "parameters_changed": paired and old.get("parameters", {}) != new.get("parameters", {}),
                        "firmware_changed": paired and old.get("firmware", []) != new.get("firmware", []),
                        "module_changed": paired and old.get("sha256") != new.get("sha256")})
    return changes


def compare(before, after):
    changes = differences(results(before), results(after))
    failed = any(r["change"] == "missing" or r["after"] == "failed" for r in changes)
    state = "failed" if failed else "passed"
    runner.save_json(after / "comparison.json", {"status": state, "results": changes})
    rows = []
    for row in changes:
        label = row["case"] or row["module"]
        delta = row["download_delta_percent"]
        rate = f"{delta:+.2f}%" if delta is not None else "-"
        upload = row["upload_delta_percent"]
        up_rate = f"{upload:+.2f}%" if upload is not None else "-"
        suffix = f" (download {rate})" if delta is not None else ""
        if upload is not None:
            suffix += f" (upload {up_rate})"
        print(f"{label} {row['kernel']}: {row['change']}{suffix}")
        tone = {"regressed": "bad", "missing": "bad", "fixed": "ok", "unchanged": "muted"}.get(row["change"], "")
        digests = ", ".join(k for k in ("model", "module", "firmware", "parameters", "wifi") if row[k + "_changed"]) or "-"
        cells = (row["case"] or "-", row["module"], row["kernel"], row["before"] or "-", row["after"] or "-")
        cells_html = "".join(f"<td>{report.e(v)}</td>" for v in cells)
        rows.append(f'<tr>{cells_html}<td class="{tone}">{report.e(row["change"])}</td>'
                    f'<td>{report.e(digests)}</td><td>{rate}</td><td>{up_rate}</td></tr>')
    body = ('<section><h2>Result changes</h2><div class="scroll"><table><thead><tr>'
            '<th>Case</th><th>Module</th><th>Kernel</th><th>Before</th><th>After</th><th>Change</th><th>Changed inputs</th><th>Download change</th><th>Upload change</th>'
            '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></div></section>")
    counts = {name: sum(r["change"] == name for r in changes)
              for name in ("regressed", "fixed", "missing", "added")}
    summary = report.facts([(key.title(), count) for key, count in counts.items()])
    noun = "target" if len(changes) == 1 else "targets"
    report.page(after, "Run comparison", state, f"{len(changes)} {noun}", summary + body,
                "comparison.html", kind="Test history")
    print(f"Comparison: {after / 'comparison.html'}")
    if failed:
        raise RuntimeError("Current run has failures or missing targets.")
