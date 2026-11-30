# Operation Domain

The operation domain checks what an accepted job computes. Start in
[`components/`](components/) to find the arithmetic or state transition, and
use [operation metadata](../pool/operation_metadata/README.md) to see how a
frozen contract binds that component to named operands and numeric formats.
The domain entry points connect the components to the testbench:

- [`assertion/`](assertion/README.md) — operation feature assertion catalog
  and code-owned generator.
- [`coverage/`](coverage/README.md) — operation coverage families/plan
  (`plan.py`) and canonical-job sampling bindings (`sampling.py`).
- [`stimulus/`](stimulus/README.md) — public entry points for generating
  canonical vectors and evaluating the selected golden model.

## Independent operation components

[`components/`](components/) holds reference implementations with explicit
inputs. Small primitives can keep their evaluators and predicate definitions in
one `model.py`. A complete profile can also own contract, assertion, stimulus,
and coverage modules. The [shared profile binding](_shared/) connects
standalone contracts to primitives. [Composition](composition.py) connects
the same primitives inside a larger operation.

| Component | Explicit arithmetic inputs | Source |
|---|---|---|
| MatMul | Left and right operands with declared dimensions and accumulator rules | [MatMul](components/matmul/model.py) |
| BiasAdd | Value, bias, accumulator type, and conversion | [BiasAdd](components/bias_add/model.py) |
| ReLU | Activation input | [ReLU](components/relu/model.py) |
| Fixed-point scale | Value, multiplier, and right shift with arithmetic-floor rounding | [Fixed-point scale](components/fixed_point_scale/model.py) |
| Binary mask | Value and a binary keep bit | [Binary mask](components/binary_mask/model.py) |
| Dot product | Left and right vectors with declared reduction and result conversion | [Dot product](components/dot_product/model.py) |
| Weighted reduction | Weights, values, accumulator type, and conversion | [Value reduction](components/value_reduction/model.py) |
| Affine quantization | Value, scale, shift, zero point, and output type | [Affine quantizer](components/affine_quantize/model.py) |
| QK score | Query and key matrices with declared numeric rules | [QK score](components/qk_score/) |
| Indexed Block MatMul | Left and right operands with a block-coordinate list | [Indexed blocks](components/indexed_block_matmul/) |
| Fixed-point Softmax | Score row, keep bits, and numeric settings | [Softmax](components/softmax/) |
| Restricted sparse attention | Query, key, mask, and value tensors | [Sparse attention](components/sparse_attention/) |
| Sequential append KV cache | Previous cache state, accepted token position, and K/V rows | [Append KV cache](components/append_kv_cache/) |

The MatMul [contract](components/matmul/contract.py),
[coverage predicates](components/matmul/coverage/bins.py), and
[stimulus adapter](components/matmul/stimulus.py) bind the generic components to
a canonical job. [Composition](composition.py) applies the declared sequence
to concrete values or Z3 expressions. The solver can target an intermediate
input or output. A generated vector is replayed through the concrete model
before it is reported as a witness.

Use `apply_relu(value)` for an integer and `symbolic_relu(expression)` for a
Z3 expression. A fusion such as MatMul → BiasAdd → ReLU binds the ReLU input
to the result of the bias addition. The negative-input predicate still means
that the value entering ReLU is negative. The bound type and upstream stages
determine whether that predicate can be reached. MatMul accumulator
excursions retain their own meaning even when the final ReLU output is
nonnegative.

```python
from multigent.verifier_tool.operation.components.bias_add import add_bias
from multigent.verifier_tool.operation.components.relu import apply_relu, input_region

accumulator_type = {"width_bits": 32, "signed": True}
matmul_value = -5
biased, excursion = add_bias(matmul_value, 2, accumulator_type, "exact")

assert not excursion
assert input_region(biased) == "negative"
assert apply_relu(biased) == 0
```

The concrete and symbolic stage sequences are assembled by
[`apply_post_operations` and `symbolic_post_operations`](composition.py).
The symbolic sequence retains the input and output expression for each
stage, so a directed constraint can target the activation input even when
the DUT exposes only the final result.

Standalone contracts can select `integer_relu`, `integer_bias_add`,
`integer_fixed_point_scale`, `integer_binary_mask`, `integer_affine_quantize`,
`integer_dot_product`, or `integer_value_reduction`. Bind the named object roles
in the [Architect format](../pool/operation_metadata/architect_metadata_format.yaml).
Elementwise operands and results use aligned fixed shapes. BiasAdd also accepts
an explicit scalar bias and the two reductions each emit one scalar.
Each profile supplies golden output, directed and seeded randomized vectors,
and accepted-transfer coverage. The campaign can exercise a bare ready/valid
data-only DUT with `stream_transfers`, `output_transfers`, and
`on_final_output_transfer` as its job acceptance, completion style, and
completion timing. Numerical checking is shared with command-started DUTs.

The QK profile is deliberately an independently verifiable stage:

```text
score[q,s] = sum_d Q[q,d] * K[s,d]
```

It accepts only Q and K and emits the row-major raw score matrix. Score
scaling, masking, softmax, block selection, and multiplication by V are not
silently fused into this profile; each requires its own declared stage.

The standalone mask profile consumes aligned scaled scores and unsigned
one-bit mask elements. `binary_keep` means one preserves the score and zero
emits zero. It intentionally preserves the mask boundary used by the current
unnormalized sparse composition. The separate softmax profile excludes masked
elements from both the row maximum and denominator: zeroing a score is not
equivalent to excluding it from softmax.

## Indexed blocks and normalized rows

`integer_block_matmul` is reusable for GEMM and QK, selected by an explicit
`right_transposed` field, not by signal names. It consumes complete logical
operands and a fixed work list of output-block coordinates. Column/key blocks
identify different outputs; reduction chunks contribute to the same output.
The oracle computes a full dot product independently of the DUT's chunk loop.
It checks selected block mapping, inactive slots, row/column/reduction tails,
and the declared exact or per-add wrap conversion. Its 21 catalog bins describe
external behavior, not internal scheduler activity.

`fixed_point_softmax` is a separate full-row stage with 22 catalog bins.
Scores, optional keep bits, LUT values, delta scaling, clipping, denominator
conversion, division/reciprocal algorithm, rounding, output scale and saturation
must be explicit. It supports direct integer division and a specified
Newton-reciprocal profile. A distinct high-precision natural-exp model reports
approximation error; it never silently replaces the bit-accurate oracle.
Independently normalizing each key block is not full-row softmax.

Both use the ordinary generated campaign, accepted-transfer accounting, protocol
stalls and lifecycle/reset checks. Directed constructors are reclassified before
use; seeded random cases are also included. A bounded constructor miss is
`generation_inconclusive`, not proof of unreachability. See the
[contract details](../pool/operation_metadata/README.md#structured-operation-contracts).
The components also exercise reduction cancellation, mask sign and zero
crosses, nonzero depth tails, masked maxima and positive-weight underflow.
External tensor invariants run on accepted DUT I/O, and the stimulus ledger
records their IDs.

These additions do not change `integer_sparse_attention` into a full normalized
attention profile. Online softmax state across streamed tiles, arbitrary sparse
encodings, and an end-to-end normalized QK→softmax→PV contract still require
their own explicit composition/extension. No internal monitor signals are assumed.

## Attention verification sources

The reusable arithmetic accepts explicit operands. The score scale and mask
profiles bind that arithmetic to the declared Attention roles, dimensions, and
coefficient rules. Each profile lives with its owning component. Sparse Attention
owns the pass-through normalization and the assembly of its per-output stage trace.

| Component | Runtime source |
|---|---|
| Sparse Attention | [`components/sparse_attention/`](components/sparse_attention/) |
| QK score | [`components/qk_score/`](components/qk_score/) |
| Attention score scale profile | [Fixed-point scale binding](components/fixed_point_scale/attention_profile/) |
| Attention score mask profile | [Binary mask binding](components/binary_mask/attention_profile/) |
| Sparse Attention normalization boundary | [`normalization.py`](components/sparse_attention/normalization.py) |
| Sparse Attention value trace | [`value_trace.py`](components/sparse_attention/value_trace.py) |

The QK and sparse attention packages own their full profile implementations.
Scale and mask reuse primitive models and add their Attention-specific
bindings in the respective component packages. The profile fragments feed
the domain catalogs. The [shared reduction coverage](reduction_coverage.py)
applies the declared accumulator bounds to MatMul and QK. The Attention mask
profile classifies sparsity for its standalone tests and for Sparse Attention.
[Sparse Attention's concrete composition](components/sparse_attention/model.py)
and [symbolic composition](components/sparse_attention/symbolic.py) connect QK,
Scale, Mask, normalization, and V reduction in order. Each stage can also
be called with operands from another composition.
The [operation metadata API](../pool/operation_metadata/README.md) loads the
shared arithmetic schema and routes operations to their components.
The current Sparse Attention profile evaluates exact integer arithmetic.

```text
score[q,s] = sum_d Q[q,d] * K[s,d]
Y[q,v] = sum_s(mask[q,s] ? score[q,s] * V[s,v] : 0)
```

Its shared golden trace is assembled as `integer_qk_score -> scale -> mask ->
normalization -> value reduction`. The restricted profile requires explicit
`scaling: none`, a one-bit `binary_keep` mask, and `normalization: none`; those
two bypass stages remain visible in the trace instead of being silently fused.
Non-identity scaling, softmax, top-k, or approximation need another supported
stage/profile or an explicit operation extension.

The three subfolders select their features independently from the Operation
Feature Plan built by `build_operation_feature_plan()` (see
[`../pool/feature_plans/README.md`](../pool/feature_plans/README.md)); no branch
uses another branch's output to decide applicability. Their implementations do
deliberately share pure, code-owned arithmetic: the assertion wrapper and the
coverage classifier both rely on the canonical golden trace evaluated through
`operation/stimulus/` and `pool/operation_metadata/canonical.py`, while
coverage may query the stimulus generator to prove that a required bin has a
constructible witness. This reuse keeps expected values, trace classification,
and directed witnesses consistent without coupling feature selection.

## Adding an operation or bin

1. For a primitive, define its operands, result, and integer conversions in its
   component package. Add a symbolic implementation where directed solving uses
   it. For a fused profile, compose existing primitives in the declared order.
2. Bind the callable to a standalone contract or to the parent composition.
   Add feature and assertion catalog entries only for capabilities the binding
   actually supplies. [Catalog sources](catalog_sources.py) resolve family
   fragments, and the [metadata compiler](../pool/operation_metadata/architect_metadata.py)
   selects and binds the profile.
3. Put a new bin with the model or coverage module that owns the observed
   value. Keep its ID stable and document its sampling boundary, numerical
   applicability, and a legal witness or unresolved disposition.
4. Replay a directed witness through the concrete model and check a near
   miss. Verify runtime sampling uses accepted inputs or an actual output
   observation. An internal arithmetic boundary inferred from the model
   supplies reference-derived classification.
