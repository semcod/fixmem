"""Command-line interface for fixmem."""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from pathlib import Path
from typing import Any

from . import (
    __version__, analysis, audit, cachefile, command_budget, correlation, diagnostics, index, integrations,
    event_commands, memory, observe, optimize, profiles, queries, regeneration, repro, safety, selection, storage, xdg,
)
from .budget import BudgetExceeded, ScanBudget, report_limits
from .fileio import checked_path
from .inventory import Inventory


def _emit(value: Any, *, as_json: bool = False) -> None:
    if not as_json and isinstance(value, str):
        print(value)
        return
    # Keep POSIX surrogate-escaped names representable in machine output.
    compact = as_json and getattr(_emit, "jsonl", False)
    encoder = json.JSONEncoder(ensure_ascii=as_json, sort_keys=as_json, indent=None if compact else 2,
                               separators=(",", ":") if compact else None)
    # Batch small encoder tokens without building another copy of the report.
    parts = []
    length = 0
    for token in encoder.iterencode(value):
        parts.append(token)
        length += len(token)
        if length >= 32768:
            sys.stdout.write("".join(parts))
            parts.clear()
            length = 0
    parts.append("\n")
    sys.stdout.write("".join(parts))


def _parse_kv(value: str) -> tuple[str, str]:
    key, separator, raw = value.partition("=")
    if not separator or not key:
        raise argparse.ArgumentTypeError(f"expected key=value: {value}")
    return key, raw


def _failure(args: argparse.Namespace, message: str, code: int = 1) -> int:
    event_commands.rejected()
    if getattr(args, "json", False):
        _emit({"schema": "fixmem.error/v1", "passed": False, "complete": False,
               "exitCode": code, "error": message}, as_json=True)
    else:
        print(f"fixmem: {message}")
    return code


def _pressure_status(args: argparse.Namespace) -> int:
    rows = integrations.pressure_samples(
        args.pressure, count=args.samples if args.samples is not None else 1, interval=args.interval,
        inventory=args.inventory, max_age=args.max_index_age if args.max_index_age is not None else 3600,
        hostguard_policy=args.hostguard_policy,
    )
    batch = args.json and not getattr(_emit, "jsonl", False)
    collected = []
    passed = True
    try:
        for row in rows:
            if "hostguard" in row:
                passed &= row["hostguard"]["status"] == "ok"
            if batch:
                collected.append(row)
                continue
            if args.json:
                _emit(row, as_json=True)
            else:
                fields = " ".join(f"{key}={value if value is not None else 'unknown'}"
                                  for key, value in row["host"].items())
                if "hostguard" in row:
                    fields += f" hostguard={row['hostguard']['status']}"
                print(f"{row['sampledAt']} {fields} index={row['index']['status']}")
            sys.stdout.flush()
    except ValueError as error:
        return _failure(args, str(error), 2)
    except KeyboardInterrupt:
        return _failure(args, "pressure sampling interrupted", 130)
    if batch:
        _emit({"schema": "fixmem.pressure-series/v1", "samples": collected}, as_json=True)
    return int(not passed)


def cmd_status(args: argparse.Namespace) -> int:
    if args.pressure is not None:
        return _pressure_status(args)
    if any(value is not None for value in (args.inventory, args.max_index_age, args.samples, args.interval,
                                            args.hostguard_policy)):
        return _failure(args, "sampling options require --pressure PATH", 2)
    payload = memory.memory_status(limit=args.limit)
    if args.json:
        _emit(payload, as_json=True)
    else:
        snapshot, policy = payload["snapshot"], payload["policy"]
        print(f"RAM: {snapshot['ram_percent']}% used, {snapshot['ram_available_bytes']} B available")
        print(f"SWAP: {snapshot['swap_percent']}% used, swappiness={snapshot['swappiness']}")
        print(f"fixswap-compatible target: {policy['target']} (available {policy['available_percent']}%, read-only)")
        for row in payload["top_processes"]:
            print(f"  {row['pid']:>7} {row['name']:<24} RSS={row['rss_bytes']} SWAP={row['vmswap_bytes']}")
    return 0


def cmd_storage(args: argparse.Namespace) -> int:
    payload = storage.storage_status(args.path)
    _emit(payload, as_json=args.json)
    return 0


def _timeout(value: str) -> float:
    try:
        seconds = float(value.removesuffix("s"))
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected seconds, e.g. 30s") from error
    if not math.isfinite(seconds) or seconds < 0:
        raise argparse.ArgumentTypeError("expected nonnegative seconds")
    return seconds


def _resource_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cpu-budget", type=_timeout, help="Process CPU time, e.g. 2s")
    parser.add_argument("--io-budget", type=optimize.parse_size,
                        help="Process storage reads and writes on Linux, e.g. 32MiB")


def _inventory_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--inventory", type=Path, metavar="REPORT",
                        help="Reuse a complete index JSON report and its local database (read-only)")


def _evidence_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--profile-file", action="append", type=Path, default=[], metavar="FILE",
                        help="Read review-only technology profile rules from a JSON file (repeatable)")
    parser.add_argument("--evidence", action="append", type=Path, default=[], metavar="FILE",
                        help="Attach an analyze, observe or repro JSON report for review (repeatable)")


def _audit_options(parser: argparse.ArgumentParser) -> None:
    _query_options(parser)
    _evidence_option(parser)
    parser.add_argument("--analyze", action="store_true", help="Include static write evidence without running code")
    hidden = parser.add_mutually_exclusive_group()
    hidden.add_argument("--include-hidden", action="store_true",
                        help="Also search unfamiliar hidden directories, excluding protected locations")
    hidden.add_argument("--exclude-hidden", action="store_true",
                        help="Skip unfamiliar hidden directories even with a supplied profile or report")


def _query_options(parser: argparse.ArgumentParser, *, source_limit: bool = False, files: bool = False) -> None:
    _inventory_option(parser)
    _resource_options(parser)
    parser.add_argument("--timeout", type=_timeout, help="Scan and report time budget, e.g. 30s")
    parser.add_argument("--memory-budget", type=optimize.parse_size, help="Scan and report RSS budget, e.g. 64MiB")
    if files:
        parser.set_defaults(incremental=False, resume=False, max_entries=None)
        return
    parser.add_argument("--incremental", action="store_true", help="Update and read .fixmem/index.sqlite3")
    parser.add_argument("--resume", action="store_true", help="Resume a checkpointed inventory")
    flags = ["--max-entries"] if source_limit else ["--max-entries", "--max-files"]
    parser.add_argument(*flags, type=int, help="Maximum new inventory entries per invocation")


def _audit_report(root: Path, args: argparse.Namespace, inventory: Inventory | None = None) -> dict[str, Any]:
    include_hidden = args.include_hidden or (not args.exclude_hidden and bool(args.profile_file or args.evidence))
    options = {"inventory": inventory, "analyze": args.analyze, "include_hidden": include_hidden,
               "profile_rules": profiles.load_profiles(args.profile_file),
               "evidence_reports": correlation.read_reports(args.evidence)}
    if not args.include_nested and _is_project_root(root, inventory=inventory):
        return audit.audit_project(root, **options)
    report = audit.audit_workspace(root, max_depth=args.depth, recursive=args.recursive,
                                   include_nested=args.include_nested, **options)
    if report.get("schema") == "fixmem.workspace-cache-audit/v1" and not report["projectCount"]:
        return audit.audit_project(root, **options)
    return report


def _query_limits(args: argparse.Namespace) -> ScanBudget | None:
    if all(value is None for value in (args.timeout, args.memory_budget, args.max_entries,
                                       args.cpu_budget, args.io_budget)):
        return None
    memory_mb = None if args.memory_budget is None else args.memory_budget / 1024**2
    return ScanBudget(args.max_entries, args.timeout, memory_mb, args.cpu_budget, args.io_budget)


def _query(args: argparse.Namespace, name: str, build, render=None) -> int:
    if args.max_entries is not None and not (args.incremental or args.resume):
        raise ValueError("the inventory entry limit requires --incremental or --resume")
    requested = [Path(path) for path in args.paths] if hasattr(args, "paths") else None
    root = requested[0] if requested else Path(args.path)
    if args.incremental or args.resume or name == "audit":
        root = checked_path(root)
    report = queries.run(name, root, lambda inventory: build(root, args, inventory),
                         budget=_query_limits(args), saved=args.inventory, requested=requested,
                         incremental=args.incremental, resume=args.resume)
    if name == "optimize":
        event_commands.completed(report)
    if report.get("schema") == f"fixmem.incomplete-{name}/v1":
        _emit(report, as_json=args.json)
        return report["exitCode"]
    if render is not None:
        return render(report, args)
    _emit(report, as_json=args.json)
    # An audit can complete successfully and still describe a missing declaration.
    if name == "scan":
        return 0 if report.get("passed") else 1
    return 0 if report.get("complete", True) else 1


def cmd_audit(args: argparse.Namespace) -> int:
    if not args.write:
        return _query(args, "audit", _audit_report)
    if (args.analyze or args.evidence or args.profile_file or args.exclude_hidden
            or args.incremental or args.resume or args.inventory or _query_limits(args)):
        raise ValueError("--write is incompatible with report-only budgets, inventories or evidence")
    root = checked_path(args.path)
    report = _audit_report(root, args)
    # Check every known obstruction before the first merge. The locked
    # write still verifies each declaration against its preview.
    for item in report.get("projects", [report]):
        state = item["cacheFile"]
        if state["exists"] and not state["valid"]:
            problem = state["findings"][0]
            return _failure(args, f"{problem['code']}: {problem['message']} (no declarations written)")
    if report.get("schema") == "fixmem.workspace-cache-audit/v1":
        projects = [Path(item["root"]) for item in report["projects"]]
        boundaries = frozenset(projects)
        written = [audit.write_cache_suggestions(Path(item["root"]), include_review=args.include_review,
                                                  nested_roots=boundaries,
                                                  include_hidden=args.include_hidden,
                                                  expected_sha256=item["cacheFile"]["sha256"],
                                                  expected_file=item["cacheFile"]["path"])
                   for item in report["projects"]]
    else:
        written = [audit.write_cache_suggestions(root, project=args.project, include_review=args.include_review,
                                                  include_hidden=args.include_hidden,
                                                  expected_sha256=report["cacheFile"]["sha256"],
                                                  expected_file=report["cacheFile"]["path"])]
    report = {"audit": report, "written": written, "read_only": False}
    _emit(report, as_json=args.json)
    return 0 if report.get("complete", True) else 1


def cmd_cache_init(args: argparse.Namespace) -> int:
    root = checked_path(args.path, allow_missing=True)
    entries = cachefile.default_entries(args.profile)
    if args.pattern:
        for raw in args.pattern:
            value = raw.split("=", 1)[1] if raw.startswith("pattern=") else raw
            if not value:
                continue
            entries.append({
                "pattern": value, "kind": "any", "disposition": "temporary",
                "cleanup": "manual", "reason": "Explicitly declared temporary location",
            })
    document = cachefile.write_cache(root, entries, project=args.project, merge=args.merge, force=args.force,
                                     allow_alternate_create=True)
    _emit({"schema": cachefile.SCHEMA, "file": str(cachefile.declaration_path(root)),
           "entries": len(document["entries"]), "profile": args.profile}, as_json=args.json)
    return 0


def cmd_cache_add(args: argparse.Namespace) -> int:
    root = checked_path(args.path, allow_missing=True)
    entry = {
        "pattern": args.pattern,
        "kind": args.kind,
        "disposition": args.disposition,
        "cleanup": args.cleanup,
        "reason": args.reason,
    }
    document = cachefile.add_entry(root, entry, project=args.project)
    _emit({"schema": cachefile.SCHEMA, "file": str(cachefile.declaration_path(root)),
           "entries": len(document["entries"])}, as_json=args.json)
    return 0


def cmd_cache_validate(args: argparse.Namespace) -> int:
    try:
        root = checked_path(args.path)
    except (OSError, ValueError):
        _emit(cachefile.validate_path(Path(args.path).absolute()), as_json=args.json)
        return 1
    if args.recursive and root.name not in cachefile.DECLARATION_NAMES and root.is_dir() and not _is_project_root(root):
        projects = storage.discover_projects(root, max_depth=args.depth, require_cache=True)
        results = []
        for project in projects:
            result = cachefile.validate_path(project)
            if args.semantic and result["passed"]:
                apply_audit = audit.audit_project(project)
                risky = apply_audit.get("dangerousRules", [])
                if risky:
                    result = {**result, "passed": False, "findings": result.get("findings", []) + [
                        {"code": "CACHE-SEMANTIC-001", "severity": "error",
                         "message": f"dangerous rule {item['pattern']}: {item['reason']}",
                         "path": str(cachefile.declaration_path(project))}
                        for item in risky
                    ]}
            results.append(result)
        payload = {"schema": "fixmem.workspace-cache-validation/v1", "root": str(root),
                   "passed": all(item["passed"] for item in results) if results else True,
                   "projectCount": len(results), "projects": results, "read_only": True}
        _emit(payload, as_json=args.json)
        return 0 if payload["passed"] else 1
    result = cachefile.validate_path(root)
    if args.semantic and result["passed"]:
        project = root if root.is_dir() and root.name not in cachefile.DECLARATION_NAMES else root.parent
        apply_audit = audit.audit_project(project)
        risky = apply_audit.get("dangerousRules", [])
        if risky:
            result = {**result, "passed": False, "findings": result.get("findings", []) + [
                {"code": "CACHE-SEMANTIC-001", "severity": "error",
                 "message": f"dangerous rule {item['pattern']}: {item['reason']}",
                 "path": str(cachefile.declaration_path(project))}
                for item in risky
            ]}
    _emit(result, as_json=args.json)
    return 0 if result["passed"] else 1


def cmd_cache_reconcile(args: argparse.Namespace) -> int:
    root = checked_path(args.path)
    if args.apply and not args.yes:
        return _failure(args, "refusing --apply without --yes", 2)
    projects = [root] if not args.include_nested and _is_project_root(root) else storage.discover_projects(
        root, max_depth=args.depth, require_cache=not args.recursive, include_nested=args.include_nested
    )
    boundaries = frozenset(projects)
    reports = []
    changed = 0
    valid = True
    for project in projects:
        report = audit.audit_project(project, nested_roots=boundaries, include_hidden=args.include_hidden)
        if report["cacheFile"]["exists"] and not report["cacheFile"]["valid"]:
            valid = False
        entry = {
            "root": str(project),
            "cacheFile": report["cacheFile"],
            "declarationChecks": report["declarationChecks"],
            "declarationIssues": report["declarationIssues"],
            "unmatchedPatterns": report["unmatchedPatterns"],
            **audit.preview_suggestions(report, include_review=args.include_review),
            "missingCacheFile": not report["cacheFile"]["exists"],
            "undeclared": [item["suggestedEntry"] for item in report["undeclared"] if item["suggestedEntry"]],
            "reviewRequired": [
                {"pattern": item["suggestedPattern"], "path": item["path"], "reason": item.get("reviewReason")}
                for item in report["undeclared"] if item.get("reviewRequired")
            ],
            "dangerousRules": report.get("dangerousRules", []),
        }
        reports.append(entry)
    plan_id = storage._plan_hash({
        "root": str(root), "includeReview": args.include_review, "includeHidden": args.include_hidden,
        "projects": [{key: entry[key] for key in ("root", "baseSha256", "baseFile", "diff")} for entry in reports],
    })
    if args.expect_plan is not None and args.expect_plan != plan_id:
        return _failure(args, "reconcile plan changed after preview")
    if args.apply and valid:
        for project, entry in zip(projects, reports):
            if entry["diff"]["added"]:
                entry["written"] = audit.write_cache_suggestions(
                    project, include_review=args.include_review, nested_roots=boundaries,
                    include_hidden=args.include_hidden,
                    expected_sha256=entry["baseSha256"], expected_diff=entry["diff"],
                    expected_file=entry["baseFile"])
                changed += 1
    payload = {
        "schema": "fixmem.cache-reconcile/v1",
        "root": str(root),
        "planId": plan_id, "passed": valid,
        "dry_run": not args.apply,
        "projects": reports,
        "changedProjects": changed,
    }
    _emit(payload, as_json=args.json)
    return 0 if valid else 1


def cmd_classify(args: argparse.Namespace) -> int:
    return _query(args, "classify", _classify_report, _show_classify)


def _classify_report(root, args, inventory):
    reports = correlation.read_reports(args.evidence)
    rules = profiles.load_profiles(args.profile_file)
    processes = safety.ProcessSnapshot()
    results = [diagnostics.classify_path(Path(raw), inventory=inventory, evidence_reports=reports,
                                         profile_rules=rules, processes=processes)
               for raw in args.paths]
    return {"schema": "fixmem.classification-report/v1", "results": results, "read_only": True}


def _show_classify(payload, args) -> int:
    if args.json:
        _emit(payload, as_json=True)
    else:
        for item in payload["results"]:
            print(f"{item['path']}: {item.get('classification')} ({item.get('kind', 'unknown')})")
    return 0


def cmd_explain(args: argparse.Namespace) -> int:
    return _query(args, "explain", _explain_report)


def _explain_report(root, args, inventory):
    return diagnostics.explain_path(root, inventory=inventory,
                                    profile_rules=profiles.load_profiles(args.profile_file),
                                    evidence_reports=correlation.read_reports(args.evidence))


def cmd_cache_coverage(args: argparse.Namespace) -> int:
    return _query(args, "coverage", _coverage_report)


def _coverage_report(root, args, inventory):
    return diagnostics.cache_coverage(root, recursive=args.recursive, max_depth=args.depth,
                                      include_nested=args.include_nested, inventory=inventory)


def cmd_cache_verify(args: argparse.Namespace) -> int:
    payload = diagnostics.verify_cache(Path(args.path), recursive=args.recursive, max_depth=args.depth)
    _emit(payload, as_json=args.json)
    return 0 if payload.get("passed") else 1


def cmd_xdg(args: argparse.Namespace) -> int:
    _emit(xdg.report(), as_json=args.json)
    return 0


def cmd_optimize(args: argparse.Namespace) -> int:
    if len(args.repro_report) > correlation.MAX_REPORTS:
        raise ValueError(f"at most {correlation.MAX_REPORTS} reproduction reports are supported")
    try:
        target = optimize.parse_size(args.target_free)
    except ValueError as error:
        return _failure(args, str(error), 2)

    def build(root, args, inventory):
        return optimize.optimize(
            root, target_free_bytes=target, strategy=args.strategy, inventory=inventory,
            repro_reports=[regeneration.read_report(path) for path in args.repro_report],
            require_offline_repro=args.require_offline_repro,
            include_manual=args.include_manual, max_depth=args.depth,
            allow_hidden_processes=args.allow_hidden_processes, image_roots=args.image_root,
        )

    return _query(args, "optimize", build, _show_optimize)


def _show_optimize(report, args) -> int:
    if args.json:
        _emit(report, as_json=True)
    else:
        print(f"target free: {report['targetFreeBytes']} B, current: {report['currentFreeBytes']} B, "
              f"needed: {report['neededBytes']} B")
        print(f"selected: {report['selectedCount']} path(s), reclaim: {report['selectedReclaimBytes']} B, "
              f"estimated regeneration: {report['estimatedRegenerationMinutes']} min")
        for item in report["selected"]:
            print(f"  {item['path']} ({item['reclaimBytes']} B, {item['regenerationCostSeconds']}s: "
                  f"{item['regenerationReason']})")
        for warning in report["warnings"]:
            print(f"warning: {warning}")
        print(f"planId: {report['planId']}")
        print("dry-run only: nothing was deleted")
    return 0 if report["targetAchieved"] and report["complete"] else 1


def _command_options(parser: argparse.ArgumentParser, root_parser: argparse.ArgumentParser) -> None:
    def command_path(value):
        # v1 validated the options following a command root at runtime.
        # Keep its machine-readable exit code without reparsing child arguments.
        root_parser.command_path_seen = True
        return Path(value)

    _resource_options(parser)
    parser.add_argument("--timeout", type=_timeout, help="Command-only timeout in seconds")
    parser.add_argument("--operation-timeout", type=_timeout, help="Total time including preparation and verification")
    parser.add_argument("--memory-budget", type=optimize.parse_size, help="Cooperative RSS limit including workers")
    parser.add_argument("path", nargs="?", type=command_path, default=Path("."))
    parser.epilog = "Append -- COMMAND [ARG ...] to run the trusted command exactly once."


def _supervised(args, run, render) -> int:
    if not args.child:
        raise ValueError(f"{args.command} requires a command after --")
    budget = command_budget.CommandBudget(seconds=args.operation_timeout, memory_bytes=args.memory_budget,
                                          cpu_seconds=args.cpu_budget, io_bytes=args.io_budget)
    try:
        with report_limits(budget):
            command_budget.phase("preflight")
            report = run()
    except (BudgetExceeded, KeyboardInterrupt) as error:
        reason = "cancelled" if isinstance(error, KeyboardInterrupt) else str(error)
        report = queries.incomplete(args.command, args.path, budget.phase, reason, budget)
        report.update(budget.progress())
        event_commands.completed(report)
        _emit(report, as_json=args.json)
        return report["exitCode"]
    if budget.limited:
        report["resources"] = budget.usage()
    event_commands.completed(report)
    return render(report, args.json)


def cmd_observe(args: argparse.Namespace) -> int:
    def run():
        return observe.run_observe(args.path, args.child, max_files=args.max_files, timeout=args.timeout,
                                   max_seconds=args.max_seconds, max_memory_mb=args.max_memory_mb,
                                   trace_writes=args.trace_writes, command_stdout=2 if args.json else None)

    return _supervised(args, run, _show_observe)


def _show_observe(report, as_json) -> int:
    if as_json:
        _emit(report, as_json=True)
    else:
        print(f"command exit: {report['exitCode']} ({report['durationSeconds']}s)")
        print(f"created={len(report['created'])} modified={len(report['modified'])} deleted={len(report['deleted'])}")
        for item in report["candidates"]:
            print(f"candidate {item['path']}: {item['disposition']}/{item['cleanup']} — {item['reason']}")
        for path_value in report["unknownCreated"]:
            print(f"unknown {path_value}")
        for item in report.get("writerTrace", {}).get("writes", []):
            print(f"writer pid={item['pid']} bytes={item['writtenBytes']} {item['path']}")
        if not report["complete"]:
            print(f"warning: incomplete observation ({report['stoppedReason']})")
    if report["exitCode"] in (None, 0):
        return 0
    return int(report["exitCode"])


def cmd_index(args: argparse.Namespace) -> int:
    budget = ScanBudget(args.max_files, args.max_seconds, args.max_memory_mb, args.cpu_budget, args.io_budget)
    root = Path(args.path)
    try:
        report = index.scan_with_budget(root, budget, db_path=Path(args.db) if args.db else None,
                                        reset=args.reset, resume=args.resume)
    except KeyboardInterrupt:
        cancelled = queries.incomplete("index", root, "inventory", "cancelled", budget)
        event_commands.completed(cancelled)
        _emit(cancelled, as_json=args.json)
        return 130
    event_commands.completed(report)
    if args.json:
        _emit(report, as_json=True)
    else:
        print(f"index: {report['database']} entries={report['rootEntries']} "
              f"scanned={report['scanned']} reused={report['reused']} added={report['added']} "
              f"changed={report['changed']} removed={report['removed']} "
              f"complete={report['complete']} stoppedReason={report['stoppedReason']}")
    if report["stoppedReason"] == "cancelled":
        return 130
    return 0 if report["complete"] else 1


def cmd_analyze(args: argparse.Namespace) -> int:
    def build(root, args, inventory):
        return analysis.analyze_project(
            root, max_files=args.max_files, max_file_bytes=args.max_file_bytes, inventory=inventory,
            max_seconds=args.max_seconds,
        )

    return _query(args, "analyze", build, _show_analyze)


def _show_analyze(report, args) -> int:
    if args.json:
        _emit(report, as_json=True)
    else:
        print(f"files={report['filesScanned']} findings={report['summary']['findings']} "
              f"complete={report['complete']}")
        for item in report["findings"]:
            evidence = item["evidence"]
            print(f"{evidence['file']}:{evidence['line']} {item['name']} "
                  f"({item['disposition']}/{item['cleanup']}, {evidence['operation']})")
    return 0 if report["complete"] else 1


def cmd_bench(args: argparse.Namespace) -> int:
    report = index.benchmark(Path(args.path), max_files=args.max_files,
                             max_seconds=args.max_seconds, max_memory_mb=args.max_memory_mb,
                             max_cpu_seconds=args.cpu_budget, max_io_bytes=args.io_budget)
    if args.json:
        _emit(report, as_json=True)
    else:
        print(f"entries={report['entries']} cold={report['coldSeconds']}s warm={report['warmSeconds']}s "
              f"warmReused={report['warmReused']} peakRss={report['peakRssBytes']} B")
    return 0 if report["complete"] else 1


def cmd_integrations(args: argparse.Namespace) -> int:
    if args.replay is not None:
        if args.probe or args.hostguard_policy is not None:
            return _failure(args, "replay cannot run capability probes", 2)
        from .operation_log import replay
        report = replay(args.replay, args.projection or "summary")
        if getattr(_emit, "jsonl", False) and "records" in report:
            for record in report["records"]:
                _emit(record, as_json=True)
        else:
            _emit(report, as_json=args.json)
        return 0
    if args.projection is not None:
        return _failure(args, "--projection requires --replay", 2)
    try:
        report = integrations.report(probes=args.probe, root=args.root, timeout=args.timeout,
                                     hostguard_policy=args.hostguard_policy)
    except ValueError as error:
        return _failure(args, str(error), 2)
    if args.json or getattr(_emit, "jsonl", False):
        _emit(report, as_json=True)
    else:
        for item in report["tools"]:
            state = item["path"] if item["available"] else "not found"
            if "probe" in item:
                state += f" ({item['probe']['status']})"
            print(f"{item['name']}: {state}")
        print(f"cache schema: {report['capabilities']['cacheSchema']}; "
              f"LLM required: {report['capabilities']['llmRequired']}; "
              f"network required: {report['capabilities']['networkRequired']}")
    return int(not report.get("passed", True))


def cmd_repro(args: argparse.Namespace) -> int:
    def run():
        return repro.run_repro(args.path, args.remove, args.child,
                               sandbox_root=Path(args.sandbox_root) if args.sandbox_root else None,
                               timeout=args.timeout, keep_sandbox=args.keep_sandbox,
                               input_paths=args.input, require_cgroup=args.require_cgroup)

    return _supervised(args, run, _show_repro)


def _show_repro(report, as_json) -> int:
    if as_json:
        _emit(report, as_json=True)
    else:
        print(f"command exit: {report['exitCode']}; passed={report['passed']}")
        print(f"content verified: {report['contentVerified']}")
        print(f"inputs unchanged: {report['inputsUnchanged']}")
        print(f"originals unchanged: {report['originalsUnchanged']}")
        if limits := report["workerCgroup"]:
            print(f"worker cgroup: memory={limits['memoryMaxBytes']} B, tasks={limits['tasksMax']}, "
                  f"empty after exit={limits['emptyAfterExit']}")
        for item in report["outputChecks"]:
            print(f"  {item['path']}: {item['status']}")
        if report["sandboxPath"]:
            print(f"sandbox kept at {report['sandboxPath']}")
        if report["export"]["error"]:
            print(f"export failed: {report['export']['error']}")
            if report["export"]["partialPath"]:
                print(f"incomplete export at {report['export']['partialPath']}")
        if report["stdout"]:
            print(report["stdout"], end="")
        if report["stderr"]:
            print(report["stderr"], end="")
    return 0 if report["passed"] else 1


def cmd_cache_list(args: argparse.Namespace) -> int:
    document = cachefile.load_cache(checked_path(args.path))
    if args.json:
        _emit(document, as_json=True)
    else:
        for entry in document["entries"]:
            print(f"{entry['disposition']:<10} {entry['cleanup']:<13} {entry['pattern']} — {entry['reason']}")
    return 0


def cmd_cache_match(args: argparse.Namespace) -> int:
    root = checked_path(args.path)
    document = cachefile.load_cache(root)
    matches = cachefile.match_entries(root, document)
    if args.json:
        _emit({"root": str(root), "matches": matches}, as_json=True)
    else:
        for match in matches:
            print(f"{match['path']} ({match['entry']['disposition']}/{match['entry']['cleanup']})")
    return 0


def _is_project_root(root: Path, *, inventory: Inventory | None = None) -> bool:
    """Use the discovery rule, so a folder that only groups repositories is not a project."""
    return root.is_dir() and storage.discover_projects(root, require_cache=False, inventory=inventory) == [root]


def cmd_discover(args: argparse.Namespace) -> int:
    return _query(args, "discover", _discover_report)


def _discover_report(root, args, inventory):
    root = root.resolve()
    projects = storage.discover_projects(root, max_depth=args.depth, require_cache=not args.recursive,
                                         include_nested=args.include_nested, inventory=inventory)
    rows = []
    for project in projects:
        row = {"root": str(project), "hasCache": storage._has_cache(project)}
        try:
            row["file"] = str(cachefile.declaration_path(project))
        except cachefile.DeclarationDirectory as error:
            row.update(directoryConflict=error.code == cachefile.DeclarationDirectory.code,
                       findings=[error.finding()])
        rows.append(row)
    return {
        "schema": "fixmem.discovery/v1",
        "root": str(root),
        "recursive": args.recursive,
        "includeNested": args.include_nested,
        "projects": rows,
        "projectCount": len(projects),
        "read_only": True,
    }


def cmd_scan(args: argparse.Namespace) -> int:
    return _query(args, "scan", _scan_report)


def _scan_report(root, args, inventory):
    root = root.resolve()
    if not args.include_nested and (_is_project_root(root, inventory=inventory) or not root.is_dir()):
        return storage.scan_project(root, inventory=inventory)
    return storage.scan_workspace(root, max_depth=args.depth, include_nested=args.include_nested,
                                  inventory=inventory)


def cmd_clean(args: argparse.Namespace) -> int:
    if args.optimization_plan is not None:
        if args.apply and (not args.yes or not args.expect_plan):
            return _failure(args, "refusing optimization --apply without --yes and --expect-plan PLAN_ID", 2)
        report = regeneration.read_json_report(args.optimization_plan, limit=selection.PLAN_BYTES)
        result = selection.reviewed_cleanup(
            Path(args.path), report, apply=args.apply, confirmed=args.yes, expected_plan_id=args.expect_plan,
            max_depth=args.depth, include_manual=args.include_manual, image_roots=args.image_root,
            allow_hidden_processes=args.allow_hidden_processes, allow_unreceipted=args.allow_unreceipted,
        )
        event_commands.completed(result)
        _emit(result, as_json=args.json)
        return 0 if result["passed"] else 1
    root = checked_path(args.path)
    workspace = root.is_dir() and not _is_project_root(root)
    options: dict[str, Any] = {
        "include_manual": args.include_manual,
        "image_roots": args.image_root,
        "allow_hidden_processes": args.allow_hidden_processes,
    }
    if workspace:
        options["max_depth"] = args.depth
    if args.apply:
        if not args.yes or not args.expect_plan:
            return _failure(args, "refusing --apply without --yes and --expect-plan PLAN_ID", 2)
        apply = storage.apply_workspace_cleanup if workspace else storage.apply_cleanup
        payload = apply(root, confirmed=True, expected_plan_id=args.expect_plan,
                        allow_unreceipted=args.allow_unreceipted, **options)
    else:
        plan = storage.cleanup_workspace_plan if workspace else storage.cleanup_plan
        payload = plan(root, **options)
    event_commands.completed(payload)
    _emit(payload, as_json=args.json)
    return 0 if payload.get("passed", True) else 1


class _ReportParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(f"{self.prog}: {message}")


def build_parser(*, json_errors: bool = False) -> argparse.ArgumentParser:
    parser_type = _ReportParser if json_errors else argparse.ArgumentParser
    parser = parser_type(prog="fixmem", description="RAM/storage inspection and project .cache lifecycle")
    parser.add_argument("--version", action="version", version="fixmem " + __version__)
    parser.add_argument("--json", action="store_true", help="Emit JSON for the selected command")
    parser.add_argument("--jsonl", action="store_true", help="Emit compact one-object-per-line JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="Show RAM/swap snapshot and top processes")
    status.add_argument("--json", action="store_true")
    status.add_argument("--limit", type=int, default=10)
    status.add_argument("--pressure", type=Path, metavar="PATH", help="Aggregate host and disk pressure only")
    status.add_argument("--samples", type=int, help="Foreground sample count from 1 to 1000 (default 1)")
    status.add_argument("--interval", type=_timeout, help="Wait between samples, e.g. 5s (default 1s)")
    status.add_argument("--max-index-age", type=_timeout, help="Index expiry age in seconds (default 3600)")
    status.add_argument("--hostguard-policy", type=Path, help="Check aggregate pressure against an advisory policy")
    _inventory_option(status)
    status.set_defaults(func=cmd_status)

    storage_cmd = sub.add_parser("storage", help="Show filesystem usage")
    storage_cmd.add_argument("path", nargs="?", default=".")
    storage_cmd.add_argument("--json", action="store_true")
    storage_cmd.set_defaults(func=cmd_storage)

    scan = sub.add_parser("scan", help="Scan .cache matches and sizes")
    scan.add_argument("path", nargs="?", default=".")
    scan.add_argument("--depth", type=int, default=4, help="Maximum descendant depth for workspace discovery")
    scan.add_argument("--include-nested", action="store_true", help="Report nested declarations together")
    scan.add_argument("--json", action="store_true")
    _query_options(scan)
    scan.set_defaults(func=cmd_scan)

    audit_cmd = sub.add_parser("audit", help="Find cache candidates not declared in .cache")
    audit_cmd.add_argument("path", nargs="?", default=".")
    audit_cmd.add_argument("--depth", type=int, default=4)
    audit_cmd.add_argument("--recursive", action="store_true", help="Discover projects without .cache using repository markers")
    audit_cmd.add_argument("--write", action="store_true", help="Merge discovered entries into .cache")
    audit_cmd.add_argument("--include-review", action="store_true", help="Also write review-required suggestions")
    audit_cmd.add_argument("--include-nested", action="store_true", help="Include projects nested inside another project")
    audit_cmd.add_argument("--project")
    audit_cmd.add_argument("--json", action="store_true")
    _audit_options(audit_cmd)
    audit_cmd.set_defaults(func=cmd_audit)

    classify = sub.add_parser("classify", help="Classify files and directories without changing them")
    classify.add_argument("paths", nargs="+")
    classify.add_argument("--json", action="store_true")
    _evidence_option(classify)
    _query_options(classify, files=True)
    classify.set_defaults(func=cmd_classify)

    explain = sub.add_parser("explain", help="Explain declaration, classification and safety for a path")
    explain.add_argument("path")
    explain.add_argument("--json", action="store_true")
    _evidence_option(explain)
    _query_options(explain, files=True)
    explain.set_defaults(func=cmd_explain)

    repro_cmd = sub.add_parser("repro", help="Check regeneration in a project copy using a trusted command")
    repro_cmd.add_argument("--json", action="store_true")
    repro_cmd.add_argument("--sandbox-root")
    repro_cmd.add_argument("--keep-sandbox", action="store_true")
    repro_cmd.add_argument("--require-cgroup", action="store_true",
                           help="Require a verified transient systemd user scope for all worker processes")
    repro_cmd.add_argument("--remove", action="append", default=[])
    repro_cmd.add_argument("--input", action="append", default=[], metavar="REL",
                           help="Bind the measurement to a local source file (repeatable)")
    _command_options(repro_cmd, parser)
    repro_cmd.set_defaults(func=cmd_repro)

    integrations_cmd = sub.add_parser("integrations", help="Report availability of sibling tools and capability boundaries (read-only)")
    integrations_cmd.add_argument("--json", action="store_true")
    integrations_cmd.add_argument("--probe", choices=integrations.TOOLS, action="append", default=[],
                                  help="Run a trusted local read-only capability probe (repeatable)")
    integrations_cmd.add_argument("--root", type=Path, default=Path("."), help="Storage or pressure scope")
    integrations_cmd.add_argument("--timeout", type=_timeout, default=4, help="Seconds per tool, default 4")
    integrations_cmd.add_argument("--hostguard-policy", type=Path, help="Required for hostguard check")
    integrations_cmd.add_argument("--replay", type=Path, help="Validate and read a private fixmem.jsonl stream")
    integrations_cmd.add_argument("--projection", choices=("summary", "planfile", "koru"),
                                  help="Read-only replay format (default summary)")
    integrations_cmd.set_defaults(func=cmd_integrations)

    analyze_cmd = sub.add_parser("analyze", help="Statically find write operations referencing cache paths (read-only)")
    analyze_cmd.add_argument("path", nargs="?", default=".")
    analyze_cmd.add_argument("--max-files", type=int, default=10_000)
    analyze_cmd.add_argument("--max-file-bytes", type=int, default=512_000)
    analyze_cmd.add_argument("--max-seconds", type=float)
    analyze_cmd.add_argument("--json", action="store_true")
    _query_options(analyze_cmd, source_limit=True)
    analyze_cmd.set_defaults(func=cmd_analyze)

    index_cmd = sub.add_parser("index", help="Build or update the incremental SQLite inventory index")
    _resource_options(index_cmd)
    index_cmd.add_argument("path", nargs="?", default=".")
    index_cmd.add_argument("--db", help="Override index database path (.fixmem/index.sqlite3)")
    index_cmd.add_argument("--max-files", type=int, default=index.DEFAULT_MAX_FILES)
    index_cmd.add_argument("--max-seconds", type=float, help="Stop cleanly after this scan budget")
    index_cmd.add_argument("--max-memory-mb", type=float, help="Stop when RSS exceeds this budget")
    index_mode = index_cmd.add_mutually_exclusive_group()
    index_mode.add_argument("--reset", action="store_true", help="Rebuild entries for this root")
    index_mode.add_argument("--resume", action="store_true", help="Resume a checkpointed scan")
    index_cmd.add_argument("--json", action="store_true")
    index_cmd.set_defaults(func=cmd_index)

    bench_cmd = sub.add_parser("bench", help="Benchmark cold/warm incremental index scans")
    bench_cmd.add_argument("path", nargs="?", default=".")
    bench_cmd.add_argument("--max-files", type=int, default=index.DEFAULT_MAX_FILES)
    bench_cmd.add_argument("--max-seconds", type=float)
    bench_cmd.add_argument("--max-memory-mb", type=float, help="Per-worker RSS budget in MiB")
    _resource_options(bench_cmd)
    bench_cmd.add_argument("--json", action="store_true")
    bench_cmd.set_defaults(func=cmd_bench)

    optimize_cmd = sub.add_parser("optimize", help="Plan a subset of cleanup candidates to reach a target free space (dry-run)")
    optimize_cmd.add_argument("path", nargs="?", default=".")
    optimize_cmd.add_argument("--repro-report", action="append", type=Path, default=[], metavar="FILE",
                              help="Use a matching single-path repro JSON timing (repeatable)")
    optimize_cmd.add_argument("--require-offline-repro", action="store_true",
                              help="Select only paths with current single-output offline reproduction evidence")
    optimize_cmd.add_argument("--target-free", required=True, help="Target free space, e.g. 30GiB")
    optimize_cmd.add_argument("--strategy", choices=["min-regeneration-cost", "largest-first"],
                              default="min-regeneration-cost")
    optimize_cmd.add_argument("--include-manual", action="store_true")
    optimize_cmd.add_argument("--allow-unverified-open-files", dest="allow_hidden_processes", action="store_true",
                              help="Acknowledge that open files of other users cannot be verified")
    optimize_cmd.add_argument("--image-root", action="append", type=Path, default=[], metavar="PATH",
                              help="Also look here for disk images that use a base from the project; repeatable")
    optimize_cmd.add_argument("--depth", type=int, default=4)
    optimize_cmd.add_argument("--dry-run", action="store_true", default=True)
    optimize_cmd.add_argument("--json", action="store_true")
    _query_options(optimize_cmd)
    optimize_cmd.set_defaults(func=cmd_optimize)

    observe_cmd = sub.add_parser("observe", help="Run a command and report filesystem changes (read-only observer)")
    observe_cmd.add_argument("--json", action="store_true")
    observe_cmd.add_argument("--max-seconds", type=float)
    observe_cmd.add_argument("--max-files", type=int, default=observe.DEFAULT_MAX_FILES)
    observe_cmd.add_argument("--max-memory-mb", type=float)
    observe_cmd.add_argument("--trace-writes", action="store_true",
                             help="Attribute scoped write syscalls to PIDs using Linux strace")
    _command_options(observe_cmd, parser)
    observe_cmd.set_defaults(func=cmd_observe)

    xdg_cmd = sub.add_parser("xdg", help="Show XDG cache/state/data/config roots and cache entries (read-only)")
    xdg_cmd.add_argument("--json", action="store_true")
    xdg_cmd.set_defaults(func=cmd_xdg)

    discover = sub.add_parser("discover", help="Discover projects, including projects without .cache")
    discover.add_argument("path", nargs="?", default=".")
    discover.add_argument("--depth", type=int, default=4)
    discover.add_argument("--recursive", action="store_true", help="Include projects without .cache using repository markers")
    discover.add_argument("--include-nested", action="store_true", help="Discover projects nested inside projects/repositories")
    discover.add_argument("--json", action="store_true")
    _query_options(discover)
    discover.set_defaults(func=cmd_discover)

    clean = sub.add_parser("clean", help="Plan or apply cleanup of .cache matches")
    clean.add_argument("path", nargs="?", default=".")
    clean.add_argument("--depth", type=int, default=4, help="Maximum descendant depth for workspace discovery")
    clean_mode = clean.add_mutually_exclusive_group()
    clean_mode.add_argument("--dry-run", action="store_true")
    clean_mode.add_argument("--apply", action="store_true")
    clean.add_argument("--yes", action="store_true")
    clean.add_argument("--include-manual", action="store_true",
                       help="Also select entries declared with cleanup=manual; review the dry run first")
    clean.add_argument("--optimization-plan", type=Path, metavar="FILE",
                       help="Check only this optimization selection. Apply also needs --yes and --expect-plan")
    clean.add_argument("--expect-plan", metavar="PLAN_ID",
                       help="Required for --apply. Supply the reviewed dry-run planId")
    clean.add_argument("--allow-unverified-open-files", dest="allow_hidden_processes",
                       action="store_true",
                       help="Acknowledge that open files of other users cannot be verified")
    clean.add_argument("--allow-unreceipted", action="store_true",
                       help="Emergency mode: continue when no receipt can be persisted")
    clean.add_argument("--image-root", action="append", type=Path, default=[], metavar="PATH",
                       help="Also look here for disk images that use a base from the project; repeatable")
    clean.add_argument("--json", action="store_true")
    clean.set_defaults(func=cmd_clean)
    for command in (clean, optimize_cmd, index_cmd, repro_cmd, observe_cmd):
        command.add_argument("--event-log", type=Path, help="Append lifecycle events to an external fixmem.jsonl")
        command.add_argument("--correlation-id", help="PLF number, ticket number or 32 lowercase hex digits")
        command.add_argument("--idempotency-key", help="Deduplicate this request within the selected stream")

    cache = sub.add_parser("cache", help="Manage project .cache declarations")
    cache_sub = cache.add_subparsers(dest="cache_command", required=True)

    init = cache_sub.add_parser("init", help="Create .cache for a project")
    init.add_argument("path", nargs="?", default=".")
    init.add_argument("--profile", choices=["generic", "artifacts"], default="generic")
    init.add_argument("--artifacts", action="store_true", help="Use the paxlet-com/artifacts temporary locations")
    init.add_argument("--project")
    init.add_argument("--pattern", action="append", help="pattern=... (repeatable)")
    init.add_argument("--merge", action="store_true")
    init.add_argument("--force", action="store_true")
    init.add_argument("--json", action="store_true")
    init.set_defaults(func=cmd_cache_init, resolver=lambda args: setattr(args, "profile", "artifacts") if args.artifacts else None)

    add = cache_sub.add_parser("add", help="Add one .cache entry")
    add.add_argument("path", nargs="?", default=".")
    add.add_argument("pattern")
    add.add_argument("--kind", choices=sorted(cachefile.KINDS), default="any")
    add.add_argument("--disposition", choices=sorted(cachefile.DISPOSITIONS), default="temporary")
    add.add_argument("--cleanup", choices=sorted(cachefile.CLEANUP), default="manual")
    add.add_argument("--reason", required=True)
    add.add_argument("--project")
    add.add_argument("--json", action="store_true")
    add.set_defaults(func=cmd_cache_add)

    validate = cache_sub.add_parser("validate", help="Validate .cache")
    validate.add_argument("path", nargs="?", default=".")
    validate.add_argument("--depth", type=int, default=4)
    validate.add_argument("--recursive", action="store_true")
    validate.add_argument("--semantic", action="store_true")
    validate.add_argument("--json", action="store_true")
    validate.set_defaults(func=cmd_cache_validate)

    coverage = cache_sub.add_parser("coverage", help="Report declared versus discovered cache coverage")
    coverage.add_argument("path", nargs="?", default=".")
    coverage.add_argument("--depth", type=int, default=4)
    coverage.add_argument("--recursive", action="store_true")
    coverage.add_argument("--include-nested", action="store_true")
    coverage.add_argument("--json", action="store_true")
    _query_options(coverage)
    coverage.set_defaults(func=cmd_cache_coverage)

    verify = cache_sub.add_parser("verify", help="Run structural and semantic .cache validation")
    verify.add_argument("path", nargs="?", default=".")
    verify.add_argument("--depth", type=int, default=4)
    verify.add_argument("--recursive", action="store_true")
    verify.add_argument("--json", action="store_true")
    verify.set_defaults(func=cmd_cache_verify)

    cache_audit = cache_sub.add_parser("audit", help="Audit declarations and suggest missing entries")
    cache_audit.add_argument("path", nargs="?", default=".")
    cache_audit.add_argument("--depth", type=int, default=4)
    cache_audit.add_argument("--recursive", action="store_true")
    cache_audit.add_argument("--write", action="store_true")
    cache_audit.add_argument("--include-review", action="store_true")
    cache_audit.add_argument("--include-nested", action="store_true")
    cache_audit.add_argument("--project")
    cache_audit.add_argument("--json", action="store_true")
    _audit_options(cache_audit)
    cache_audit.set_defaults(func=cmd_audit)

    cache_suggest = cache_sub.add_parser("suggest", help="Suggest missing .cache entries without writing")
    cache_suggest.add_argument("path", nargs="?", default=".")
    cache_suggest.add_argument("--depth", type=int, default=4)
    cache_suggest.add_argument("--recursive", action="store_true")
    cache_suggest.add_argument("--json", action="store_true")
    _audit_options(cache_suggest)
    cache_suggest.set_defaults(func=cmd_audit, write=False, include_nested=False)

    reconcile = cache_sub.add_parser("reconcile", help="Show or apply missing .cache entries")
    reconcile.add_argument("path", nargs="?", default=".")
    reconcile.add_argument("--depth", type=int, default=4)
    reconcile.add_argument("--recursive", action="store_true")
    reconcile.add_argument("--include-nested", action="store_true",
                           help="Use separate declarations for nested projects")
    mode = reconcile.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=False)
    mode.add_argument("--apply", action="store_true")
    reconcile.add_argument("--yes", action="store_true")
    reconcile.add_argument("--expect-plan", metavar="PLAN_ID",
                           help="Require the exact previewed declaration hashes and proposed changes")
    reconcile.add_argument("--include-review", action="store_true")
    reconcile.add_argument("--include-hidden", action="store_true",
                           help="Also search unfamiliar hidden directories, excluding protected locations")
    reconcile.add_argument("--json", action="store_true")
    reconcile.set_defaults(func=cmd_cache_reconcile)

    listing = cache_sub.add_parser("list", help="List .cache entries")
    listing.add_argument("path", nargs="?", default=".")
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(func=cmd_cache_list)

    match = cache_sub.add_parser("match", help="Show paths matched by .cache")
    match.add_argument("path", nargs="?", default=".")
    match.add_argument("--json", action="store_true")
    match.set_defaults(func=cmd_cache_match)
    return parser


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    jsonl = False
    cleaned: list[str] = []
    after_separator = False
    for token in raw:
        if token == "--":
            after_separator = True
            cleaned.append(token)
        elif token == "--jsonl" and not after_separator:
            jsonl = True
        else:
            cleaned.append(token)
    options = cleaned[:cleaned.index("--")] if "--" in cleaned else cleaned
    machine = jsonl or "--json" in options
    command = next((token for token in options if token != "--json"), None)
    supervised = command in {"observe", "repro"}
    _emit.jsonl = jsonl
    parser = build_parser(json_errors=machine)
    try:
        args = parser.parse_args(options if supervised else cleaned)
    except ValueError as error:
        code = 1 if supervised and getattr(parser, "command_path_seen", False) else 2
        return _failure(argparse.Namespace(json=machine), str(error), code)
    # Never parse child options or separators as fixmem flags.
    if supervised:
        args.child = cleaned[len(options) + 1:]
    if machine:
        args.json = True
    if getattr(args, "resolver", None):
        args.resolver(args)
    try:
        if getattr(args, "event_log", None) is not None:
            with event_commands.recording(args):
                return args.func(args)
        if getattr(args, "correlation_id", None) is not None or getattr(args, "idempotency_key", None) is not None:
            return _failure(args, "event request identifiers require --event-log", 2)
        return args.func(args)
    except event_commands.ExportError as error:
        response = {"schema": "fixmem.error/v1", "passed": False, "complete": False,
                    "exitCode": 1, "error": str(error)}
        if error.report is not None:
            response["operationResult"] = error.report
        _emit(response, as_json=args.json)
        return 1
    except (OSError, ValueError, sqlite3.Error) as error:
        return _failure(args, str(error))
