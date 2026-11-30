# Generated-TB Validation and Bounded Repair

Call `review_verifier_artifacts` on the candidate and frozen context before
simulation. Structured findings tell the Verifier which artifact or
obligation to repair. Use [Debugger feedback validation](debugger_feedback.py)
to ground a simulation-driven referral in actual evidence and approved sources.

This production package contains the deterministic validation gate applied to
every generated TB and the narrowly scoped metadata-repair primitives used by
that gate. Public callers use the `multigent.verifier_tool` facade; the concrete
implementations live in `tb_validation/validator.py` and
`tb_validation/repair.py`.

The validation and patch helpers operate on parsed mappings and source text.
The pipeline handles artifact persistence and simulator execution. Keep the
generated code and frozen obligations protected when applying a repair.

## Repair prompt views

Local-patch and complete-source repair prompts use the shared views in
`prompt_context.py`. They retain all Verifier-authored source, stimulus-intent
annotations and original line numbers. The generated monitor implementation is
replaced by blank lines, its actual helper signatures and bound constant names.
Full original files remain the local patch baseline and validation input.
Generated matches do not make an editable anchor ambiguous; protected-code edits
remain rejected.

If runtime evidence repeats the exact coverage feedback already supplied, the
prompt contains that payload once and a `coverage_feedback_ref`. Distinct failure
records, differing coverage data, predicates and solver evidence are retained.
Prompt projection never changes the stored candidate, executable monitor, frozen
contract, coverage denominator or measured hits.

## Static proof boundaries

API checks use `orchestration/source_origin.py` to resolve explicit imports,
aliases and lexical shadowing. A familiar function name alone does not prove
that a call uses a built-in API. Custom helpers, conflicting/rebound imports,
wildcard imports and unresolved dynamic bindings do not inherit its ABI.

Trace field and event checks follow values from known recorder calls, rather
than names such as `cycle_trace` or `transaction_trace`. Simple aliases, record
filters and unambiguous local helper calls can retain that origin. Unknown or
mixed producers, incomplete helper call graphs and visible record enrichment
defer closed-schema checks. Custom and built-in recorders can coexist in one
source file. Candidate code is never executed to resolve an origin.

Scheduling and intent patterns that cannot prove a defect become review notes
through `static_review.partition_static_findings`, including the supplemental
execution preflight. An opaque awaited helper may change simulator phase; it
does not prove a ReadOnly violation. A mutable observation container passed to
a collector is not automatically a constant stub.

Syntax/import errors, demonstrated built-in API misuse, definite ReadOnly writes
and proven constant stubs remain blockers. Runtime exceptions and assertions
still fail execution. Deferred checks and structural approval establish neither
assertion correctness nor meaningful, reachable coverage. Those require separate
semantic review; missing runtime hits alone do not prove a coverage defect.

## `validator.py` — deterministic TB validation

`review_verifier_artifacts(context, candidate, *, validator=None) -> dict` is
the pre-simulation gate. It returns a structured review that the workflow
can route to the Verifier:

```python
{
  "status": "APPROVED" | "VERIFIER_REPAIR_REQUIRED",
  "summary": "...",
  "findings": [ { "category": ..., "requirement": ..., "evidence": ..., "recommended_change": ... }, ... ],
}
```

Internally it: (1) `_validate_basic_shape` — candidate status must be
`VERIFICATION_READY` and its `reference_files`/`test_files` must be non-empty
with non-blank content; (2) calls a `validator` (by default
`_canonical_validator`, which lazily imports `multigent.agents.verifier.
VerifierAgent` and reuses its existing `_validate_context` +
`_validate_prepared_result` — this facade deliberately does not duplicate that
policy, it just gives it a stable, LLM-free entry point); (3) on any
`SyntaxError`/`TypeError`/`ValueError` from either step, converts the
exception into one or more structured `findings` via
`findings_from_validation_error`, instead of propagating the raw exception.

`findings_from_validation_error(error) -> list[dict]` deliberately preserves
the underlying validator's batching: the validator reports every defect it can
prove in one pass as one semicolon-joined string, and this function splits
that string back into independent findings using `_FINDING_BOUNDARY` — a
regex tuned to split only at known finding-start phrases (`"test source N"`,
`"Every _contract_"`, `"Stimulus intent"`, `"Missing "`, `"Unknown "`, `"Operation "`,
`"Coverage "`, …), not at arbitrary sentence punctuation, so one long
validator message becomes exactly one finding per real defect rather than
being shredded mid-sentence. `_finding_for(evidence)` then pattern-matches
known validator phrasings (`"no await since stimulus"`, `"identical literal
values"`, `"never reads passed keyword"`, `"cocotb time unit ... invalid"`,
`"may transfer a beat before replay"`) into specific `category` +
`recommended_change` pairs with concrete guidance, falling back to a generic
category inferred from keywords (`MISSING_STIMULUS`, `INVALID_STIMULUS_MAPPING`,
`MISSING_ASSERTION`, `COVERAGE_DEFINITION`, `INVALID_ASSERTION`) for anything
unrecognized. If you add a new deterministic validation error message
elsewhere in `verifier_tool` and want it to produce sharp remediation
guidance instead of the generic fallback, add a matching clause here.

`findings_from_coverage(coverage) -> list[dict]` is the other finding
producer, used when the candidate passed structural review but a full
regression's coverage report shows unmet obligations: groups `missing_bins`
by their obligation prefix (bin id minus its final `.segment`) into one
`MISSING_STIMULUS` finding per obligation rather than one per bin (bounded
patch schema, one conceptual defect per finding), reports a report-loading
failure as its own `COVERAGE_DEFINITION` finding, reports every
`assertion_failures` entry as its own `INVALID_ASSERTION` finding, and falls
back to one generic "coverage must be exactly 100 percent" finding if nothing
else could be extracted.

Three more exports exist for coverage-obligation bookkeeping rather than
top-level review:

- `coverage_obligation_mapping_diff(artifact_obligations, source_obligations)`
  — pure set difference in both directions; used to prove a JSON-declared
  obligation list and a Python-source `COVERAGE_OBLIGATIONS` literal actually
  agree.
- `extract_literal_coverage_obligations(filename, content) -> set[str]` —
  parses `content` with `ast` (never `exec`/`eval`s it) to find exactly one
  module-level `COVERAGE_OBLIGATIONS = {...}` assignment and
  `ast.literal_eval`s only that one node; raises if there isn't exactly one,
  if it isn't a literal, if it isn't a collection of strings, or if it has
  duplicates.
- `synchronize_test_coverage_metadata(candidate) -> dict` — for a
  `VERIFICATION_READY` candidate, rebuilds each test file's JSON-side
  `coverage_obligations` field by re-extracting the literal from that same
  file's `content`. The docstring is explicit about why this is safe: the JSON
  field is a *derived copy* of the inert Python literal, not an independent
  semantic input, so recomputing it can only fix staleness (e.g. after a local
  source patch), never invent or hide a real obligation — the canonical
  validator still separately compares the source's claims against the frozen
  coverage plan.

## `repair.py` — bounded local metadata repairs

This module implements **one** patch primitive,
`apply_operation_coverage_metadata_edits(operation_coverage, edits) -> None`
(mutates its first argument in place, after building the result on a private
deep copy so a batch either fully succeeds or leaves the input untouched) —
plus the supporting `finding_scope(review)` helper and two exception types.
It exists in `verifier_tool` rather than an LLM-reviewer module specifically
so that "what counts as a safe local edit" is defined exactly once and reused
by semantic validation, coverage-closure patches, and runtime-testbench-failure
patches alike, per its module docstring.

- `finding_scope(review) -> (findings, already_addressed, still_required)` —
  reads `review["findings"]` and `review["already_addressed_findings"]`
  (indices), raising `AgentRuntimeError` if any "already addressed" index is
  out of range, and returns the three sets a caller needs to decide what a
  patch still has to fix.
- `apply_operation_coverage_metadata_edits(operation_coverage, edits)` accepts
  a list of `{"path": "/operation_coverage/...", "op": "add"|"replace"|"remove",
  "value_json": "..."}` edits and enforces, per edit:
  - `path` must start with `/operation_coverage/` and resolve to at least four
    segments deep (an operation → a coverpoint/bin list → a selector → a leaf
    — you cannot patch a whole coverpoint or a whole `operation_coverage`
    entry at once).
  - List traversal uses **selector syntax**, never a numeric index:
    `operation_name=<value>` to pick an operation, `id=<value>` to pick a
    coverpoint, `name=<value>` to pick a bin (`_SELECTORS`). Numeric indices
    are only accepted for a genuinely positional scalar list leaf.
  - A path may be edited at most once per batch — except a repeated `.../-`
    append, which is allowed (multiple new bins/coverpoints in one batch).
  - The leaf segment may never be an identity field
    (`operation_name`/`family`/`id`/`name` —
    `_IDENTITY_FIELDS`): a coverpoint or bin's name/id is permanently frozen
    once created, even to "fix" its meaning — the error message explicitly
    tells the caller to instead edit the sibling `predicate`/`intent` field
    under the same unchanged name.
    Verifier-authored `source` and `concept` classifications may be corrected;
    the rebuilt artifact must still satisfy the frozen contract validator.
  - `remove` may only delete one whole `coverpoints`/`bins` list *entry* by
    its selector (never a field beneath one), and is refused if it would leave
    that list empty (a coverpoint always needs ≥1 bin; an operation always
    needs ≥1 coverpoint) unless a replacement was already added earlier in the
    same or an earlier batch.
  - `add .../-` on a `coverpoints`/`bins` list requires the appended object's
    identity field to be **new** — appending a second bin with an
    already-used `name` is rejected (use `replace` on the existing one's
    non-identity fields instead).
  - `replace` may only target an existing scalar leaf (never a `dict`/`list`
    on either side), and is rejected as a no-op if the new value equals the
    old one.

## Who calls this package

- `review_verifier_artifacts` is the pre-simulation gate every generated
  Verifier candidate passes through; see the top-level
  [`../README.md`](../README.md) and
  [`../VERIFIER_INTEGRATION.md`](../VERIFIER_INTEGRATION.md) for the checks it
  runs and what a Verifier-side generator must satisfy
  (`multigent/orchestration/verifier_review_node.py` imports
  `review_verifier_artifacts` directly from the facade).
- `apply_operation_coverage_metadata_edits` is called wherever a Verifier
  local-revision patch touches `operation_coverage` — the same bounded-edit
  discipline the top-level README's "Verifier may change its executable
  coverpoint definitions without returning a new complete coverage catalog"
  sentence refers to.
