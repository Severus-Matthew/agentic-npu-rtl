"""Golden state transition and coverage for a sequential append KV cache."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Generic, Iterator, Sequence, TypeVar

if TYPE_CHECKING:
    import z3


Word = TypeVar("Word")
Length = TypeVar("Length")


@dataclass(frozen=True)
class AppendKVState(Generic[Word, Length]):
    """Token-major fixed-size storage; only slots below length are valid."""

    keys: tuple[tuple[Word, ...], ...]
    values: tuple[tuple[Word, ...], ...]
    length: Length


@dataclass(frozen=True)
class SymbolicAppendKVStep:
    state: AppendKVState[int | z3.ArithRef, z3.ArithRef]
    constraints: tuple[z3.BoolRef, ...]
    bins: dict[str, z3.BoolRef]


@dataclass(frozen=True)
class AppendKVCache:
    """Store one accepted K/V pair at the next free token position.

    The caller supplies the previous state and the position from the contract.
    K/V rows carry opaque logical integers in the caller's declared lane order.
    Widths here count elements per token, including any flattened head axes.
    Use `empty` for a new sequence or a contract-defined cache clear. The caller
    controls when an accepted or completed operation commits the new state.
    """

    capacity: int
    key_elements: int
    value_elements: int

    def __post_init__(self) -> None:
        for name in ("capacity", "key_elements", "value_elements"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")

    def empty(self) -> AppendKVState[int, int]:
        return AppendKVState(
            ((0,) * self.key_elements,) * self.capacity,
            ((0,) * self.value_elements,) * self.capacity,
            0,
        )

    def _check_shape(self, state: AppendKVState) -> None:
        for label, rows, count in (
            ("key", state.keys, self.key_elements),
            ("value", state.values, self.value_elements),
        ):
            if len(rows) != self.capacity or any(len(row) != count for row in rows):
                raise ValueError(f"{label} state must have shape ({self.capacity}, {count})")

    def _check_length(self, length: int) -> None:
        if type(length) is not int or not 0 <= length <= self.capacity:
            raise ValueError("cache length must be an integer in [0, capacity]")

    def _check_append(self, length: int, position: int) -> None:
        self._check_length(length)
        if length == self.capacity:
            raise ValueError("cannot append to a full cache")
        if type(position) is not int or position != length:
            raise ValueError("append position must equal the previous cache length")

    def step(
        self,
        state: AppendKVState[int, int],
        key: Sequence[int],
        value: Sequence[int],
        *,
        position: int,
    ) -> AppendKVState[int, int]:
        """Return the next state; both rows become readable in the same step."""
        self._check_shape(state)
        self._check_append(state.length, position)
        key_row = _integer_row(key, self.key_elements, "key")
        value_row = _integer_row(value, self.value_elements, "value")
        return AppendKVState(
            state.keys[:position] + (key_row,) + state.keys[position + 1:],
            state.values[:position] + (value_row,) + state.values[position + 1:],
            position + 1,
        )

    def read_prefix(
        self, state: AppendKVState[int, int],
    ) -> tuple[tuple[tuple[int, ...], ...], tuple[tuple[int, ...], ...]]:
        """Return the valid K/V rows in increasing token position."""
        self._check_shape(state)
        self._check_length(state.length)
        return state.keys[:state.length], state.values[:state.length]

    def assert_readback(
        self,
        expected: AppendKVState[int, int],
        *,
        observed_keys: Sequence[Sequence[int]],
        observed_values: Sequence[Sequence[int]],
    ) -> None:
        """Compare separately observed valid rows with the reference state."""
        for label, rows, observed, count in zip(
            ("key", "value"), self.read_prefix(expected), (observed_keys, observed_values),
            (self.key_elements, self.value_elements), strict=True,
        ):
            if len(observed) != expected.length:
                raise AssertionError(f"{label} readback row count: expected {expected.length}, got {len(observed)}")
            for position, (expected_row, observed_row) in enumerate(zip(rows, observed, strict=True)):
                try:
                    actual_row = _integer_row(observed_row, count, label)
                except ValueError as exc:
                    raise AssertionError(f"{label} readback at token {position}: {exc}") from exc
                if actual_row != expected_row:
                    raise AssertionError(f"{label} readback mismatch at token {position}")

    def _bin_predicates(self, length: int | z3.ArithRef) -> dict[str, bool | z3.BoolRef]:
        return {
            "first_token": length == 0,
            "extends_prefix": length > 0,
            "fills_capacity": length == self.capacity - 1,
        }

    def classify(self, previous_length: int, *, position: int) -> frozenset[str]:
        """Classify a legal append using the pre-step length and position."""
        self._check_append(previous_length, position)
        return frozenset(name for name, matches in self._bin_predicates(previous_length).items() if matches)

    def directed_stimulus(self) -> Iterator[tuple[int, tuple[int, ...], tuple[int, ...]]]:
        """Yield a fill sequence from empty with distinguishable token/lane values."""
        for position in range(self.capacity):
            key_base = position * self.key_elements
            value_base = position * self.value_elements
            yield (
                position,
                tuple(key_base + lane + 1 for lane in range(self.key_elements)),
                tuple(-value_base - lane - 1 for lane in range(self.value_elements)),
            )

    def symbolic_step(
        self,
        state: AppendKVState[int | z3.ArithRef, int | z3.ArithRef],
        key: Sequence[int | z3.ArithRef],
        value: Sequence[int | z3.ArithRef],
        *,
        position: int | z3.ArithRef,
    ) -> SymbolicAppendKVStep:
        """Build connected Z3 expressions over fixed-size storage.

        Include the returned constraints for every step. Downstream nodes can
        use slot < next length as a validity mask on fixed-size state arrays.
        """
        import z3

        self._check_shape(state)

        def integer(term: int | z3.ArithRef) -> z3.ArithRef:
            if type(term) is int:
                return z3.IntVal(term)
            if not z3.is_int(term):
                raise ValueError("symbolic cache operands must be integers or Z3 Int expressions")
            return term

        index, length = integer(position), integer(state.length)

        def replace(rows, new_row, count, label):
            if len(new_row) != count:
                raise ValueError(f"{label} row must contain {count} elements")
            terms = tuple(map(integer, new_row))
            return tuple(
                tuple(z3.If(index == slot, new, integer(old)) for old, new in zip(row, terms, strict=True))
                for slot, row in enumerate(rows)
            )

        return SymbolicAppendKVStep(
            state=AppendKVState(
                replace(state.keys, key, self.key_elements, "key"),
                replace(state.values, value, self.value_elements, "value"),
                length + 1,
            ),
            constraints=(length >= 0, length < self.capacity, index == length),
            bins=self._bin_predicates(length),
        )


def _integer_row(row: Sequence[int], count: int, label: str) -> tuple[int, ...]:
    result = tuple(row)
    if len(result) != count or any(type(word) is not int for word in result):
        raise ValueError(f"{label} row must contain {count} integer elements")
    return result
