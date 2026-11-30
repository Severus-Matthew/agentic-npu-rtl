"""Independent, black-box arithmetic invariants on accepted external tensors.

These checks never use an expected array, the golden evaluator, hierarchical
handles, or an internal trace. They supplement, rather than replace, exact
golden equivalence. Returned IDs identify checks actually exercised by this job.
"""

from __future__ import annotations

from math import prod


from .._shared.attention_profiles import PROFILES as ATTENTION_PROFILES, profile_module as attention_profile


PROFILES = frozenset({*ATTENTION_PROFILES, "integer_block_matmul", "fixed_point_softmax"})


def assert_external_operation_invariants(operation_metadata, stimulus, observed):
    operation = operation_metadata
    spec = operation.get("arithmetic", {})
    profile = spec.get("classifier_profile")
    if profile not in PROFILES:
        return ()
    checked = []

    def check(name, condition):
        if not condition:
            raise AssertionError(f"external_operation.{name}: accepted output violates the external invariant")
        if name not in checked:
            checked.append(name)

    def bounds(dtype):
        width = int(dtype["width_bits"])
        return (-(1 << (width-1)), (1 << (width-1))-1) if dtype["signed"] else (0, (1 << width)-1)

    def tensor(role, output=False):
        bindings = operation["outputs" if output else "inputs"]
        matches = [b for b in bindings if b["object_role"] == role]
        if len(matches) != 1:
            raise AssertionError(f"external_operation.binding: missing or ambiguous role {role}")
        binding = matches[0]
        values = list((observed if output else stimulus)[binding["data_object"]])
        shape = [operation["dimensions"][d] for d in binding["dimensions"]]
        low, high = bounds(binding["data_type"])
        if len(values) != prod(shape) or any(type(v) is not int or not low <= v <= high for v in values):
            raise AssertionError(f"external_operation.tensor_domain: invalid external tensor {role}")
        return values, shape, binding["data_type"]

    def chunks(values, width):
        return [values[i:i+width] for i in range(0, len(values), width)]

    def repeated(keys, values, name):
        seen = {}
        for key, value in zip(keys, values):
            key = tuple(key)
            if key in seen:
                check(name, seen[key] == value)
            seen[key] = value

    def convert(value, dtype, policy):
        if policy == "wrap_twos_complement":
            width = int(dtype["width_bits"])
            value %= 1 << width
            if dtype["signed"] and value >= 1 << (width-1):
                value -= 1 << width
        return value

    if profile in ATTENTION_PROFILES:
        invariants = attention_profile(profile, "assertion")
    elif profile == "integer_block_matmul":
        from ..components.indexed_block_matmul import assertion as invariants
    else:
        from ..components.softmax import assertion as invariants
    invariants.assert_invariants(
        spec, tensor=tensor, chunks=chunks, repeated=repeated, convert=convert, check=check
    )
    return tuple(checked)
