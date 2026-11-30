"""Design-independent assertion reasoning shared by all Verifier prompt paths.

These instructions are not retrieved examples, new checker primitives or proof
that an authored checker is correct. Keep experiment IDs, signal names, numeric
defaults, fault recipes and implementation patches out of this module.
"""

from __future__ import annotations


COMMON_ASSERTION_GUIDANCE = """COMMON ASSERTION REASONING
--------------------------
- Require an enabling window, public evidence, independent
  expectation and executable failure condition.
  Preserve requirements/schema; request no extra schema fields.
- Derive expectations from frozen semantics and accepted inputs, never copied
  outputs. Separate expectation/configuration parameters from observations;
  planned traffic is not evidence.
- Check correspondence, value correctness, stability, ordering and cardinality
  separately. Stable-but-wrong data remains wrong; activity does not prove payload
  correctness. Respect valid qualifiers, meaningful lanes and don't-care fields.
  Use an equality API only for exact relations; test inequalities explicitly.
- Unobserved events earn no credit. Distinguish missing activation/evidence,
  observer/checker defects and demonstrated RTL violations; never weaken
  properties. Bin counts or static validation alone do not establish assertion
  completeness or correctness.
- Coverage requires its complete witness: issuing commands cannot prove result
  correctness; endpoint presence cannot establish order, interval preconditions
  or data identity.
- Classify each bin by its actual predicate, not by the function or scenario
  being called. Never return a fixed nonempty bin set, even behind a local name
  or after a separate assertion. Read the accepted data, checked golden trace or
  required measured events to decide membership. Golden intermediates may
  classify numerical cases after output checking; they are not internal probes.
- Keep scenario metadata and execution tied to the same finite parameter table
  where convenient. A scenario name or declaration is not execution evidence.
  Coverage definitions and stimulus completeness are separate: record missing
  hits for later stimulus improvement, not as failures of an otherwise correct
  assertion. Do not assert that every coverage bin or intended scenario was hit.
  Use explicit observation keyword arguments when forwarding would be opaque;
  keep expected/reference configuration separate from measured observations.
- For temporal coverage, require the actual activating transition and its public
  preconditions. Idle activity or satisfying an upper bound alone is not evidence
  of cancellation or concurrent work; award the bin only for a measured witness.
  No trigger means no hit, not necessarily an assertion failure.
  Stability/persistence needs the complete finite observation window and per-sample
  relation, not merely its start or a truncated window.
- Respect helpers' matching, lifetime and numerical assumptions. Follow their
  normative ABI, consume its failure result, and independently establish trace
  applicability and remaining obligations.
  Cleanup must preserve failures; catch cancellation only around cleanup awaits.
- Use declared public interfaces. Never invent internal monitors, hidden
  state or exact latency. Missing observations must fail clearly or remain
  unverified, never default to idle.
- Repair source/declarations together; preserve requirements, checks, scenarios
  and helper ABIs. Never bypass ABI findings with duplicate traffic.
- Self-check each custom coverage predicate using contract-legal positive
  witnesses and legal near-misses. Derive legality independently from the
  predicate. Show why every required bin can be reached; retain unresolved
  reachability explicitly. These pure self-checks are not DUT coverage hits.
  A classifier must reject absent/wrong events rather than award all bins.
  Use ordinary Python helper tests in your artifacts; no new schema is needed.
- A coverage precondition is not a DUT invariant. If legal inputs do not select
  a case, award no hit instead of failing a correctness assertion. When a case
  is selected, check the DUT property against an independent expectation. Keep
  unactivated checks explicit; never call an unexecuted checker verified.
- Distinguish a representable boundary result from actual overflow or clipping.
  An endpoint output alone does not prove saturation; classify the independent
  pre-conversion mathematical value against the legal representation bounds.
"""

DOMAIN_ASSERTION_GUIDANCE = {
    "protocol": """PROTOCOL ASSERTION REASONING
----------------------------
- Match accepted requests to permitted completions by contractual FIFO/key/order.
  Distinguish presentation, acceptance, success, error and cancellation; repeated
  samples of one phase are not additional transactions.
- Account explicitly for every retired or still-live request. A success-only
  payload helper cannot infer cancellation, error flush or reset policy from an
  unrelated full trace. Use the correctly associated transaction/epoch and
  independently establish why other work was retired; never drop unmatched
  entries merely to balance counts or disable a required completion check.
- Cancellation predicates belong to the interrupted job and expire at the
  contract's fresh-job boundary; ordinary job termination is not permanent
  cancellation of later accepted work.
- Check required fields against matched accepted requests or independent
  responses in their meaningful phase, including buffered forwarding. Stability
  cannot prove retained-field values correct. Enforce retained-field obligations
  through the terminating acceptance edge, not just intermediate stalled samples.
- Respect which helper consumes an event: do not wait again for a completion
  already consumed by a driver or await an aborted request as an ordinary success.
  If a capture owns stimulus execution, pass the unstarted coroutine to it and
  await the outer capture. Use the documented event names and trace fields.
- Follow the API's record shape, not variable names. Channel fields map logical
  names to signals. Cocotb First/Combine take Tasks or Triggers; schedule
  coroutines before combining them.
- Associate each timing claim with the clock and sampling phase that define
  that event. Count receiving-domain edges from receiving-domain observations,
  not from another clock's samples of its level. Capture handshake fields before
  the accepting edge and use that saved tuple; do not infer acceptance from
  post-edge values or claim analog synchronization correctness from simulation.
""",
    "lifecycle": """LIFECYCLE ASSERTION REASONING
-----------------------------
- Partition observations by contractual reset/abort/restart boundaries. Associate
  status with the current job/epoch; old sticky status is not a new result.
  Preserve pending-state policy; automatic starts need no invented handshake.
- Derive expected status separately for each path and current configuration.
  Completion need not mean success, and a fresh recovery must not inherit the
  expected failure of a preceding job. Compare status with the independently
  established current outcome, not the scenario name or a blanket terminal rule.
- Enforce a status value only in its specified validity window. A bit meaningful
  only with a qualifier need not have a prescribed value beforehand. Likewise,
  pulse width, persistence and deadlines are contractual, not universal defaults.
  Decode multi-bit status using its declared encodings, never Python truthiness
  or a nonzero test when both true and false encodings can be nonzero. Repeated
  polls of one sticky completion are not distinct job completions.
- For recovery, check both the interrupted/error epoch and the independent
  fresh job; later success never excuses a skipped failed epoch.
  Do not wait for every backpressured producer to finish before issuing the
  reset/abort intended to interrupt it. Schedule that action concurrently from
  a witnessed, bounded trigger; cancel/dispose old tasks according to the
  contract and then drive a complete independent recovery job.
  Execute required launch/resume actions; polling cannot start unrequested work.
  Bound sticky postconditions by the next reset/job/invalidation, never across
  reset. Reset/completion presence does not establish ordered recovery or
  completion in the new epoch.
- partition_reset_epochs can associate captured history with witnessed resets.
  Startup and incomplete-reset evidence remain separate; partitioning neither
  proves completion nor excuses checking earlier failed jobs.
  Match epochs by witnessed activation and required outcome order, never by
  assuming the first list entry is the failed or recovered job.
""",
    "operation": """OPERATION ASSERTION REASONING
-----------------------------
- SOLVER-FIRST MODELLING AND STIMULUS: author the operation DAG yourself using
  explicit Z3 input symbols, connected stage expressions, legal-domain
  constraints and a named Boolean predicate for EACH numerical coverage bin.
  Do not wait for the tool to translate arbitrary Python automatically. Reuse a
  supported compiled DAG; otherwise use OperationSolverDAG from verifier_tool.
  classifier_profile=llm_extension does not exempt a bin from Z3 modelling.
  Keep the Architect contract frozen; this is its Verifier-owned solver model.
- Declare Z3_ASSESSMENT in generated reference source using the required
  operation/status/reason/evidence format supplied below. The deterministic
  checker requires this answer, but does not infer that its claim is true.
  Preserve and update it on every source repair, not just the initial response.
- Run model.generate(target, decode=..., replay=...) for directed targets. Z3
  supplies concrete operand values, decode reconstructs the logical input
  tensors/configuration, and independent golden replay confirms input legality
  and the SAME bin condition. Feed result.stimulus to the actual adapter/driver
  only for status=witness. Keep deterministic random inputs as additional tests.
  Use the exact same DAG predicates in the runtime classifier where applicable,
  after checking actual outputs against an independent golden on accepted inputs.
  Preserve solver status/inputs/replay diagnostics in ordinary helper/test
  records. Solver witnesses and pure self-checks are NOT runtime coverage hits.
- Compose outer trace/test watchdogs from the complete bounded scenario:
  initialization/preload, nested maximum waits, drain and observation tail.
  A finite inner wait does not fit inside an arbitrarily smaller outer budget.
  Keep these resource bounds separate from promised DUT latency; do not merely
  enlarge a timeout to excuse a demonstrated protocol or mathematical failure.
  public_trace_cycle_budget(phases={'setup': 20, 'transfer_waits': 80,
  'drain': 10}, tail_cycles=3) returns 114 including one priming cycle. Include
  repeated waits at their full worst-case multiplicity; this arithmetic helper
  cannot prove arbitrary Python timing. Optionally pass PublicTraceProgress to
  capture_public_port_trace and call progress.phase('preload') / phase('drain')
  inside the stimulus. handshakes={'input': ('exact_valid', 'exact_ready')} and
  reset_levels={'exact_reset': 1} enable reset-gated observed transfer/stall
  counts for captured public signals. Watchdog reports retain measured counts,
  caller-labelled phase and last snapshot. These diagnostics are not coverage
  hits or proof of DUT completion; no automatic timeout extension is performed.
- Respect symbolic sorts: z3.Int expressions do not support bitwise & or |.
  Use z3.And/Or for Boolean conditions; bit operations need explicit BitVec
  widths/conversions, or an equivalent bounded arithmetic predicate. A Python
  exception building the model is an implementation defect, not Z3 impossibility.
  For cocotb Tasks, retrieve the completed task value with task.result(), not
  task.result (the method itself). Prefer the value returned by await task.
- Keep symbolic predicates, concrete classifiers and self-check expectations
  consistent when conditions overlap. For mutually exclusive category codes,
  apply the same priority rules or explicitly exclude earlier categories in
  each target. For independent bins, keep their predicates independent. A legal
  witness for one condition need not exclude every other condition.
- If Z3 cannot represent a required part, identify that exact semantic gap,
  explain why, and record an alternative generator plus independent legality
  and predicate validation in a generated reference module's SOLVER_FALLBACKS
  list (use record_solver_fallback); summarize it in known_verification_gaps.
  Do not add schema fields or pass this record as a classifier parameter.
  A whole unfamiliar operation is not a justification;
  model its expressible stages/bins first. Native Z3 constructs outside the
  scalar formula compiler may still suffice. Missing contract semantics must
  remain a specification gap, not guessed arithmetic.
- UNSAT means no witness in the authored constraints, not an unsupported Z3
  feature. UNKNOWN/timeout is inconclusive, not UNSAT or a representation gap.
  Declare exact, overapproximation or search_subset scope with its justification.
  A subset search cannot prove global unreachability; SAT from a relaxation
  needs legal input decoding and independent concrete replay. Even an UNSAT
  proof is conditional on model/contract correspondence: report conflicts for
  review, never silently delete required bins or weaken their predicates.
- Form the reference from the operands and configuration actually accepted for
  the matched job. Use protocol/lifecycle association; planned operands or a prior
  output are not the current result.
  Check defined output values as well as required shape, order and framing.
- Preserve widths, signedness, stage order, rounding, conversion, overflow and
  approximation. Keep mathematical intermediates distinct from
  representation-converted values; port signedness does not define numerical format.
  Require specified lookup-table approximations and exceptional values.
  Never change format or widen tolerance after a mismatch.
- Require independent expected computation or specified relations, not just
  ranges, normalization, shape or reused DUT values. Compare contract-defined
  valid elements; inactive/don't-care elements are not ordinary results.
- Check the externally observable composition when intermediate stages are not
  exposed. Final-output agreement does not separately establish every hidden
  stage, and missing internal probes do not authorize inventing stage evidence.
- For memory-fed inputs, obey explicit address/data latency and validity windows.
  Missing completion/readback validity is a contract gap; never invent handshakes
  or internal observations.
  Fresh simulator initialization is not hardware reset. Isolate source controls
  when reset does not clear state, and never claim that isolation proves restart.
""",
}


def render_assertion_reasoning_guidance(*, domain: str | None = None) -> str:
    """Render common plus scoped guidance, identically for either retrieval arm."""
    if domain is not None and (
        not isinstance(domain, str) or domain not in DOMAIN_ASSERTION_GUIDANCE
    ):
        raise ValueError(f"Unknown assertion-guidance domain: {domain!r}")
    domains = tuple(DOMAIN_ASSERTION_GUIDANCE) if domain is None else (domain,)
    return "\n\n".join([
        COMMON_ASSERTION_GUIDANCE.strip(),
        *(DOMAIN_ASSERTION_GUIDANCE[name].strip() for name in domains),
    ])
