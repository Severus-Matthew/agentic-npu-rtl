# Verifier generation modes

Set the two authoring switches before starting the workflow. For example,
`NPU_VERIFIER_RAG_ENABLED=off` disables advisory retrieval and
`NPU_VERIFIER_DOMAIN_BY_DOMAIN=on` splits residual authoring by domain.
[The option resolver](generation.py) defines precedence and defaults.

Two independent authoring controls preserve the frozen hardware contract and all
existing deterministic validation, golden, driver, adapter and coverage gates.
They do not qualify extensions or automatically promote a feature into a pool.
The retrieval switch controls advisory feature and component analogues. Shared
authoring instructions and deterministic component matching apply in both modes.

| Environment variable | Default | ON | OFF |
|---|---|---|---|
| `NPU_VERIFIER_RAG_ENABLED` | `on` | Retrieve feature analogues and advisory component references | Do not query the feature corpus or provide advisory component references |
| `NPU_VERIFIER_DOMAIN_BY_DOMAIN` | `off` | Generate/validate residual protocol, then lifecycle, then operation/shared artifacts, and compose | Existing joint generation |

Set each environment variable to `on` or `off`. Explicit constructor options
take precedence. Invalid values are rejected.

## Scope of domain generation

Supported features are already assembled by code and do not need new model
calls. A protocol/lifecycle stage is called only if that domain has an explicit
extension request. Operation is the final stage and also supplies the shared
reference, formula intents and campaign. Thus a fully supported contract can
still need only one generation call with this mode enabled.

The entire frozen contract remains available and unchanged. Only the exact
extension worklist is scoped. Each stage owns namespaced Python modules and
must implement its own requested assertions, coverage and stimulus. Later stages
cannot overwrite earlier artifacts. Other domains' operation metadata is not
accepted. Missing/duplicate extensions, path collisions, changed seeds, and
changed top modules are rejected.

A valid fragment is **not** a whole-contract `VERIFICATION_READY` or a simulation
PASS. All fragments are composed and passed through the existing whole-contract
validator before the result is persisted. Cross-domain interactions and overall
coverage must still satisfy that final gate. No intermediate RTL simulation is
implied: these are generation/structural gates, not independent RTL qualification.
The operation-owned test module is composed first because it owns the shared
automatic campaign; this does not change the protocol/lifecycle/operation authoring
order.

## Shared assertion reasoning in prompts

`prompt_guidance.py` supplies design-independent common rules and separate
protocol, lifecycle and operation sections. Joint generation receives all three;
a domain-scoped request receives only the common rules and its own section.
The same renderer is included in initial generation, source repair and local
review-patch requests, including staged retries. Both RAG settings use identical
guidance; it is static instruction, not retrieved design evidence.

The rules distinguish accepted/completed/cancelled work and matching scope,
correctly clocked observations, reset epochs and path-dependent status, value
correspondence versus stability, and independent numerically faithful references.

## Calls, repairs and evidence

Each structured request consumes budget, including rejected domain requests.
A rejected stage can be repaired while retaining earlier valid stages.
Checkpoints pin the frozen contract, generation options, model/API mode,
runtime fingerprint and fragment hashes. Whole-composition repairs reuse
the same retrieval setting.
The normal workflow's semantic-repair node also preserves pending-domain
checkpoints instead of treating a partial fragment as a whole-TB repair draft.

`verification/generation_execution.json` and the run-ID-specific copy record the
options, model, code/pool fingerprint, contract hash, structured requests, prompt
hashes and stage outcomes, including failures. A received model response and a
valid fragment never count as a final successful verification result. Checkpoint
and execution files are runtime evidence, not additions to the verification pool.
