# Sequential append KV cache

Start here for a decoder or other operation that needs an explicit key/value
cache state. The [model](model.py) exposes the same sequential-append policy
to concrete execution and symbolic stimulus generation.

`operation.kv_cache.sequential_append` is an independent reference component for
fixed-capacity, sequential K/V storage. Use it as a dependency from a
contract-local operation component or import
`multigent.verifier_tool.operation.components.append_kv_cache.AppendKVCache`.
Construction fixes the capacity and the element count of each token's K and V
rows. Payloads are opaque logical integers in the caller's declared order. The
caller binds the public transport, the flattening of head and lane dimensions,
and when an append becomes committed under the frozen contract.

```python
from multigent.verifier_tool.operation.components.append_kv_cache import AppendKVCache

cache = AppendKVCache(capacity=4, key_elements=2, value_elements=2)
prior = cache.empty()
current = cache.step(prior, (7, -2), (1, 9), position=0)
keys, values = cache.read_prefix(current)
```

Each step writes a single complete pair at `position == prior.length`, keeps
earlier rows, and returns the new state. A full cache or wrong position rejects
the call. This is a reference model error and supplies no DUT error or reset
timing policy. Reset the reference with `empty()` when the contract says the
sequence is cleared. Physical storage in invalid slots has no readback
obligation. Separate eviction, overwrite, or paging semantics belong to
separate policies.

Pass `symbolic_step(...).constraints` into the solver for each symbolic step.
The returned state contains connected Z3 Int expressions. Use `slot < length`
when downstream nodes consume the fixed-size arrays. The coverage predicates are
`first_token`, `extends_prefix`, and `fills_capacity`. The first and last coincide
for capacity one, where `extends_prefix` is unreachable. `directed_stimulus()`
yields a fill sequence from empty. Adapt the row values to the declared numeric
domain if needed. `classify` reports the policy bins for a legal model step.

For a DUT with public K/V readback, compute the reference state from accepted
requests and call `assert_readback` with separately captured valid rows. Record a
runtime hit only with the corresponding observed traffic and checked result.
For a DUT that exposes only the attention/block result, use the valid reference
prefix to compute the final golden output and label cache-stage classification
as reference-derived evidence.
