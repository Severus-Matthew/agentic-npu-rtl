# Contract pools and feature plans

The pools define vocabulary and compile frozen declarations into bindings.
The domain packages use those bindings to select executable checks, coverage,
and stimulus.

| Package | Use it to |
| --- | --- |
| [Roles and interface semantics](role_pool/README.md) | Bind physical signals, protocol groups, fields, and custom transaction events |
| [Tags](tag_pool/README.md) | Validate the domain vocabulary used for matching capabilities |
| [Lifecycle policies](lifecycle_policy_pool/README.md) | Declare acceptance, status, reset, retirement, and completion |
| [Operation metadata](operation_metadata/README.md) | Bind operands, types, shape, serialization, and the ordered arithmetic stages |
| [Feature plans](feature_plans/README.md) | Resolve applicable assertions, coverage, and stimulus for the frozen contract |

The [diagnostics catalog](diagnostics.py) assigns stable reason codes and
owners. A contract error goes to the Architect. An extension requirement
identifies behavior the Verifier must supply. A tool-capability note identifies
a valid contract whose requested path the tool cannot automate. The resolved
plan retains these distinctions and the affected obligations.

To add an executable behavior, start in the owning [operation](../operation/README.md),
[protocol](../protocol/README.md), or [lifecycle](../lifecycle/README.md)
component. Add vocabulary or bindings here when a contract needs a new way
to select that behavior. Use a [contract-local extension](../extensions/README.md)
for a design-specific capability.
