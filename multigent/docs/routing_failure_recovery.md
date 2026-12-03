# Recovering from a baseline routing failure

Vivado can return process exit code zero while its routing reports contain an
illegal implementation. Previously `parse_reports()` raised a generic exception,
`run_bundle()` returned `REPORT_INCOMPLETE`, and `route_after_synthesis()` went
directly to the final report. No PPA optimization or RTL repair was attempted.

This is independent of functional verification: correct RTL can still fail
physical routing. The full-verification flow needs an implementation repair path
without treating illegal-route timing as valid PPA.

## Exact behavior change

Before:

```text
full regression PASS -> Vivado exit 0, illegal route
-> REPORT_INCOMPLETE, metrics=null -> final_report
```

After:

```text
full regression PASS -> Vivado exit 0, illegal route
-> ROUTING_FAILED, metrics=null -> source-bound implementation diagnostics
-> debugger -> authorized SYNTHESIS_REPAIR -> fresh full regression
-> fresh Vivado attempt
```

Missing or invalid routing flags remain `REPORT_INCOMPLETE`. Other incomplete
reports and infrastructure failures do not authorize speculative RTL changes.
Only a legally routed implementation can produce completed PPA metrics.

## Code delta

| File | Change |
| --- | --- |
| `tools/vivado.py` | Validate both routing booleans; raise `RoutingFailure` for an explicit illegal route; return `ROUTING_FAILED` with null metrics. Save post-placement diagnostic reports before routing. |
| `schemas/synthesis_result.schema.json` | Admit the new result status. |
| `tools/synthesis_failure.py` | Bind the failed source manifest, route report, timing-status file and diagnostics by SHA-256. Pass bounded report excerpts to the debugger. Recognize the exact old routing-related `REPORT_INCOMPLETE` result without changing it. |
| `orchestration/ppa_node.py` | Capture implementation failure evidence and route it to the debugger while its repair budget remains. Consume the prior verification ticket. |
| `orchestration/state.py`, `orchestration/graph.py` | Record an independent implementation-repair count; add `--max-synthesis-repair-iterations` (default 3) and explicit exhaustion handling. Resume cannot increase the saved budget. |
| `agents/debugger.py`, `orchestration/debugger_node.py` | Accept validated implementation evidence even though prior functional verification passed. Authorize `SYNTHESIS_REPAIR`, retain frozen verifier ownership, and count implementation repairs independently. |
| `agents/rtl_generator.py` | Apply the existing affected/protected-module checks to `SYNTHESIS_REPAIR`, require FULL regression, and clear stale failure evidence after generation. |
| `orchestration/routes.py` | Resume a pending diagnosis/authorized repair and terminate implementation-only evidence requests without entering a testbench repair loop. |
| `tests/test_routing_repair.py` | Exercise zero-exit illegal routes, malformed evidence, legacy results, tampering, repair scope, native graph recovery, budget exhaustion and rejection by fresh regression. |

The local team copy already had the synthesis-repair infrastructure; its original
fix touched two runtime modules, one schema and two test files. This backport
includes the missing connections needed by the older public `blackhole` branch.
It does not copy experiment launchers, API credentials, cost ledgers, static-only
mode, generated hardware or unrelated team workflow changes.

## Validation and limits

Offline regression command:

```bash
python -m pytest -q \
  multigent/tests/test_routing_repair.py \
  multigent/tests/test_vivado_pipeline.py \
  multigent/tests/test_debugger.py \
  multigent/tests/test_rtl_repair_scope.py \
  multigent/tests/test_contract_parallel_flow.py \
  multigent/tests/test_rtl_generator.py \
  multigent/tests/test_graph.py \
  multigent/tests/test_orchestration.py
```

Result: **118 passed**. These fixtures do not constitute FPGA PPA measurements.
The graph tests specifically verify that a failed post-repair functional
regression prevents another Vivado invocation.

Separately, the actual archived `b0001-03-gated-ffn` failure was recognized by the
patched team runtime. A labeled debugging continuation reached native debugger
diagnosis, native RTL repair, fresh lint/elaboration PASS and a queued new Vivado
attempt. That continuation retained the original static-only scope and has a
known arithmetic limitation. It establishes recovery orchestration; legal
physical recovery and functional correctness are separate pending claims.
