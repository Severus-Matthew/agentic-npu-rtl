"""Non-retrieved authoring patterns, not executable verification primitives.

Both retrieval arms receive identical patterns. A missing numerical model,
observation binding or implementation must remain an explicit gap.
"""

from __future__ import annotations


COMMON_EXECUTION_SCAFFOLD = """Use the following execution shape:
1. Preserve the frozen request and its three assertion/coverage/stimulus branches.
   Bind exact observation names; declare independent reference/configuration
   arguments separately. A local Python record format is yours to implement,
   not a missing hardware contract or a new tool schema.
2. Start clocks, responders and public observers before the required activating
   transition, including reset when reset/recovery is part of the requirement.
   Pass one unstarted stimulus coroutine to a capture that owns execution.
   Associate each accepted event with its defining clock and saved pre-edge tuple.
3. Drive selected scenarios, await their bounded completion, and retain their
   matching observations. For scheduled responses, handle zero delay and overdue
   queued work without silently losing it after the service point has passed.
   Prefer one finite literal table iterated by the test. Copy the same parameter
   names and values into scenario metadata. Report unexercised scenarios for
   stimulus improvement; do not turn missing bin hits into correctness failures.
4. Call the assertion with observed evidence plus an independent expectation;
   assert its returned decision. Classify actual witnesses and record returned
   hits with the exact request ID, including an empty hit set. Record each
   executed stimulus once, with independent expected and observed origins.
   Return bins only when their predicates match that evidence. An unconditional
   nonempty set is not a classifier. For forwarding, prefer explicit arguments
   over opaque dictionary mutation or dynamic keyword construction. A thin
   helper wrapper must propagate the real assertion's failure, not ignore a
   Boolean decision or replace measured data with a literal.
5. Cleanup must not suppress the test's exception. Cancel owned background tasks
   only after required observation/completion; handle cancellation locally around
   cleanup, not around the entire test. Unfinished checks are not PASS.
For temporal properties, name the exact activating and terminal events separately:
another pipeline's done, scan end or old sticky status is not interchangeable.
Establish the current epoch and complete required window before awarding credit.
This is an authoring pattern, not a new helper or a qualified feature. Use only
the existing normative APIs and actual frozen interface bindings.
"""


OPERATION_EXACT_SEQUENCE_EXAMPLE = '''def reference_compute(accepted_input_records, reference_spec):
    # Implement independently from the frozen numerical/functional contract.
    raise NotImplementedError("Implement the contract-specific golden model")


def classify_observed_operation(accepted_input_records, observed_result_records):
    # Implement exact legal bins from measured, complete scenario witnesses.
    raise NotImplementedError("Implement the contract-specific coverage predicate")


def operation_assertion(accepted_input_records, observed_result_records, *, reference_spec):
    if accepted_input_records is None or observed_result_records is None:
        raise AssertionError("Required public operation evidence was not collected")
    expected = reference_compute(accepted_input_records, reference_spec)
    if expected is None or expected is NotImplemented:
        raise NotImplementedError("Golden model did not produce expected results")
    # This example assumes an exact ordered sequence of valid results.
    # LLM-GENERATED OPERATION ASSERTION [REPLACE_WITH_EXACT_FEATURE_ID]
    assert len(observed_result_records) == len(expected), "Result cardinality mismatch"
    for index, (actual, wanted) in enumerate(zip(observed_result_records, expected)):
        # LLM-GENERATED OPERATION ASSERTION [REPLACE_WITH_EXACT_FEATURE_ID]
        assert actual == wanted, f"Result mismatch at {index}: {actual!r} != {wanted!r}"
    return True


def operation_coverage(accepted_input_records, observed_result_records, *, declared_bins):
    if accepted_input_records is None or observed_result_records is None:
        raise AssertionError("Required public operation evidence was not collected")
    hits = classify_observed_operation(accepted_input_records, observed_result_records)
    if not isinstance(hits, (list, tuple, set, frozenset)):
        raise AssertionError("Coverage classifier must return declared bin names")
    hits = set(hits)
    # LLM-GENERATED OPERATION ASSERTION [REPLACE_WITH_EXACT_FEATURE_ID.coverage]
    assert hits <= set(declared_bins), "Undeclared operation coverage bin"
    return hits


async def operation_stimulus(dut, *, scenario):
    # Drive/await a real normative driver using this exact scenario's parameters.
    raise NotImplementedError("Implement real public-interface operation stimulus")
'''


OPERATION_SCAFFOLD_GUIDANCE = """DEFAULT OPERATION WRITING SKELETON (NOT A RETRIEVED ORACLE)
----------------------------------------------------------
A missing related primitive does not remove the writing pattern below. It does
not supply missing arithmetic, a data format, a valid signal or a latency bound.
The example uses verifier-owned local names, not new required observation names
or library APIs. Bind/rename them to the frozen request's exact observations and
branch parameters. Put definitions in generated tests/*.py or reference/*.py,
and keep all three branches reachable from a real instrumented cocotb test.

Exact-sequence example (replace every fail-closed implementation hook):

```python
""" + OPERATION_EXACT_SEQUENCE_EXAMPLE + """```

In the reachable test: start observation before operation_stimulus, await the
capture and contract-defined completion, and select the matched job/epoch's
actually accepted inputs and valid outputs. Require a real activating witness;
an idle/empty trace cannot activate a positive test. Call operation_assertion
and assert its True result. Call operation_coverage on the same observed case,
then call
_contract_record_extension_coverage(<exact request ID>, hits). Use existing
checked-job/ledger APIs only when their frozen applicability holds; never count
a composite helper's already-recorded job twice.

Do not assert that intended coverage bins were hit during DUT execution. Check
predicate feasibility separately with legal positive/negative self-check cases;
these witnesses never count as DUT coverage. Report missing runtime hits for
later stimulus refinement without weakening the predicate or fabricating hits.

The reference may consume accepted operands/configuration, never the DUT result
being checked. Preserve widths, signedness, stage conversions, rounding, overflow,
approximations and exceptional values. The exact comparison above is only for
an exact ordered-sequence contract: implement specified tolerances, masks,
coordinates, framing or keyed/unordered matching explicitly where required.
Do not impose an unsupported sequence order or infer missing coordinates.
Check cardinality before zip; pairwise comparison alone misses dropped results.
Conservation/range/normalization relations supplement, not replace, an available
independent value oracle. Use only bins justified by the residual requirement,
not the example's topic or stimulus labels. Missing output validity or numeric
semantics remains a contract gap, while absent local Python glue is your task.
Unimplemented hooks must raise, never return True, an empty oracle or all bins.
No example is an existing_primitive or evidence that verification succeeded.

SOLVER API (available with or without retrieved examples)
Import OperationSolverDAG and record_solver_fallback from verifier_tool.
Construct OperationSolverDAG(inputs={name: z3_symbol},
    stages={name: connected_z3_expression}, constraints=[legal_z3_conditions],
    bins={exact_bin_name: z3_boolean_predicate}, semantics=<contract correspondence>,
    model_scope="exact"). Native Z3 expressions are authored by you; no automatic
Python-to-DAG translation is performed. Flatten tensors into scalar symbols and
decode them back into contract-legal logical input objects for the adapter.
model.generate(target, decode=<assignment_to_stimulus>,
    replay=<independent_legality_and_golden_bin_check>, timeout_ms=10000,
    max_attempts=<positive bound>) returns a SolverTargetResult. Only status
"witness" supplies replayed result.stimulus for the real driver. Other statuses
are "unsat", "unknown", "no_witness_in_subset" or "replay_failed"; report them
without dropping obligations. model.solve(target) returns raw SAT input values
without concrete replay and is not sufficient by itself for usable stimulus.
model.classify(actual_accepted_scalar_values) reuses the exact model's predicates
after output checking; it does not record hits or inspect the DUT. Relaxations
and search subsets cannot be used as full runtime classifiers. Store justified
representation gaps with record_solver_fallback(targets=[...],
    unsupported_semantics=..., reason=..., alternative_validation=...) in
a generated reference module's SOLVER_FALLBACKS list; summarize the limitation
in known_verification_gaps. It is not a new schema field or a runtime classifier
parameter. That record is not proof of impossibility.
"""


def render_extension_scaffold_guidance(*, domain: str | None = None) -> str:
    """Always provide structure; add computation shape only in its domain."""
    if domain is not None and (not isinstance(domain, str) or domain not in {
        "protocol", "lifecycle", "operation"
    }):
        raise ValueError(f"Unknown extension-scaffold domain: {domain!r}")
    sections = [COMMON_EXECUTION_SCAFFOLD.strip()]
    if domain in (None, "operation"):
        sections.append(OPERATION_SCAFFOLD_GUIDANCE.strip())
    return "\n\n".join(sections)
