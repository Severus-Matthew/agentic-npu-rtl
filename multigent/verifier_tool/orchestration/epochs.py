"""Lossless reset-epoch partitioning of already captured public observations.

This is evidence association, not an assertion, oracle or coverage classifier.
It does not establish job acceptance, completion, analog reset timing or CDC.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy


class EpochEvidenceError(AssertionError):
    """A reset-qualified execution epoch cannot be established."""


def partition_reset_epochs(cycle_trace: Sequence[Mapping], *, reset_signal: str,
                           reset_active_value: int, signals_key: str | None = None) -> dict:
    """Return every observed assert/release epoch in one ordered clock trace.

    ``signals_key=None`` reads flat public snapshots; ``'signals'`` reads nested
    recorder snapshots. Indices refer to this input sequence, not another clock
    domain. Epoch cycle_trace includes its observed reset assertion; active trace
    begins at release and ends before the next assertion. Unscoped startup and
    a trailing, unreleased reset are retained separately, never credited as jobs.
    There must be at least one observed assertion followed by a release. Callers
    still match all jobs/outcomes and check incomplete/cancelled work explicitly.
    """
    if (not isinstance(cycle_trace, Sequence) or isinstance(cycle_trace, (str, bytes))
            or not cycle_trace):
        raise EpochEvidenceError('cycle_trace must be a nonempty observed sequence')
    if not isinstance(reset_signal, str) or not reset_signal.isidentifier():
        raise EpochEvidenceError('reset_signal must name an exact public port')
    if type(reset_active_value) is not int or reset_active_value not in (0, 1):
        raise EpochEvidenceError('reset_active_value must be 0 or 1')
    if signals_key is not None and (not isinstance(signals_key, str) or not signals_key):
        raise EpochEvidenceError('signals_key must be None or a nonempty record key')
    levels = []
    for index, sample in enumerate(cycle_trace):
        signals = sample.get(signals_key) if isinstance(sample, Mapping) and signals_key is not None else sample
        if not isinstance(signals, Mapping) or reset_signal not in signals:
            raise EpochEvidenceError(f'missing observed reset signal at sample {index}')
        value = signals[reset_signal]
        if not isinstance(value, (int, bool)) or value not in (0, 1):
            raise EpochEvidenceError(f'nonbinary reset observation at sample {index}')
        levels.append(int(value))
    snapshots = deepcopy(list(cycle_trace))
    first_reset, pending, active = None, None, None
    epochs = []

    def close(end):
        reset_start, release = active
        epochs.append({'reset_start_index': reset_start, 'release_index': release, 'end_index': end,
                       'cycle_trace': snapshots[reset_start:end],
                       'active_cycle_trace': snapshots[release:end]})

    for index, value in enumerate(levels):
        if value == reset_active_value:
            if first_reset is None:
                first_reset = index
            if active is not None:
                close(index)
                active = None
            if pending is None:
                pending = index
        elif pending is not None:
            active = (pending, index)
            pending = None
    if active is not None:
        close(len(snapshots))
    if not epochs:
        raise EpochEvidenceError('no observed reset assertion/release epoch; startup status is not a fresh job')
    return {'epochs': epochs, 'unscoped_prefix': snapshots[:first_reset],
            'incomplete_reset_trace': snapshots[pending:] if pending is not None else [],
            'reset_signal': reset_signal, 'reset_active_value': reset_active_value}
