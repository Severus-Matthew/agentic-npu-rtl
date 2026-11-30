# Lifecycle Domain

The lifecycle domain checks job acceptance, status, retirement, and reset from
observed events. Each behavior has an owning package under
[`components/`](components/).

| Component | Behavior |
|---|---|
| [Command](components/command/) | Accepted commands, legal encodings, overlap, and command scenarios |
| [Control-plane sequence](components/control_plane_sequence/) | Register action execution and observed job start and completion |
| [Reset](components/reset/) | Reset state, in-flight abort, and checked recovery |
| [Retirement](components/retirement/) | Final results, memory acknowledgements, and completed jobs |
| [Status](components/status/) | Busy, completion pulses, and error behavior |

The [assertion](assertion/README.md), [coverage](coverage/README.md), and
[stimulus](stimulus/README.md) entry points apply the
[Lifecycle Feature Plan](../pool/feature_plans/README.md) and
[frozen lifecycle policies](../pool/lifecycle_policy_pool/README.md).
The command and control-plane components reuse the protocol domain's
[ready/valid driver](../protocol/components/ready_valid/driver.py) and
[AXI4-Lite control probes](../protocol/components/axi4_lite/control_probes.py).

An accepted ready/valid command is observed at its transfer edge. The shared
[command legality evaluator](components/command/legality.py) checks declared
opcode membership and base-address alignment. The `command_legality` bins
record the accepted opcode. Job acceptance requires the full legality decision,
and the `job_lifecycle.active` bin needs sampled busy or observable job progress.
The same legality rules select directed rejection cases and associate captured
command events with checked jobs.

## Binding a different job lifecycle

Choose the acceptance, completion, reset, and timing rules in the
[lifecycle policy](../pool/lifecycle_policy_pool/README.md). A streaming
operation can bind job boundaries to accepted input and output transfers.
A register-started operation can bind them to a control-plane sequence.
An explicit command binding supplies its own legal encodings and acceptance
conditions. Each strategy feeds the same plan and observation interfaces.

Keep the assertion, coverage sampler, and stimulus construction in their
respective files within the owning component. For a new lifecycle rule,
identify the trigger and the terminal event, then check their ordering,
reset epoch and observable effects. A reset assertion alone establishes a
reset observation. An abort or recovery bin also needs the pending work and
post-reset evidence specified by the contract.
