"""Bind fixed-shape integer kernels to canonical DUT inputs, bins, and vectors."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from math import prod
from typing import Callable, NamedTuple

from ..contract_types import ArithmeticMetadataError
from ..integer_arithmetic import integer_bounds, wrap_integer


class Operand(NamedTuple):
    role: str
    concept: str
    regions: tuple[tuple[int, str], ...] = ((-1, "negative"), (0, "zero"), (1, "positive"))
    required_encoding: tuple[int, bool] | None = None


@dataclass(frozen=True)
class PrimitiveProfile:
    FAMILY: str
    operands: tuple[Operand, ...]
    result_role: str
    kernel: Callable
    TYPE_FIELDS: tuple[str, ...] = ("result_data_type",)
    broadcast: str | None = None
    reduction: bool = False
    aliases: tuple[str, ...] = ()

    def feature_family(self, profile_name):
        concepts = self.CONCEPTS
        return {
            "aliases": [self.FAMILY, profile_name, *self.aliases],
            "baseline_concepts": list(concepts),
            "starter_bins": {concept: list(bins) for concept, bins in concepts.items()},
        }

    @property
    def CONCEPTS(self):
        return {
            "dimensions": ("fixed_shape",),
            **{
                operand.concept: tuple(name for _, name in operand.regions)
                for operand in self.operands
            },
        }

    def object_roles(self, _declaration):
        return {"inputs": tuple(operand.role for operand in self.operands), "outputs": (self.result_role,)}

    def validate_spec(self, spec):
        bindings = spec["bindings"]
        first = bindings[self.operands[0].role]
        result = bindings[self.result_role]
        count = prod(first["shape"])
        for operand in self.operands:
            binding = bindings[operand.role]
            scalar_broadcast = operand.role == self.broadcast and not binding["axes"]
            if binding["axes"] != first["axes"] and not scalar_broadcast:
                raise ArithmeticMetadataError(f"{self.FAMILY} operand {operand.role!r} must align with the input shape")
            dtype = binding["data_type"]
            if operand.required_encoding and (dtype["width_bits"], dtype["signed"]) != operand.required_encoding:
                width, signed = operand.required_encoding
                encoding = "signed" if signed else "unsigned"
                raise ArithmeticMetadataError(f"{self.FAMILY} operand {operand.role!r} requires a {width}-bit {encoding} type")
        output_matches = prod(result["shape"]) == 1 if self.reduction else result["axes"] == first["axes"]
        if not output_matches:
            raise ArithmeticMetadataError(f"{self.FAMILY} output shape disagrees with its declared operation")
        if spec["result_data_type"] != result["data_type"]:
            raise ArithmeticMetadataError(f"{self.FAMILY} result_data_type must match the output object")

        bounds = [integer_bounds(bindings[operand.role]["data_type"]) for operand in self.operands]
        if self.reduction:
            left, right = bounds
            term_bounds = [a * b for a, b in product(left, right)]
            low, high = count * min(term_bounds), count * max(term_bounds)
            acc_low, acc_high = integer_bounds(spec["accumulator_data_type"])
            if spec["reduction_conversion"] != "exact" and (low < acc_low or high > acc_high):
                low, high = acc_low, acc_high
        else:
            results = [self.kernel(values, spec) for values in product(*bounds)]
            low, high = min(results), max(results)
        out_low, out_high = integer_bounds(result["data_type"])
        if spec.get("result_conversion", "exact") == "exact" and (low < out_low or high > out_high):
            raise ArithmeticMetadataError(f"{self.FAMILY} exact output type cannot represent every legal result")
        return {"elements": count}

    def evaluate(self, operation, inputs):
        spec = operation["arithmetic"]
        bindings = spec["bindings"]
        columns = [inputs[bindings[operand.role]["name"]] for operand in self.operands]
        if self.reduction:
            results = [self.kernel(columns, spec)]
        else:
            elements = spec["shape"]["elements"]
            if self.broadcast:
                index = next(i for i, operand in enumerate(self.operands) if operand.role == self.broadcast)
                if not bindings[self.broadcast]["shape"]:
                    columns[index] = columns[index] * elements
            results = [self.kernel(values, spec) for values in zip(*columns, strict=True)]
        if spec.get("result_conversion") == "wrap_twos_complement":
            results = [wrap_integer(value, spec["result_data_type"]) for value in results]
        return {bindings[self.result_role]["name"]: results}

    def classify(self, operation, inputs):
        bindings = operation["arithmetic"]["bindings"]
        evidence = {"dimensions": ["fixed"]}
        for operand in self.operands:
            signs = {(value > 0) - (value < 0) for value in inputs[bindings[operand.role]["name"]]}
            evidence[operand.concept] = [name for sign, name in operand.regions if sign in signs]
        return evidence

    def candidates(self, operation):
        bindings = operation["arithmetic"]["bindings"]
        shape = {bindings[operand.role]["name"]: prod(bindings[operand.role]["shape"]) for operand in self.operands}
        companion_values = {}
        for operand in self.operands:
            binding = bindings[operand.role]
            low, high = integer_bounds(binding["data_type"])
            companion_values[binding["name"]] = 1 if high >= 1 else max(low, -1)
        for operand in self.operands:
            binding = bindings[operand.role]
            low, high = integer_bounds(binding["data_type"])
            for sign, _ in operand.regions:
                if low <= sign <= high:
                    stimulus = {name: [companion_values[name]] * size for name, size in shape.items()}
                    stimulus[binding["name"]] = [sign] * shape[binding["name"]]
                    yield stimulus

    def randomized_stimulus(self, operation, rng):
        bindings = operation["arithmetic"]["bindings"]
        result = {}
        for operand in self.operands:
            binding = bindings[operand.role]
            low, high = integer_bounds(binding["data_type"])
            result[binding["name"]] = [rng.randint(low, high) for _ in range(prod(binding["shape"]))]
        return result

    def unreachable_reason(self, operation, concept, bin_name):
        for operand in self.operands:
            if operand.concept == concept:
                low, high = integer_bounds(operation["arithmetic"]["bindings"][operand.role]["data_type"])
                for sign, name in operand.regions:
                    if name == bin_name and not low <= sign <= high:
                        return f"{operand.role} has declared range [{low}, {high}] excluding the {name} class"
        return None
