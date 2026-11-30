# Protocol Domain

The Protocol domain builds stimulus and checks assertions and coverage from
frozen interface bindings. Each protocol implementation lives in its own
package under [`components/`](components/).

| Profile | Component | Simulator transport or diagnostic |
|---|---|---|
| AXI4 | [`axi4/`](components/axi4/) | [Outstanding responder and memory driver](components/axi4/driver.py) |
| AXI4-Lite | [`axi4_lite/`](components/axi4_lite/) | [Memory driver](components/axi4_lite/driver.py) and [control probes](components/axi4_lite/control_probes.py) |
| AXI4-Stream | [`axi4_stream/`](components/axi4_stream/) | [Shared ready/valid transfers](components/ready_valid/driver.py) |
| Ready/valid | [`ready_valid/`](components/ready_valid/) | [Role-bound transfer driver](components/ready_valid/driver.py) |
| Custom MMIO | [`custom_mmio/`](components/custom_mmio/) | [Contract-defined memory driver](components/custom_mmio/driver.py) |
| APB | [`apb/`](components/apb/) | [Completion diagnostics](components/apb/completion_diagnostics.py) for the generic event path |

The [assertion](assertion/README.md), [coverage](coverage/README.md), and
[stimulus](stimulus/README.md) packages expose common pipeline entry points.
[`_shared/`](_shared/) holds transfer geometry, signal-width traversal,
scenario selection, and sampling primitives used across profiles.
The shared [operation memory adapter](_shared/operation_memory_adapter.py)
handles address windows and value packing for the memory drivers.
The [Protocol Feature Plan](../pool/feature_plans/README.md) compiles the
obligations consumed by the three entry points.

## Transport, adaptation, and campaigns

A responder accepts declared wire transactions and produces protocol
responses. The AXI4 responder, for example, takes a physical AXI4 group,
request counts, and a response policy. A bridge can use it independently of a
tensor model. An operation memory adapter maps tensor elements to address
windows and bus bytes. Changing the operation from MatMul to a vector
operation changes the operation contract and adapter bindings. The same
responder can serve both when their protocol requirements match.

The [campaign](../orchestration/README.md) connects these roles to the job's
lifecycle and reference comparison.

## Adding a profile or check

Resolve the clock, roles, fields, transfer edge, and ordering from the
[interface bindings](../pool/role_pool/README.md). Put wire-level behavior in
the matching component package. A standard profile connects interface field
definitions in its `profile.yaml` with obligations in its `features.yaml`.
Use [protocol events](evidence.py) for a contract-defined profile with explicit
acceptance and completion predicates.
For a new bin, define applicability in the plan and connect the predicate to
the measured snapshot or event in the coverage monitor. Validate a legal hit
and a nearby event that should leave the bin untouched.
