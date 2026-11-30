# Verifier tool integration guide

This walkthrough follows a job from its specification through a measured
simulation result. The [package map](README.md) links to the reference page
for each API and domain.

## 1. Freeze the public contract

The Architect declares three kinds of behavior.

| Domain | What the contract states | Example |
| --- | --- | --- |
| Protocol | Clocks, reset, signal roles, fields, and acceptance conditions | Input data is accepted on an active edge with valid and ready asserted |
| Lifecycle | Job boundaries, reset and abort behavior, and completion rules | The last accepted output retires a streamed job |
| Operation | Inputs, outputs, widths, layout, arithmetic, and stage order | MatMul accumulates signed products, adds a bias, then applies ReLU |

Read [Architect integration](ARCHITECT_INTEGRATION.md) for contract fields and
[contract review](CONTRACT_REVIEWER_INTEGRATION.md) for structured preflight
findings. An integration can call the preflight directly with parsed artifacts.

```python
from multigent.verifier_tool import review_contract_deterministically

review = review_contract_deterministically(
    architecture_contract,
    interface_contract,
    module_manifest=module_manifest,
    acceptance_criteria=acceptance_criteria,
)
```

Use its findings to correct the contract and its capability notes to identify
remaining implementation work. Preserve the frozen artifacts when requesting
testbench repairs.

## 2. Resolve and assemble the testbench

The [feature plans](pool/feature_plans/README.md) bind the contract to
applicable assertions, coverage, and stimulus. The [registry](components/README.md)
resolves reusable components by compatibility and ownership. The Verifier
implements unmet capabilities through [extension bundles](extensions/README.md).

The operation, lifecycle, and protocol domains share inputs through explicit
bindings. In a MatMul–BiasAdd–ReLU example, the arithmetic path passes the
accumulator value into BiasAdd and the resulting value into ReLU. A standalone
ReLU DUT uses the same arithmetic with a public activation input. Its
negative-input bin applies to the value entering ReLU in either use. Determine
reachability from the bound data type and upstream stages.

The Verifier produces reference and test sources, coverage intent, and the
verification plan. The tool installs an immutable generated block for
applicable monitors, instrumented calls, and code-owned behavior.
[Candidate validation](tb_validation/README.md) checks the actual sources
and obligations before simulation.

## 3. Run the campaign and collect evidence

The [runtime orchestrator](orchestration/README.md) combines independently
usable drivers and reference components. A driver presents inputs and
observes transfers. For a memory interface, the adapter packs logical
operands, tracks their accepted bus bytes, and reconstructs the returned
tensor. The reference evaluator consumes the accepted logical inputs. Compare
its expected result with the independently observed DUT result.

Use the appropriate evidence helper for the observation boundary.

- `capture_public_port_trace` captures public signal snapshots with a
  bounded stimulus and observation tail.
- `capture_protocol_event_trace` applies contract-defined event and
  transaction predicates on a declared observation clock.
- Checked-stimulus recording associates one complete legal job with its
  actual inputs and results. Use separate boundaries for independent jobs.

A completed transaction supplies protocol evidence. An independently checked
payload supplies numerical evidence. Report the assertion, checked job, and
coverage results for each relevant boundary.

## 4. Diagnose and repair

A failed deterministic check repairs the generated artifact before the next
simulation. An execution failure begins with measured diagnostics and the
approved sources. The [Debugger workflow](DEBUGGER_INTEGRATION.md) uses that
evidence to identify the owner of the issue. A testbench referral can target a
checker, golden model, driver, coverage definition, or stimulus and can cite
the exact evidence and editable code. Direct Verifier feedback is also
available through [the workflow's feedback mode](../README.md#simulation-feedback).

[Retrieval](extensions/retrieval/README.md) supplies applicable code usage and
validated repair patterns to the Verifier. It uses the current diagnostic and
available authored source to decide which material is relevant.

## 5. Extend the relevant layer

| Change | Start here |
| --- | --- |
| A new mathematical primitive, numeric conversion, or operation bin | [Operation component map](operation/README.md) |
| A new protocol profile, responder, or transaction evidence path | [Protocol component map](protocol/README.md) |
| A different command, status, reset, or retirement rule | [Lifecycle component map](lifecycle/README.md) |
| A reusable callable with an existing ABI | [Component registration](components/README.md) |
| A design-specific feature with remaining implementation work | [Contract-local extensions](extensions/README.md) |
| A new reusable repair pattern | [Retrieval rule files](extensions/retrieval/README.md#rule-files) |

For a bin, verify its predicate with a legal witness and a nearby
nonmatching case. Trace the operand or event used by the predicate to the
correct observation boundary. For a checker, preserve the same legal control
sequence while changing the value or event the checker is meant to reject.
