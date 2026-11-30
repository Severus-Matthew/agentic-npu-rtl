# Verifier tool

The Verifier tool turns frozen hardware contracts into testbench infrastructure
for cocotb. A contract describes the public interface, when a job starts and
finishes, and what result it must produce. The tool compiles supported parts
into drivers, reference computations, assertions, and coverage obligations.
The Verifier agent authors the remaining contract-specific behavior.

Start with the [integration guide](GUIDE.md) for a walkthrough from contract
to simulation. Pipeline code and generated tests should use the public
[Python facade](__init__.py) for exported functions. The package's
implementation paths below show where to read or change the code.

## How the pieces fit

| Responsibility | Where to start |
| --- | --- |
| Define public signals, operation semantics, and lifecycle rules | [Architect integration](ARCHITECT_INTEGRATION.md) and [contract vocabulary](pool/README.md) |
| Check a frozen contract and resolve reusable behavior | [Contract review](contract_review/README.md) and [component registry](components/README.md) |
| Check how transactions move across each physical interface | [Protocol](protocol/README.md) |
| Check when a job is accepted, aborted, retired, or completed | [Lifecycle](lifecycle/README.md) |
| Compute and check results and classify arithmetic cases | [Operation](operation/README.md) |
| Implement contract-specific behavior and fetch applicable guidance | [Extensions](extensions/README.md) and [retrieval](extensions/retrieval/README.md) |
| Compose and check the generated testbench | [Verifier integration](VERIFIER_INTEGRATION.md) and [testbench validation](tb_validation/README.md) |
| Drive the compiled campaign and collect observed evidence | [Runtime orchestration](orchestration/README.md) |
| Diagnose failures and refer grounded fixes | [Debugger integration](DEBUGGER_INTEGRATION.md) |

## Components, plans, and evidence

A domain component owns behavior in its domain. For example, ReLU takes an
explicit input value, an AXI4 responder consumes address and data handshakes,
and command acceptance uses a resolved legality rule. A feature plan connects
these responsibilities to one contract and selects its applicable obligations.
A memory adapter maps logical tensors to bus addresses and bytes. A campaign
coordinates the components over the DUT's public ports.

Assertions test behavior against the contract. Coverage predicates define
which observed cases have been exercised. Stimulus chooses inputs and timing to
exercise those cases. These responsibilities may reuse the same model and the
same accepted observations. They retain separate results.

Each checked job associates actual accepted inputs with independently
computed expected outputs and with observed DUT outputs. Simulation failures,
assertion results, measured bin hits, and unresolved reachability stay visible
as separate evidence. A solver witness can guide stimulus, and a bin hit
requires the corresponding observed behavior.

See [generation modes](GENERATION_MODES.md) for the independent retrieval and
domain authoring controls. See the [workflow documentation](../README.md#simulation-feedback)
for Debugger and direct Verifier feedback modes.
