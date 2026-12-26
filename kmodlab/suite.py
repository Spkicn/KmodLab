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
    body = []
    for row in data["results"]:
        key = case_id(row["case"])
        version = check_release(row["kernel"])
        text = report.e(row["status"].upper())
        color = "ok" if text == "PASSED" else "bad"
        body.append(f'<div class="frame"><a href="{key}/{version}/report.html">{key}</a>'
                    f'<code>{version}</code><strong class="{color}">{text}</strong></div>')
    passed = sum(row["status"] == "passed" for row in data["results"])
    report.page(folder, "Regression suite", data["status"], f"{passed}/{data['requested']} passed",
                f'<section><h2>Scenarios and kernels</h2>{"".join(body)}</section>')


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
        if not all(isinstance(part, str) and part for part in key[1:]) or not isinstance(row.get("protocol", {}), dict):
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
        print(f"{label} {row['kernel']}: {row['change']}")
        cells = (label, row["module"], row["kernel"], row["before"] or "-", row["after"] or "-", row["change"],
                 ", ".join(k for k in ("model", "module") if row[k + "_changed"]) or "-")
        rows.append("<tr>" + "".join(f"<td>{report.e(v)}</td>" for v in cells) + "</tr>")
    body = ('<section><h2>Result changes</h2><div class="scroll"><table><thead><tr>'
            '<th>Case</th><th>Module</th><th>Kernel</th><th>Before</th><th>After</th><th>Change</th><th>Digest changes</th>'
            '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></div></section>")
    counts = {name: sum(r["change"] == name for r in changes)
              for name in ("regressed", "fixed", "missing", "added")}
    metrics = report.metrics([(key.title(), count) for key, count in counts.items()])
    report.page(after, "Run comparison", state, f"Compared {len(changes)} target(s)", metrics + body, "comparison.html")
    print(f"Comparison: {after / 'comparison.html'}")
    if failed:
        raise RuntimeError("Current run has failures or missing targets.")
