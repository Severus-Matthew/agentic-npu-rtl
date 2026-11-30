# Extension retrieval

Retrieval provides optional implementation guidance for the Verifier. Exact
component reuse comes from the [component resolver](../../components/README.md).
Initial authoring searches for analogous behavior. Repair searches the current
diagnostic and available testbench source for applicable API guidance and
symptom-specific repair rules.

## Executable usage support and repair search

`usage.py` selects small examples from the explicit `examples/` allowlist:

- Ready/valid stall: concurrent driver and sink, pre-accepting-edge public
  capture, the existing stall checker, and bins from completed observed lengths.
- Reset/job completion: observed reset epochs, accepted inputs, output retirement
  and a later one-cycle completion pulse. The active-high synchronous reset and
  single-job assumptions must be rebound; this is not an abort/CDC example.
- Signed reduction: connected Z3 expressions and input extraction, independent
  Python golden/prefix trace, actual accepted raw-word decoding, output equality,
  and the same predicate checked against accepted inputs. SAT is not a DUT hit.
- AXI4 read ID ordering: bounded reads through the existing protocol responder,
  accepted AR and R evidence, and per-ID payload, response and LAST checks.
  The fixture reorders responses across IDs and preserves order within each ID.

These are **usage examples, not historical error resolutions**. Each material
states what it helps implement, its limitations, required contract rebinding and
remaining LLM extension work. Arithmetic, transport, reset/job boundaries,
layout/packing and numerical conversion rules never come from the example when
they differ from the frozen contract. Example functions are not automatically
owned components; retain applicable public API calls while adapting owned code.

Use the example only where its observation and transport requirements
match the contract. The inspected API card supplies its call signature and
result shape.

Search uses positive requested semantics, observation/transport constraints and
exact imported API identities. Explicit forbidden behavior does not become a
search topic. A phase, CDC or abort request does not receive a generic reset
example just to fill a quota. There are currently no complete tested patterns
for those three behaviors, AXI4 write ordering, arbitrary MMIO sequences, memory
packing layouts or nonlinear arithmetic. The read example covers aligned 32-bit
INCR bursts. Other geometry, W/B handling and data mapping depend on the contract.

Both local-patch and full-source repair prompts run a fresh support query using
the current deterministic/runtime diagnostic, failed functions, resolved calls
and arguments, and missing-bin predicates. When a runtime record has no
owned traceback frame, its failed test names can narrow the inspected APIs.
Initial analogues and advisory
component references are not blindly repeated in repair worklists. Exact required
component reuse and its normative call contracts remain. Custom helpers or
shadowed imports do not inherit a familiar built-in API's signature or schema;
matching an error message does not establish a common root cause.

## Rule files

Add one YAML file for each rule. The runtime loads both catalogs directly:

- [`repair_patterns/`](repair_patterns/) contains diagnostic-to-repair rules.
  The filename supplies the ID. A file declares an API, `source_match`,
  `detail_pattern`, `source_designs`, and the technical card fields
  `symptom`, `applies_when`, `confirm`, `repair`, and `limit`.
  Runtime rules require an exception type and a full message match.
  Use `call` to verify a resolved imported call, `numeric_result` for direct
  numeric consumption of its result, or `attribute` for a specific trailing
  attribute path such as `value.integer`. Numeric result patterns need a
  named `operator` capture. Attribute rules declare `attribute_path`.
  Use `runtime_diagnostic` for a complete typed exception that identifies a
  specific failure without source inference. Use `validation` for a stable
  diagnostic from the active validator or patch review. Validation-only rules
  have no exception type and search tool findings, excluding resolved entries.
  A `runtime_diagnostic` rule can require `evidence_kind` to match the kind of a
  structured timing diagnostic on the same failure record.
  If the same cause has both a typed runtime diagnostic and a static spelling,
  set `validation_pattern` on its `runtime_diagnostic` file. Both paths return
  one rule.
  See the
  [completion report rule](repair_patterns/completion_report_numeric_operand.yaml)
  and [Z3 modulo rule](repair_patterns/z3_missing_mod.yaml).
- [`checker_lessons/`](checker_lessons/) contains independent checking and
  stimulus rules. A file declares its domain, query, applicability, check,
  stimulus, and limit. Set `id` to `check.<filename stem>`.

Both repair prompts use the same selector. Source-dependent rules resolve imports
and matching locations from the draft AST. Missing locations, ambiguous
expressions, and shadowing leave normal API guidance available.
During runtime repair, a timing advisory can also apply when recomputed on the
current draft at the exact failed read in an owned test frame. Timing
advisories remain outside artifact acceptance.

Benchmark-derived material requires an independent reproduction, a passing
correction and a similar symptom with a different cause. Record every source
design/top/module alias in `source_designs` so the pattern is excluded for that
DUT. The renderer sends only the technical card. Keep raw inputs, logs,
review notes, and validation receipts in the ignored `verifier_dev` tree.
Runtime retrieval loads its rules from this package.

Material bodies and shared Python sources are sent once, with per-request links.
Prompt worklists likewise deduplicate advisory descriptions/API contracts while
retaining each request's exact runtime bindings and compatibility information.
This is a prompt view only; source artifacts and frozen requirements are intact.

With retrieval disabled, shared APIs, authoring rules, component reuse,
validators and runtime feedback still apply.

---

This directory implements deterministic, structure-aware retrieval-augmented
generation for unsupported verification features. The corpus is built from the
normalized protocol, lifecycle, and operation feature catalogs. Retrieval
never changes the frozen contract and never promotes a candidate into a pool.

Catalog defaults and derived features are retained, including sampler/strategy
IDs and lifecycle obligation templates. Descriptive lifecycle policy choices
remain contract vocabulary, not implementation-shape search results. Shared
obligation text and schema keys do not contribute similarity evidence.

Advisory ranking excludes contract/preservation boilerplate and gives primary
behavior terms inverse-document-frequency weight. Mathematical search preserves
the full oracle/classifier templates in the payload but does not score their
identical default implementation names, or confuse active masks with active jobs
through coarse temporal buckets. Operation-scoped lifecycle templates require an
operation contract; they are not binding references for a pure interface FSM.
Component references with no covered capability also need informative term
overlap. These are search-only rules: deterministic compatibility, automatic
reuse, residual obligations and qualification are unchanged. Retrieval remains
an analogy, not evidence that a feature is implemented or a numeric model fits.

Mathematical retrieval does not use representation adjectives (such as fixed
point or sparse) alone as behavioral evidence. When a directly named concept
exists it takes priority over incidental bins in a larger composite stage; top-k
is a maximum, not a quota. Empty retrieval is a visible corpus gap, not permission
to substitute a different operation. Wire-bound advisory APIs need actual frozen
group/channel bindings. Pipeline-managed references without covered capabilities
are omitted rather than presented as callable residual implementations. These
advisory filters leave automatic ownership and the required residual work intact.

Ranking first filters by domain and known target-specific incompatibilities,
prioritizes exact catalog/scoped Architect feature references, then scores scope, temporal behavior
(handshake, stall, phase, pulse, delay, ordering, reset, error, lifecycle, or
mathematics), request terminology, required evidence shape, and explicit Architect
references. The Verifier receives the top analogues as reusable assertion,
coverage, and stimulus shapes. Exact deterministic feature matching remains the
authoritative first path; retrieval assists only the residual LLM extension.

`--rag off` (or `NPU_VERIFIER_RAG_ENABLED=off`) skips the retrieval call entirely.
It preserves exact deterministic component reuse, frozen requirements and all
validators. The independent `--domain-by-domain on/off` switch controls staged
authoring, not retrieval. See [`../../GENERATION_MODES.md`](../../GENERATION_MODES.md).

`solver_examples.py` retains standalone reduction/piecewise helper examples for
existing callers and local controls. Production prompts now select the connected
usage flows described above. An unknown mathematical operation does not receive
a reduction merely because no matching example exists. The common solver API
and solver-first obligations remain available identically to OFF and ON.

Portable checker lessons from reviewed mutation detections live in
[`checker_lessons/`](checker_lessons/). They cover observation,
stimulus and independent checking patterns. Lessons from isolated checker
counterexamples have a separate evidence label. Model payloads carry the
technical rule and its applicability. Design and module identities exclude
lessons sourced from that DUT. The selector uses technical
requirements or concrete runtime diagnostics and caps delivery at four lessons.

The phase and payload examples in
[`examples/trace_patterns.py`](examples/trace_patterns.py) can be reused with a
custom transport. Their local controls exercise settled phase prerequisites
and matched completions with correct, incorrect and missing payloads.

This feature-level retrieval is complementary to
[`components/`](../../components/README.md). Feature retrieval answers “which
known verification behavior is analogous?” Component resolution answers “which
existing executable building blocks are structurally safe to call?” Exact
component matches are required reuse. Advisory references are now also
structurally compatible, capped at two per component type and six overall by
default (`references_per_type` / `max_references`). Reducing advisory budgets
does not change automatic reuse, residual requirements, or qualification.

Call contracts expose inspected parameter kinds and required arguments as well
as signatures and templates. Reachable required-component calls are checked for
invalid positional/keyword bindings before simulation. This is ABI validation,
not a proof of generated checker semantics. Ready/valid reuse also exposes the
actual frozen channel dictionaries and `_contract_protocol_channel(group, channel)`
accessors. A channel binding uses `direction`, `valid`, optional `ready`, and a
`fields` mapping (not top-level `payload`). Literal binding-shape/direction errors
and unknown literal generated accessor IDs are rejected. Collectors must supply
a finite count or `until_last`; the normative template includes `count`.
Dynamic binding expressions still require real simulation qualification.

Offline regression includes a real
supported automatic campaign plus a nonempty residual extension: normal RTL and
the exact deadline boundary pass, while beyond-bound and held-out faults must
fail the extension's named assertion. No model or paid API is involved.
