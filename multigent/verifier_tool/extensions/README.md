# Verifier-authored feature extensions

An extension fills a capability that the tool cannot provide for a particular
contract. The Architect supplies a [request](extension_request.schema.json)
with the required semantics and observations. The Verifier returns a
[bundle](extension_bundle.schema.json) with executable sources, checks, and
coverage. Start with the [current flow](#current-flow) to see the handoff and
ownership boundaries.

## Structure-aware RAG

Unsupported features receive same-domain analogues retrieved from the checked-in
normalized protocol, lifecycle, and operation feature catalogs. Exact ID/tag matching
still runs first. Retrieval ranks only the residual extension by scope, temporal
behavior, evidence terminology, and reusable implementation shape. Retrieved
entries are advisory and cannot change the frozen contract or earn coverage credit.
See [`retrieval/README.md`](retrieval/README.md).

Independent of retrieval, [`scaffolds.py`](scaffolds.py) provides a default
execution assembly pattern and a syntax-valid operation writing skeleton in
initial-generation, source-repair and review-patch prompts. ON and OFF receive
identical patterns, even when no relevant analogue exists. The operation
example separates the independent reference, observed-result assertion,
measured-bin classifier and real stimulus. Its missing implementations raise;
it is neither a new primitive nor a substitute for an executable numerical or
public-validity contract. Do not fill retrieval slots with unrelated mathematics
just to provide formatting: the non-retrieved scaffold serves that purpose.

Retrieval defaults to ON and can be disabled independently of domain-by-domain
generation. See [`../GENERATION_MODES.md`](../GENERATION_MODES.md) for switches,
budget accounting and the distinction between a valid fragment and final readiness.

The full generated monitor block is checked for exact integrity before it is
separated from authored source. Authored tests are then checked independently
for the public `@contract_coverage()` decorator, its order, and a positive finite
literal timeout, including when an automatic campaign supports all built-ins.
Only the first module containing the validated automatic campaign may be an
otherwise test-free carrier; other modules still need real instrumented tests.
Private tool decorators, modified generated blocks, decorator shadowing, manual
monitor starts, and direct monitored-clock writes are not exemptions.

Executable reuse is resolved separately by the checked-in
[`components/`](../components/README.md) registry. The extension worklist names
the compatible driver, adapter, monitor, golden, or solver entrypoints that must
be called, the capabilities they cover, and the residual behavior that remains
Verifier-authored. This makes partial reuse explicit instead of regenerating a
whole testbench or accepting a YAML-only reuse claim.

This folder is the contract-local authoring boundary for behavior absent from the
closed Protocol, Lifecycle, or Operation pools. It does **not** implement mutation
testing, qualification, pool promotion, or automatic promotion.

Not every unfamiliar spelling needs an extension. Use a built-in pool entry when
the semantics already match. For a known integer-GEMM pipeline with a new scalar
post-operation, declare an arithmetic `kind: llm_defined` DAG stage and let the
Contract Reviewer attempt solver compilation. A successful compilation keeps the
tool-owned golden path; a failed formula is revised by the Architect. Create a
`verification_extensions[]` request only when the Architect explicitly declares
that the behavior is not solver-representable. This decision order keeps the
LLM-authored surface as small as possible.

The Architect declares only an `architecture_contract.verification_extensions[]`
request: stable identity, owning domain, exact target, parameters, observable
semantics, and why existing pools cannot express it. The Verifier answers each
request with exactly one `feature_extensions[]` bundle containing three sibling
branches: assertion, coverage, and stimulus.

Extension coverage is part of the normal verification closure. After bundle
validation, `extensions.coverage.build_extension_coverage_plan(...)` converts
every declared bin into the required obligation `extension.<request_id>` with a
minimum hit count of one. The generated classifier must pass the exact observed
bin names to
`_contract_record_extension_coverage("<request_id>", hits)`. The trusted runtime
rejects undeclared names and samples accepted names into the same
`cocotb-coverage` model and required denominator as protocol, lifecycle, and
operation coverage. Merely asserting a local Python return value no longer earns
extension coverage credit.

The reachable classifier may be factored into a generated `reference/*.py`
module and called through a thin `tests/*.py` wrapper. Structural review follows
that cross-file call graph when checking exact declared bin names, so reusable
reference semantics do not need duplicated string literals in the cocotb file.
The reachable test must still assert real trigger/activity evidence and record
the returned hits into the shared required denominator; helper separation does
not relax the anti-vacuity rules.

`extension_request.schema.json` and `extension_bundle.schema.json` are the stable
formats. `examples.yaml` renders existing built-in protocol/lifecycle/operation
features in the same conceptual shape so the Verifier can copy a proven pattern
instead of inventing an entire TB. `authoring.py` composes these schemas into the
Architect and Verifier API schemas, validates exact request/bundle correspondence,
confirms any named Verifier Python symbol really exists in the generated
artifact, and rejects symbols that are not reachable from a generated test
entry point. Protocol-group targets are resolved through the same compiled
standard-protocol metadata used by the drivers, so a group declared through
canonical `protocol_group=...` channel metadata is a valid exact target even
when it is not duplicated as a literal top-level channel key.

The canonical bundle keeps `bindings`, branch `parameters`, bin `predicate`, and
scenario `parameters` as normal JSON objects. At the OpenAI strict-structured
output boundary only, those dynamic-key objects travel as JSON strings because
the provider schema requires statically named object properties. The Verifier
decodes them immediately, validates the ordinary canonical bundle schema, and
persists only the canonical object form. This transport detail never appears in
the saved extension manifest.

Plural local vocabulary is declared once under
`architecture_contract.verification_vocabulary`, rather than copying one role or
semantic definition into every request. It may contain local signal roles,
semantic classes, and tags. Tags come from the central
[`../pool/tag_pool/`](../pool/tag_pool/README.md) registry whenever an existing
meaning applies; genuinely new tags must declare their domain, scope, and
observable meaning. The old per-request `contract_vocabulary` form remains
readable for frozen-contract compatibility.

Before the Verifier authors new code,
`contract_review.resolve_extension_reuse(...)` resolves applicable built-in
features and helper names from the exact target and its tags/roles/classes/profile.
The generated worklist therefore tells the Verifier which siblings are immutable
and leaves only the residual unsupported feature for LLM implementation. With an
interface contract supplied, bundle validation requires those resolved feature
IDs in `reuse.based_on_features`; the persisted extension manifest includes the
same tool-owned resolution.

Incomplete static semantic proofs are nonblocking advisories. This includes
call-graph and observation-provenance recognition, exact per-wrapper scenario execution,
named-bin assertions, temporal-witness proof and public-output-read recognition.
The following describes authoring guidance, not mandatory static proof. Missing
runtime hits are stimulus feedback; they do not by themselves invalidate a
meaningful reachable predicate. Hard checks retain schema/source/ABI errors,
tautologies and provably constant implementations. Semantic quality requires
independent review and legal positive/near-miss predicate self-checks; structural
or execution PASS alone does not establish it.

The authoring validator also applies an anti-placeholder gate to
`verifier_python` and `protocol_driver` implementations. A custom assertion must
contain an observable decision, a coverage sampler must return data-dependent
evidence, and stimulus must drive executable work. The `require_runtime_evidence`
checks report incomplete dataflow, call-graph, parameter and temporal proofs as
advisories. Direct literal stubs, known tautologies and concrete schema/ABI errors
remain blocking; unknown helper/callback behavior requires execution and semantic
review rather than a presumption of fabricated evidence. Temporal requests should consume a
simulator-derived cycle trace/counter or implement a stateful monitor; reading one
instantaneous snapshot is insufficient. Coverage code must classify the exact bin
names declared in the bundle. Do not require a runtime bin hit with an assertion;
record only hits supported by evidence, including an empty set. Temporal
stimulus must use its declared cycle/window parameter to shape a schedule; assigning a
parameter to `_` is an advisory. Unexecuted scenarios are stimulus gaps, not
proof that predicates or correctness assertions are invalid. A temporal DUT monitor should start concurrently before the
stimulus, and an output-channel extension must start a code-owned campaign/driver (or
drive the required non-target inputs) so the DUT can produce the observed VALID. A
standalone cocotb extension test must start every independently driven Clock it uses
(directly or through a reachable helper), and temporal bin credit requires
actual trigger/nonzero-event evidence before awarding a hit; idle traces earn no
positive hit and do not automatically fail the DUT's correctness assertions.
Driver delegation may be either a direct `await driver(...)` or the normal concurrent
cocotb form `task = cocotb.start_soon(driver(...)); await task`; a scheduled passive
trigger alone is not stimulus. When an assigned reusable background driver remains
alive across multiple checked scenarios, its declared transport directions remain
eligible evidence only between its scheduling line and an explicit `kill`, `cancel`,
or await boundary. This prevents both losing real responder activity at the second
record and crediting traffic after the task has ended. Checker enforcement may unpack a returned decision and
assert that decision. Predicate self-checks may use a literal positive/near-miss
table; pure self-check witnesses must never be credited as DUT coverage.
`capture_protocol_event_trace(...)` is the one intentional coroutine-delegation
boundary: pass its stimulus coroutine unawaited so the helper can start observation
before it awaits the stimulus. The structural validator recognizes that exact awaited
capture call without treating the stimulus as dropped work. It also validates reusable
trace access in ordinary loops and comprehensions across both `tests/*.py` and called
`reference/*.py` support code. Transaction records expose `event` and `signals`; cycle
records expose `events` and `signals`. Invented top-level fields such as `kind`, a DUT
signal name, or a derived payload field are rejected before simulation. Transaction
`event` has the closed code-owned vocabulary `accepted`, `success`, `error`,
`completed`, and `cancelled`; compound aliases such as `request_accepted` or
`response_success` are not emitted and are rejected statically. Because capture ends
after its observer's final Cocotb `ReadOnly` sample, a caller must await a writable
scheduling boundary (for example `FallingEdge(clock)` or `Timer(...)`) before directly
assigning another DUT input.
For a multi-clock interface, one source-clock trace is not evidence for events
in another clock domain. The component worklist therefore exposes every exact
contract-local profile/transaction binding selected for the extension, including
DUT-output transactions. Generated verification must start a separate capture
on each declared clock and may correlate the traces only afterward. If a
DUT-output transaction completes through testbench-owned ACK/ERR-style inputs,
the reachable stimulus must also contain a responder that can assert at least
one of those completion inputs; initializing all of them to zero is rejected as
a guaranteed timeout.
Decorator names must be imported before decorated tests are defined. This catches `return None`, constant coverage,
vacuous self-tests, generic `sampled=True` markers, and Timer-only bundles before persistence.
It is not a correctness proof: actual simulation, observed evidence, and negative
controls remain necessary.

The generated authoring prompt also gives the Verifier a mechanical pre-return
checklist for the most common integration failures: bind every required observation
by exact name, use three distinct executable branch functions, declare only parameters
that the corresponding function consumes, execute every scenario exactly, and
consume/assert runtime results from one reachable cocotb test. This is general
extension guidance; it contains no benchmark-specific feature names or signal maps.
Exact scenario parameters may be written inline or assigned once to a literal
local variable, including inside a `try` block, before the reachable stimulus
call. The validator resolves that safe local constant form but still rejects
dynamic, ambiguous, or branch-dependent substitutions.
Source repair must preserve the single non-empty literal
`STIMULUS_COVERAGE_INTENTS` list when an unrelated extension branch changes; mapping,
empty, and omitted forms are rejected with the canonical list shape in feedback.
For assertion wrappers, that checklist recommends a direct `assert` plus a `True`
return that the cocotb entry point also asserts. A mapping such as
`{"passed": ok}` is evidence data, not enforcement. Coverage has the analogous rule:
the entry point records exact declared bins only when their predicates match the
evidence. Missing triggers earn no hit and are not automatically assertion failures.

When `capture_protocol_event_trace` supplies extension evidence, pass the stimulus
coroutine itself; do not await the stimulus inside that argument. The capture helper
starts its observer first and awaits the coroutine internally. Its stable trace schema
is also code-owned: transaction records expose `event`, `signals`, `cycle`, and
outstanding counts, while cycle records expose `events`, `signals`, and `cycle`.
Signal values are nested under `record["signals"]`; generated extensions may not
invent top-level `kind` or signal fields. The structural validator follows direct
dictionary access, comprehensions, and small accessor helpers such as
`_get(record, key)`, including Verifier-owned reference files. When a frozen
interface contract is available, nested `record["signals"]` access is also limited
to actual captured DUT signal names; semantic correlation state must be derived
from the canonical event/cycle timeline rather than inserted as virtual signals.
Local repair removes pipeline-owned audit
syntax but restores the exact prior `STIMULUS_COVERAGE_INTENTS` mapping so an
unrelated source correction cannot silently erase semantic coverage intent.

The three residual branches cannot be satisfied by merely naming an
`existing_primitive`. Built-in helpers may be reused inside generated code, but
the new behavior still needs a reachable `verifier_python` assertion and coverage
wrapper plus a reachable `verifier_python` or `protocol_driver` stimulus wrapper.
No runtime dispatcher currently turns an inert helper name in the manifest into
an executable extension; forbidding that form prevents false readiness.

Bundles remain Verifier-owned artifacts under `workspace/verification`; they do
not modify `verifier_tool`, its catalogs, or any pool. Their format intentionally
contains the information a future qualification/promotion stage would need, but
that stage is outside the current scope.

## Current flow

1. Architect uses every supported pool entry normally.
2. Only a missing behavior becomes one `verification_extensions[]` request. A
   request freezes its domain, exact target, structured observable semantics,
   parameters, required observations, and related built-in examples.
3. Verifier receives a request-specific worklist. It must preserve all supported
   sibling features and return exactly one matching `feature_extensions[]` bundle.
4. The bundle separates assertion, measured coverage, and real stimulus. New code
   is written only in Verifier-owned `reference/*.py` or `tests/*.py`; a bundle
   names each exact module-level symbol, and deterministic validation confirms the
   symbol exists and is wired into the generated test call path. The path must
   pass simulator-derived observations, enforce the assertion result, consume
   the coverage result through `_contract_record_extension_coverage`, and execute
   stimulus with a real effect.
5. The runtime persists `feature_extensions.yaml` and
   `feature_extension_manifest.yaml`. The latter keeps the immutable Architect
   request beside the Verifier implementation for later review.

For a lifecycle policy missing from the closed pool, only that policy field uses
`{extension_request: <id>}`. The lifecycle Feature Plan removes checkers,
coverage bins, and scenarios that depend on that field while preserving unaffected
ones. For example, a new three-cycle error indication does not replace the known
AXI driver, GEMM golden model, busy checker, or completion checker.
Validation checks this ownership link in both directions: a policy sentinel must
name a matching request, and every lifecycle request that claims a
`replaces_contract_paths` policy field must be referenced by that exact field.
An additive lifecycle extension may omit replacement paths and leaves all
built-in lifecycle behavior enabled.
For a `reset_behavior` extension, the runtime also preserves that operation's
in-flight state across the reset sample rather than silently applying the
built-in `abort_inflight` transition. This keeps field-level delegation true at
runtime, not only in the generated plan.

Unsupported operation arithmetic and object serialization may carry the same
kind of exact ownership edge without turning the whole operation into an
unstructured fallback:

- `operations[].arithmetic.extension_request` is valid only with
  `classifier_profile: llm_extension` and must name an operation-domain request
  targeting that exact operation.
- `data_objects[].serialization.extension_request` is valid only with
  `kind: llm_extension` and must name an operation-domain request targeting
  that exact data object.

The fields are optional only for compatibility with older coarse
`llm_extension` contracts. New contracts should include them, because they make
the unsupported fragment mechanically traceable while known protocol,
lifecycle, family, and sibling-operation plans remain independently usable.

## Reusable runtime evidence bridge

`public_trace_cycle_budget(phases={...}, tail_cycles=3)` sums caller-declared
setup, repeated transfer/wait, drain and tail bounds plus a priming cycle. It is
a test-resource budget, not a DUT latency promise or proof of coroutine timing.
`capture_public_port_trace(..., progress=PublicTraceProgress(...))` optionally
records caller-labelled phases (`progress.phase('preload')`), observed cycles,
last public snapshot, and reset-gated transfer/stall counts for explicit
`handshakes={'input': ('valid_name', 'ready_name')}` and
`reset_levels={'reset_name': 1}`. All named signals must be captured public
ports. Progress is included in returned evidence and watchdog exceptions;
signal changes, phase labels and counts do not themselves establish coverage or
job completion. Timeout limits are never increased automatically.

`capture_public_port_trace` observes a single rising-edge clock domain before,
during and after an unstarted stimulus coroutine. It returns flat public-port
snapshots, without fabricating trigger/transaction fields. It has a finite
cycle budget, propagates failures, and cancels its observer/worker on failure.
The caller must still start a Clock, reset the DUT and set a cocotb test timeout.
Multi-clock relations retain their compiled multi-binding recorder.

`execute_checked_ready_valid_job` activates one supported serialized operation,
uses the existing canonical golden/field packing, waits for observed completion
after output retirement, and records the job only then. It supports bounded
first-input-before-command or output-stall schedules. It does not implement an
unknown temporal assertion or classifier. Exact unshadowed imports of this
tested composite may satisfy its source/sink/accepted-command dependencies;
generated code cannot invent a delegation through its own manifest or wrapper.

Both helpers and their mechanical usage guide are available with RAG ON and OFF.
Optional catalog references may retrieve them, but exact schemas, evidence
requirements, trigger checks and legal required bins remain unchanged. No test
fixture or previous model response is indexed. Ordinary mutable traces not
recognized by static provenance analysis remain unqualified; the bridge offers
a checked observation path instead of bypassing that guard.

## Solver-first operation authoring

The Verifier LLM writes the frozen operation's solver representation, including
legal scalar input bindings, connected native Z3 stage expressions and the
exact Boolean predicate of every numerical bin. The tool does not infer a DAG
from arbitrary generated Python. `classifier_profile: llm_extension` is not an
operation-wide exemption from solving. Reuse supported compiled models first;
otherwise import `OperationSolverDAG` from `multigent.verifier_tool`.

`model.generate(target, decode=..., replay=...)` executes Z3, extracts input
values, reconstructs logical input objects and requires an independent concrete
legality/target check before returning `status="witness"` and `result.stimulus`.
Use that stimulus with the actual adapter/driver. Keep deterministic random
inputs too. `model.classify(accepted_values)` uses the same exact predicates
after independent DUT-output checking; pure solver witnesses never award DUT
coverage. The caller still owns public transfer capture, job association,
cardinality and normal coverage recording. The helper is not an automatically
installed pipeline monitor or proof that the LLM obeyed these authoring rules.

RAG operation prompts contain executable reduction/conversion authoring examples,
including for novel baseline operations with no extension request. They are
deduplicated across the design (at most two). Common prompts expose the API in
either retrieval setting. The examples are not qualified DUT oracles and must
be adapted to the actual frozen arithmetic and legal constraints.

Fallback is per affected bin/stage and requires the precise unrepresentable
semantics, reason and alternative validation using `record_solver_fallback` in a
generated reference module's `SOLVER_FALLBACKS` list. Summarize the limitation in
the existing `known_verification_gaps` field; this is not a new schema field or
a coverage-function parameter. An unreviewed
explanation is not evidence that Z3 modelling is impossible. Solver timeout or
UNKNOWN remains inconclusive, not a representation gap or UNSAT. UNSAT on a
subset search cannot prove global unreachability. SAT from a relaxation needs a
legal concrete witness; its predicates cannot classify real runtime coverage.
Exact/overapproximate UNSAT is conditional on reviewed model correspondence,
not permission to delete bins or weaken the contract. Missing specifications
remain explicit gaps. No new paid LLM evaluation has been performed merely by
adding these APIs/examples.

### Required Z3 assessment answer

For LLM-owned numerical operations, initial generation and both source-repair
paths must include a module-level literal `Z3_ASSESSMENT` in a generated
`reference/*.py` file. No API response-schema field is added:

```python
Z3_ASSESSMENT = {
    "exact_operation_name": {
        "status": "implemented",
        "reason": "Why the required arithmetic/targets are representable",
        "evidence": "Actual model/stimulus file and functions, plus available solve/replay evidence",
    }
}
```

Allowed statuses are `implemented`, `partial`, `unsupported`, and `blocked`.
Partial/unsupported entries identify the affected stages/targets and the exact
limitation; blocked entries distinguish missing contract facts or inconclusive
solving from mathematical impossibility. Include attempts/results and alternative
validation in reason/evidence. UNSAT is not an encoding limitation, and timeout
is not proof of impossibility.

The deterministic gate checks presence, literal structure, exact operation names,
allowed status and nonempty reason/evidence. Missing/malformed reports receive
ordinary repair feedback to implement Z3 or explain the specific impediment with
evidence. This is intentionally a lightweight declaration check, not another
heuristic proof of arbitrary Python semantics. Nonempty evidence may still be
wrong and must be reviewed; a self-declared implementation is not execution proof.
Accepted declarations are saved to `verification/z3_assessment.json` with
`implementation_verified=false` and `feasibility_verified=false`. They do not
award coverage, waive bins, or establish semantic-quality PASS. Protocol/lifecycle
fragments, disabled operation scope and already tool-owned numerical models do
not require a solver report.

### Import and observation-connection authoring

Initial generation, complete-source repair and local-patch prompts include the
public helper imports and a custom sampling-connection example. Use only the
helpers needed by the implementation; no universal import list is mandatory.
The source preflight checks demonstrably missing `multigent.verifier_tool`
modules/exports without executing candidate code, and suggests a known public
import where available. It does not inspect third-party/generated-local imports
or turn optional import fallbacks/type-only imports into errors.

Novel operation points still need `OPERATION_SAMPLING_BINDINGS` as a literal
list of records with exact operation/point IDs. A custom observer is named by a
string, not stored as a Python function object. Existing extraction errors now
include this ABI's repair example. Code-owned points remain exempt. These
changes improve diagnostics; they neither add coverage obligations nor infer
arithmetic from names.

`OperationSolverDAG` validates expression nodes once across all roots, including
shared branches. It preserves undeclared-symbol, uninterpreted-function and
quantifier rejection without repeatedly expanding a shared DAG into a tree.

### Contract-local logical I/O and checked-job comparison

For a declared `serialization.kind=llm_extension` on a ready/valid object, the
test module may register `OPERATION_IO_DECODERS` as a list of records containing
the exact `operation`, `data_object` and string `decoder` name. The named
synchronous function has signature `(events, binding, dimensions)`. It receives
immutable copies of captured public transfers and contract metadata, never the
planned stimulus, expected result, DUT handle or tracker. It returns exactly
`{"values": <logical integer values>, "consumed_events": len(events)}`.

Register every affected input and output in the owning test module; importing
the function from a reference helper is supported. Values are checked against
the declared integer type. The runtime compares logical inputs with actual
decoded accepted inputs and observed outputs with actual decoded accepted
outputs exactly. Shape/cardinality and extra traffic are not covered by numeric
tolerance. All events must be accounted for. Missing decoders still fail with
an explicit repair diagnostic; no layout is guessed and no planned-value fallback
is allowed. Decoder semantics and its consumption claim remain LLM-owned and
require independent review; this ABI is not proof that arbitrary custom code is
correct. Native-memory/public-trace transports use the separate executable
`VERIFIER_COMPONENTS` / `OPERATION_IO_ADAPTERS` observation-adapter path described
in `../components/README.md`; they do not require invented ready/valid channels.
Other custom drivers/adapters reuse existing components through the same local
registry. Existing memory job drivers accept preloaded adapter instances, so
changing encoding need not replace the wire driver. Pipeline monitors and the
central comparison/ledger remain installed.

The central check uses the frozen raw-LSB policy on logical numeric outputs,
defaulting to exact comparison. Functional checked records contain inputs only
in `stimulus` and outputs only in `expected`/`observed`; status/framing assertions
remain separate. Novel arithmetic is not accidentally dispatched to a catalog
golden evaluator. Catalog arithmetic keeps its independent recomputation.

Verification-plan findings outside the source/coverage-leaf patch ABI now route
to one ordinary full-artifact generation request, within the same external
budget. They do not permit editing a fictional JSON file or silently deleting
unemitted tests. The ordinary per-process exception, structured failure evidence
and bounded stdout/stderr are retained when cold-run results are aggregated.

## Explicit non-goals

There is no catalog mutation, mutant generation, qualification gate, promotion,
or automatic promotion in this package. `promotion: not_implemented` in the saved
manifest is deliberate. A future stage can consume the stable manifest without
changing today's generation path.
