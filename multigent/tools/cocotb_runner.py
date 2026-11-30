"""Deterministic cocotb regression runner using Verilator.

The public ``run_cocotb_regression`` entry point executes a worker subprocess with a
wall-clock timeout. The worker uses cocotb 2.x's Python Runner API and writes a
machine-readable result consumed by LangGraph.
"""

from __future__ import annotations

import argparse
import ast
from collections import Counter
import json
import os
from time import monotonic
import xml.etree.ElementTree as ET
import shutil
import subprocess
from multigent.tools.process import run_process
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence


def _test_module_source_path(tests_dir: Path, module: str) -> Path:
    """Map bare or tests-package module names to their owned source, no import."""
    parts = module.split('.')
    if not parts or any(not part.isidentifier() for part in parts):
        raise ValueError(f'Invalid test module name {module!r}')
    if len(parts) > 1 and parts[0] == tests_dir.name:
        parts = parts[1:]
    path = tests_dir.joinpath(*parts).with_suffix('.py').resolve()
    if not path.is_relative_to(tests_dir.resolve()):
        raise ValueError('Test module source escapes tests directory')
    return path


def run_cocotb_regression(
    *,
    rtl_dir: Path,
    top_module: str,
    tests_dir: Path,
    reference_dir: Path,
    test_modules: list[str],
    seed: int,
    build_dir: Path,
    report_path: Path,
    timeout_seconds: int,
    public_signals: bool = False,
    coverage_plan: Mapping[str, Any] | None = None,
    coverage_report_path: Path | None = None,
    stimulus_ledger_report_path: Path | None = None,
    simulation_env: Mapping[str, str] | None = None,
    source_files: Sequence[Path] | None = None,
    include_dirs: Sequence[Path] = (),
    hdl_language: str | None = None,
    timescale_override: str | None = None,
) -> dict[str, Any]:
    """Build and run cocotb tests in a bounded worker subprocess."""

    rtl_dir = rtl_dir.resolve()
    tests_dir = tests_dir.resolve()
    reference_dir = reference_dir.resolve()
    build_dir = build_dir.resolve()
    report_path = report_path.resolve()
    build_dir.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)

    sources = ([Path(path).resolve() for path in source_files] if source_files is not None
               else sorted({*rtl_dir.rglob("*.sv"), *rtl_dir.rglob("*.v")}))
    if not sources:
        raise FileNotFoundError(f"No Verilog/SystemVerilog sources found under {rtl_dir}")
    if len(set(sources)) != len(sources) or any(not path.is_file() for path in sources):
        raise ValueError("Explicit RTL sources must be existing, unique files in dependency order")
    includes = [Path(path).resolve() for path in include_dirs]
    if any(not path.is_dir() for path in includes):
        raise ValueError("RTL include directories must exist")
    if hdl_language not in {None, "1364-2005", "1800-2017"}:
        raise ValueError("Unsupported explicit HDL language")
    if timescale_override not in {None, "1ns/1ps"}:
        raise ValueError("Unsupported timescale override")
    if not test_modules:
        raise ValueError("At least one cocotb test module is required")

    if shutil.which("verilator") is None:
        result = {
            "stage": "cocotb_regression",
            "status": "TOOL_UNAVAILABLE",
            "failure_class": None,
            "tests": 0,
            "failures": 0,
            "seed": seed,
            "top_module": top_module,
            "test_modules": test_modules,
            "results_xml": None,
            "stdout": "",
            "stderr": "verilator executable not found on PATH",
        }
        _write_json(report_path, result)
        return result

    config_path = build_dir / "cocotb_worker_config.json"
    worker_result_path = build_dir / "cocotb_worker_result.json"
    results_xml = build_dir / "results.xml"
    coverage_config_path = build_dir / "functional_coverage_config.json"
    if coverage_plan is not None:
        if coverage_report_path is None:
            raise ValueError("coverage_report_path is required with coverage_plan")
        coverage_report_path = coverage_report_path.resolve()
        _write_json(coverage_config_path, coverage_plan)
        if coverage_report_path.exists():
            coverage_report_path.unlink()
    if stimulus_ledger_report_path is not None:
        stimulus_ledger_report_path = stimulus_ledger_report_path.resolve()
        if stimulus_ledger_report_path.exists():
            stimulus_ledger_report_path.unlink()
    config = {
        "public_signals": public_signals,
        "sources": [str(path) for path in sources],
        "include_dirs": [str(path) for path in includes],
        "hdl_language": hdl_language,
        "timescale_override": timescale_override,
        "top_module": top_module,
        "tests_dir": str(tests_dir),
        "reference_dir": str(reference_dir),
        "test_modules": test_modules,
        "seed": seed,
        "build_dir": str(build_dir),
        "results_xml": str(results_xml),
        "worker_result_path": str(worker_result_path),
        "coverage_config_path": (
            str(coverage_config_path) if coverage_plan is not None else None
        ),
        "coverage_plan": dict(coverage_plan) if coverage_plan is not None else None,
        "coverage_report_path": (
            str(coverage_report_path) if coverage_report_path is not None else None
        ),
        "stimulus_ledger_report_path": (
            str(stimulus_ledger_report_path)
            if stimulus_ledger_report_path is not None
            else None
        ),
        "simulation_env": {
            str(name): str(value)
            for name, value in (simulation_env or {}).items()
        },
    }
    _write_json(config_path, config)
    if worker_result_path.exists():
        worker_result_path.unlink()
    if results_xml.exists():
        results_xml.unlink()

    command = [
        sys.executable,
        "-m",
        "multigent.tools.cocotb_runner",
        "--worker-config",
        str(config_path),
    ]
    try:
        completed = run_process(
            command,
            # The caller may import this variant by sys.path from a comparison
            # directory. That in-process path is not inherited by a new Python
            # worker; resolve the loaded package's root, not the caller's cwd.
            cwd=str(Path(__file__).resolve().parents[2]),
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        result = {
            "stage": "cocotb_regression",
            "status": "TIMEOUT",
            "failure_class": "SIMULATION_TIMEOUT",
            "tests": 0,
            "failures": 0,
            "seed": seed,
            "top_module": top_module,
            "test_modules": test_modules,
            "results_xml": str(results_xml),
            "stdout": exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
            "stderr": exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""),
        }
        _write_json(report_path, result)
        return result

    if worker_result_path.is_file():
        worker = json.loads(worker_result_path.read_text(encoding="utf-8"))
        if not isinstance(worker, dict):
            raise RuntimeError("cocotb worker result is not a JSON object")
        result = dict(worker)
    else:
        combined = f"{completed.stdout}\n{completed.stderr}".lower()
        if (
            "modulenotfounderror" in combined
            or "importerror" in combined
            or "syntaxerror" in combined
        ):
            failure_class = "TESTBENCH_ERROR"
        else:
            failure_class = "UNKNOWN"
        result = {
            "stage": "cocotb_regression",
            "status": "SIMULATION_FAILURE",
            "failure_class": failure_class,
            "tests": 0,
            "failures": 0,
            "seed": seed,
            "top_module": top_module,
            "test_modules": test_modules,
            "results_xml": str(results_xml),
        }

    if completed.returncode != 0 and result.get("status") == "PASS":
        result.update(status="SIMULATION_FAILURE", failure_class="UNKNOWN")
    build_log = completed.stdout + "\n" + completed.stderr
    if result.get("status") == "SIMULATION_BUILD_FAILURE" and any(token in build_log for token in ("command not found", "No such file or directory", "SRE module mismatch")):
        result.update(status="TOOL_UNAVAILABLE", failure_class=None)
    result["worker_return_code"] = completed.returncode
    result["stdout"] = completed.stdout
    result["stderr"] = completed.stderr
    if stimulus_ledger_report_path is not None:
        result["stimulus_ledger"] = _finalize_stimulus_ledger(
            stimulus_ledger_report_path,
            status=str(result.get("status", "UNKNOWN")),
            seed=seed,
            top_module=top_module,
            test_modules=test_modules,
        )
    _write_json(report_path, result)
    return result


def run_cold_cocotb_regression(**options: Any) -> dict[str, Any]:
    """Run each one-test module in a clean simulator, then combine measured evidence."""
    modules = options["test_modules"]
    tests_dir = options["tests_dir"]
    if not modules or len(set(modules)) != len(modules):
        raise ValueError("Cold execution requires a unique, nonempty module list")
    for module in modules:
        tree = ast.parse(_test_module_source_path(tests_dir, module).read_text())
        count = sum(isinstance(node, ast.AsyncFunctionDef) and any(
            isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
            and isinstance(d.func.value, ast.Name) and d.func.value.id == "cocotb"
            and d.func.attr == "test" for d in node.decorator_list) for node in tree.body)
        if count != 1:
            result = dict(status="SIMULATION_FAILURE", failure_class="TESTBENCH_ERROR",
                          tests=0, failures=0, test_modules=modules,
                          worker_error="Cold execution requires exactly one cocotb test per module")
            _write_json(options["report_path"], result)
            return result
    rows, records, coverages = [], [], []
    deadline = monotonic() + options["timeout_seconds"]
    for index, module in enumerate(modules):
        remaining = int(deadline - monotonic())
        if remaining < 1:
            rows.append(dict(status="TIMEOUT", failure_class="SIMULATION_TIMEOUT", test_modules=[module]))
            break
        folder = options["build_dir"] / f"module-{index:03d}"
        row = run_cocotb_regression(**{**options, "test_modules": [module], "build_dir": folder,
            "report_path": folder / "simulation.json", "timeout_seconds": remaining,
            "coverage_report_path": folder / "coverage.json",
            "stimulus_ledger_report_path": folder / "ledger.json"})
        rows.append(row)
        coverages.append(row.get("functional_coverage", {}))
        if (folder / "ledger.json").exists():
            records.extend(json.loads((folder / "ledger.json").read_text())["records"])
    hits = Counter()
    for coverage in coverages:
        hits.update(coverage.get("bin_hits", {}))
    plan = options.get("coverage_plan") or {}
    raw = {key: sum(c.get(key, 0) for c in coverages) for key in (
        "samples", "operation_samples", "directed_operation_samples", "randomized_operation_samples",
        "stimulus_count", "directed_stimuli", "randomized_stimuli")}
    for key in ("assertion_failures", "execution_failures", "failure_records",
                "operation_sampling", "solver_reachability"):
        raw[key] = [value for c in coverages for value in c.get(key, [])]
    raw["stimulus_ledger_enabled"] = True
    raw["obligations"] = [
        {"id": item["id"], "bins": [{"name": b["name"], "hits": hits[f'{item["id"]}.{b["name"]}']}
                                   for b in item["bins"]]}
        for item in plan.get("obligations", [])]
    coverage_path = options["coverage_report_path"]
    config_path = options["build_dir"] / "combined-coverage-plan.json"
    _write_json(coverage_path, raw)
    _write_json(config_path, plan)
    coverage = evaluate_functional_coverage_report(coverage_path, config_path)
    unavailable = any(r["status"] == "TOOL_UNAVAILABLE" for r in rows)
    timeout = any(r["status"] == "TIMEOUT" for r in rows)
    failures = [r for r in rows if r["status"] != "PASS" or r.get("tests") != 1]
    status = ("TOOL_UNAVAILABLE" if unavailable else "TIMEOUT" if timeout else
              "SIMULATION_FAILURE" if failures else "PASS")
    if any(not c or set(c.get("missing_bins", [])) & {"runtime_report_missing", "invalid_runtime_report"}
           for c in coverages):
        coverage["missing_bins"].append("invalid_runtime_report")
        coverage["status"] = "FAIL"
    ledger_path = options["stimulus_ledger_report_path"]
    _write_json(ledger_path, {"records": records})
    ledger = _finalize_stimulus_ledger(ledger_path, status=status, seed=options["seed"],
        top_module=options["top_module"], test_modules=modules)
    result = dict(status=status, failure_class=failures[0].get("failure_class") if failures else None,
                  tests=sum(r.get("tests", 0) for r in rows), failures=sum(r.get("failures", 0) for r in rows),
                  seed=options["seed"], top_module=options["top_module"], test_modules=modules,
                  cold_process_per_module=True, module_results=rows, functional_coverage=coverage,
                  failure_evidence=raw["failure_records"], stimulus_ledger=ledger)
    _write_json(options["report_path"], result)
    return result


def _worker(config: Mapping[str, Any]) -> dict[str, Any]:
    """Execute cocotb runner in the isolated worker process."""

    result_path = Path(str(config["worker_result_path"]))
    results_xml = Path(str(config["results_xml"]))
    build_dir = Path(str(config["build_dir"]))
    tests_dir = Path(str(config["tests_dir"]))
    reference_dir = Path(str(config["reference_dir"]))
    test_modules = [str(item) for item in config["test_modules"]]
    top_module = str(config["top_module"])
    seed = int(config["seed"])

    try:
        from cocotb_tools.check_results import get_results
        from cocotb_tools.runner import get_runner
    except ImportError as exc:
        result = {
            "stage": "cocotb_regression",
            "status": "TOOL_UNAVAILABLE",
            "failure_class": None,
            "tests": 0,
            "failures": 0,
            "seed": seed,
            "top_module": top_module,
            "test_modules": test_modules,
            "results_xml": str(results_xml),
            "worker_error": f"cocotb import failed: {exc}",
        }
        _write_json(result_path, result)
        return result

    workspace_root = reference_dir.parent
    pythonpath_parts = [
        str(tests_dir),
        str(reference_dir),
        str(workspace_root),
    ]
    existing = os.environ.get("PYTHONPATH", "").strip()
    if existing:
        pythonpath_parts.append(existing)
    # cocotb 2.x overwrites extra_env[PYTHONPATH] with sys.path.
    # Set the worker's actual import path so both flat and reference.* imports work.
    sys.path[:0] = [str(tests_dir), str(reference_dir), str(workspace_root)]
    extra_env = {"PYTHONPATH": os.pathsep.join(pythonpath_parts)}
    for name, value in config.get("simulation_env", {}).items():
        if not isinstance(name, str) or not name or "=" in name or "\x00" in name:
            raise ValueError(f"invalid simulation environment name {name!r}")
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError(f"invalid simulation environment value for {name!r}")
        extra_env[name] = value
    coverage_config = config.get("coverage_config_path")
    coverage_report = config.get("coverage_report_path")
    stimulus_ledger_report = config.get("stimulus_ledger_report_path")
    if coverage_config and coverage_report:
        extra_env["NPU_FUNCTIONAL_COVERAGE_CONFIG"] = str(coverage_config)
        extra_env["NPU_FUNCTIONAL_COVERAGE_REPORT"] = str(coverage_report)
        if stimulus_ledger_report:
            extra_env["NPU_STIMULUS_LEDGER_REPORT"] = str(
                stimulus_ledger_report
            )

    for key in ("COCOTB_TEST_FILTER", "COCOTB_TESTCASE", "TESTCASE", "COCOTB_TEST_MODULES"):
        os.environ.pop(key, None)
    os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")
    runner = get_runner("verilator")
    try:
        runner.build(
            sources=[Path(str(item)) for item in config["sources"]],
            includes=[Path(str(item)) for item in config.get("include_dirs", [])],
            hdl_toplevel=top_module,
            build_dir=build_dir,
            always=True,
            clean=True,
            build_args=[
                "-Wno-fatal",
                "--no-timing",
                # Verilator releases near the cocotb-supported minimum can
                # reject synthesizable HLS shift-register templates when a
                # delayed array-assignment loop exceeds the default unroll
                # ceiling. Raising the ceiling affects elaboration capacity,
                # not the behavior of designs that already build.
                "--unroll-count",
                "4096",
                "--unroll-stmts",
                "500000",
            ] + (["--public-flat-rw"] if config.get("public_signals") else [])
              + (["--language", config["hdl_language"]] if config.get("hdl_language") else [])
              + (["--timescale-override", config["timescale_override"]] if config.get("timescale_override") else []),
        )
    except BaseException as exc:
        result = {
            "stage": "cocotb_regression",
            "status": "SIMULATION_BUILD_FAILURE",
            "failure_class": "ELABORATION_ERROR",
            "tests": 0,
            "failures": 0,
            "seed": seed,
            "top_module": top_module,
            "test_modules": test_modules,
            "results_xml": str(results_xml),
            "worker_error": f"{type(exc).__name__}: {exc}",
        }
        _write_json(result_path, result)
        return result

    if coverage_config and config.get("coverage_plan") is not None:
        _write_json(Path(str(coverage_config)), config["coverage_plan"])

    simulation_exception: BaseException | None = None
    try:
        runner.test(
            test_module=test_modules,
            hdl_toplevel=top_module,
            build_dir=build_dir,
            test_dir=tests_dir,
            results_xml=str(results_xml),
            seed=seed,
            extra_env=extra_env,
        )
    except BaseException as exc:
        simulation_exception = exc

    try:
        tests, failures = get_results(results_xml)
        expected_count = 0
        test_sources = {module: _test_module_source_path(tests_dir, module) for module in test_modules}
        for module in test_modules:
            tree = ast.parse(test_sources[module].read_text())
            expected_count += sum(1 for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef)
                                  and any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                                          and d.func.attr == "test" for d in node.decorator_list))
    except Exception as exc:
        text = (
            f"{type(simulation_exception).__name__}: {simulation_exception}"
            if simulation_exception
            else ""
        )
        lowered = text.lower()
        failure_class = (
            "TESTBENCH_ERROR"
            if any(
                token in lowered
                for token in ("modulenotfounderror", "importerror", "syntaxerror")
            )
            else "UNKNOWN"
        )
        result = {
            "stage": "cocotb_regression",
            "status": "SIMULATION_FAILURE",
            "failure_class": failure_class,
            "tests": 0,
            "failures": 0,
            "seed": seed,
            "top_module": top_module,
            "test_modules": test_modules,
            "results_xml": str(results_xml),
            "worker_error": f"results unavailable: {exc}; simulation={text}",
        }
        _write_json(result_path, result)
        return result

    coverage = evaluate_functional_coverage_report(
        Path(str(coverage_report)) if coverage_report else None,
        Path(str(coverage_config)) if coverage_config else None,
    )
    from multigent.verifier_tool.orchestration.execution_evidence import reconcile_xunit_failures
    coverage = reconcile_xunit_failures(coverage, results_xml,
        test_sources)
    simulation_pass = (
        "PASS"
        if tests >= max(1, expected_count) and failures == 0 and simulation_exception is None and xunit_complete(results_xml)
        else "SIMULATION_FAILURE"
    )
    from multigent.verifier_tool.orchestration.acceptance import coverage_execution_blocked, coverage_review_state
    status = (
        "COVERAGE_FAILURE"
        if (
            simulation_pass == "PASS"
            and coverage_config
            and coverage_report
            and coverage_execution_blocked(coverage)
        )
        else simulation_pass
    )
    from multigent.verifier_tool.orchestration.failure_reporting import assess_execution
    assessment = assess_execution(coverage.get("failure_records", []),
                                  assertion_failures=coverage.get("assertion_failures", []),
                                  tests=tests, failures=failures)
    result = {
        "stage": "cocotb_regression",
        "status": status,
        "failure_class": (
            None
            if status == "PASS"
            else "COVERAGE_MISS"
            if status == "COVERAGE_FAILURE"
            else "UNKNOWN"
        ),
        "tests": tests,
        "failures": failures,
        "seed": seed,
        "top_module": top_module,
        "test_modules": test_modules,
        "results_xml": str(results_xml),
        "worker_error": (
            None
            if simulation_exception is None
            else f"{type(simulation_exception).__name__}: {simulation_exception}"
        ),
        "functional_coverage": coverage,
        "coverage_review": coverage_review_state(coverage),
        # Evidence kind is not blame: a failed comparison can expose either a
        # bad checker or bad RTL. Keep UNKNOWN until independent diagnosis.
        "failure_evidence": coverage.get("failure_records", []),
        "execution_assessment": assessment,
        "observed_failure_kind": (
            "MIXED" if coverage.get("assertion_failures") and coverage.get("execution_failures")
            else "ASSERTION" if coverage.get("assertion_failures")
            else "STIMULUS_BLOCKED" if assessment["stimulus_blocked_tests"]
            else "TEST_EXCEPTION" if coverage.get("failure_records") else None
        ),
    }
    _write_json(result_path, result)
    return result


def xunit_complete(path: Path) -> bool:
    """Reject vacuous passes, skipped cases, errors and malformed result files."""
    try:
        cases = ET.parse(path).getroot().findall('.//testcase')
        return bool(cases) and all(not any(c.find(tag) is not None for tag in ('skipped','failure','error')) for c in cases)
    except (ET.ParseError, OSError):
        return False


def evaluate_functional_coverage_report(
    report_path: Path | None, config_path: Path | None
) -> dict[str, Any]:
    """Recompute closure from runner-owned plan and monitor-produced hit counts."""

    if report_path is None or config_path is None:
        return {
            "status": "NOT_CONFIGURED",
            "missing_bins": [],
            "covered_bins": [],
            "bin_hits": {},
        }
    if not report_path.is_file():
        return {
            "status": "FAIL",
            "coverage_percent": 0.0,
            "missing_bins": ["runtime_report_missing"],
            "covered_bins": [],
            "bin_hits": {},
            "report_path": str(report_path),
        }
    try:
        plan = json.loads(config_path.read_text(encoding="utf-8"))
        raw = json.loads(report_path.read_text(encoding="utf-8"))
        observed = {
            str(obligation["id"]): {
                str(item["name"]): int(item["hits"])
                for item in obligation.get("bins", [])
            }
            for obligation in raw.get("obligations", [])
        }
        missing: list[str] = []
        covered: list[str] = []
        bin_hits: dict[str, int] = {}
        hit_bins = 0
        total_bins = 0
        for obligation in plan.get("obligations", []):
            obligation_id = str(obligation["id"])
            for item in obligation.get("bins", []):
                required = bool(item.get("required", True))
                bin_name = str(item["name"])
                count = observed.get(obligation_id, {}).get(bin_name, 0)
                bin_id = f"{obligation_id}.{bin_name}"
                bin_hits[bin_id] = count
                if count > 0:
                    covered.append(bin_id)
                if required:
                    total_bins += 1
                    hit_bins += int(count > 0)
                if required and count == 0:
                    missing.append(bin_id)
        assertion_failures = list(map(str, raw.get("assertion_failures", [])))
        execution_failures = list(map(str, raw.get("execution_failures", [])))
        minimum_randomized = int(
            plan.get("requirements", {}).get("randomized_transactions_minimum", 0)
        )
        randomized_samples = int(raw.get("randomized_operation_samples", 0))
        ledger_enabled = bool(raw.get("stimulus_ledger_enabled", False))
        randomized_transactions = int(
            raw.get("randomized_stimuli", 0)
            if ledger_enabled
            else randomized_samples
        )
        if randomized_transactions < minimum_randomized:
            missing.append(
                f"runtime.randomized_transactions.minimum_{minimum_randomized}"
            )
        return {
            "status": "PASS" if not missing and not assertion_failures and not execution_failures else "FAIL",
            "samples": int(raw.get("samples", 0)),
            "operation_samples": int(raw.get("operation_samples", 0)),
            "directed_operation_samples": int(
                raw.get("directed_operation_samples", 0)
            ),
            "randomized_operation_samples": randomized_samples,
            "stimulus_count": int(raw.get("stimulus_count", 0)),
            "directed_stimuli": int(raw.get("directed_stimuli", 0)),
            "randomized_stimuli": int(raw.get("randomized_stimuli", 0)),
            "randomized_transactions_observed": randomized_transactions,
            "stimulus_ledger_enabled": ledger_enabled,
            "randomized_transactions_minimum": minimum_randomized,
            "coverage_engine": str(raw.get("coverage_engine", "")),
            "required_bins": total_bins,
            "hit_bins": hit_bins,
            "coverage_percent": (
                100.0 if not total_bins else 100.0 * hit_bins / total_bins
            ),
            "missing_bins": missing,
            "covered_bins": sorted(covered),
            "bin_hits": dict(sorted(bin_hits.items())),
            "assertion_failures": assertion_failures,
            "execution_failures": execution_failures,
            "failure_records": list(raw.get("failure_records", [])),
            "last_observed_snapshot": dict(
                raw.get("last_observed_snapshot", {})
                if isinstance(raw.get("last_observed_snapshot", {}), Mapping)
                else {}
            ),
            "operation_sampling": list(raw.get("operation_sampling", [])),
            "solver_reachability": list(raw.get("solver_reachability", [])),
            "report_path": str(report_path),
        }
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        return {
            "status": "FAIL",
            "coverage_percent": 0.0,
            "missing_bins": ["invalid_runtime_report"],
            "covered_bins": [],
            "bin_hits": {},
            "error": f"{type(exc).__name__}: {exc}",
            "report_path": str(report_path),
        }


def _finalize_stimulus_ledger(
    path: Path,
    *,
    status: str,
    seed: int,
    top_module: str,
    test_modules: list[str],
) -> dict[str, Any]:
    """Attach reproducibility metadata and return a compact result summary."""

    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        raw = {}
    records = raw.get("records", [])
    if not isinstance(records, list):
        records = []
    ledger = {
        "schema_version": 1,
        "status": status,
        "seed": seed,
        "top_module": top_module,
        "test_modules": list(test_modules),
        "stimulus_count": len(records),
        "directed_stimuli": sum(
            1 for item in records if isinstance(item, Mapping) and item.get("kind") == "directed"
        ),
        "randomized_stimuli": sum(
            1 for item in records if isinstance(item, Mapping) and item.get("kind") == "randomized"
        ),
        "records": records,
    }
    _write_json(path, ledger)
    return {
        "path": str(path),
        "status": status,
        "stimulus_count": ledger["stimulus_count"],
        "directed_stimuli": ledger["directed_stimuli"],
        "randomized_stimuli": ledger["randomized_stimuli"],
    }


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(value), indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="cocotb deterministic worker")
    parser.add_argument("--worker-config", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.worker_config.read_text(encoding="utf-8"))
    result = _worker(config)
    if result["status"] not in {"PASS", "TOOL_UNAVAILABLE"}:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
