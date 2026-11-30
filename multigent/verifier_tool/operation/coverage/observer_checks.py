"""Executable contract-witness controls for the actual bound observer.

These controls check behavior, not function/field spelling. They never award DUT
coverage. Expected answers remain declared contract witnesses, not a universal
proof that arbitrary generated Python implements the hardware specification.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import math


def _scalar(value):
    return type(value) in (str, int, bool, float) and not (
        isinstance(value, float) and not math.isfinite(value))


def check_observer_contract_cases(points, observers, namespace):
    """Replay raw public snapshots through the real sampling pipeline, in isolation.

    Missing controls are advisory. A demonstrated mismatch, malformed declared
    control or exception is an ordinary deterministic error. Do not equate a
    declared-case PASS with independently established semantic qualification.
    """
    from .plan import canonical_operation_obligation_id
    from .sampling import OperationSamplingError, OperationSamplingMonitor

    reports = {identity: {'status': 'NOT_CHECKED', 'cases': [],
               'advisory': 'No contract-witness observer controls declared',
               'semantic_qualification': 'NOT_ESTABLISHED'} for identity in observers}
    declarations = namespace.get('OPERATION_OBSERVER_TESTS', [])
    if not isinstance(declarations, (list, tuple)):
        raise OperationSamplingError('OPERATION_OBSERVER_TESTS must be a list of operation/point/cases-or-factory records')
    seen = set()
    for declaration in declarations:
        if (not isinstance(declaration, Mapping) or
                set(declaration) - {'operation', 'point', 'cases', 'factory'} or
                not {'operation', 'point'} <= set(declaration) or
                ('cases' in declaration) == ('factory' in declaration)):
            raise OperationSamplingError('Observer test needs operation, point, and exactly one of cases or factory')
        identity = canonical_operation_obligation_id(declaration['operation'], declaration['point'])
        if identity not in observers or identity in seen:
            raise OperationSamplingError(f'Observer tests reference an unbound or duplicate custom point {identity!r}')
        seen.add(identity)
        factory = namespace.get(declaration.get('factory', ''))
        if 'factory' in declaration and not callable(factory):
            raise OperationSamplingError(f'{identity}: observer test factory must be a local callable without DUT/tracker arguments')
        try:
            cases = factory() if 'factory' in declaration else declaration['cases']
        except Exception as exc:
            raise OperationSamplingError(f'{identity}: observer contract-witness factory failed: {type(exc).__name__}: {exc}') from exc
        if not isinstance(cases, (list, tuple)) or not cases:
            raise OperationSamplingError(f'{identity}: declared observer tests must contain at least one concrete contract witness')
        point = points[identity]
        config = point['bindings']['sampling']
        widths = {f['signal']: f.get('declared_width') for f in config['fields'].values()}
        widths.update({name: 1 for name in config.get('channel', {}).values() if isinstance(name, str)})
        checked = []
        for index, case in enumerate(cases):
            if (not isinstance(case, Mapping) or set(case) - {'id', 'basis', 'trace', 'expected'} or
                    not {'id', 'basis', 'trace', 'expected'} <= set(case) or
                    not isinstance(case['id'], str) or not case['id'] or
                    not isinstance(case['basis'], str) or not case['basis'].strip() or
                    not isinstance(case['trace'], (list, tuple)) or not case['trace'] or
                    not isinstance(case['expected'], (list, tuple)) or not all(_scalar(v) for v in case['expected'])):
                raise OperationSamplingError(f'{identity}: witness {index} needs id, contract basis, nonempty raw-snapshot trace and expected finite scalar emissions')
            def read(snapshot, name):
                if name not in snapshot:
                    raise ValueError(f'OBSERVER_WITNESS_MISSING_SIGNAL signal={name!r}')
                return snapshot[name]
            def width(snapshot, name, fallback):
                return widths.get(name) or fallback
            shadow = OperationSamplingMonitor({'obligations': [deepcopy(point)]}, read, width)
            shadow.observers[identity] = observers[identity]
            actual = []
            try:
                for step, row in enumerate(case['trace']):
                    if (not isinstance(row, Mapping) or set(row) - {'signals', 'reset_active'} or
                            not isinstance(row.get('signals'), Mapping) or
                            type(row.get('reset_active', False)) is not bool):
                        raise ValueError('Each trace row needs signals={public_signal: raw_integer} and optional Boolean reset_active')
                    signals = deepcopy(dict(row['signals']))
                    for signal, value in signals.items():
                        if type(value) is not int or value < 0:
                            raise ValueError(f'raw public snapshot {signal!r} must be an unsigned bit-pattern integer')
                        if widths.get(signal) and value >= 1 << widths[signal]:
                            raise ValueError(f'raw public snapshot {signal!r} exceeds frozen width')
                    shadow.sample(signals, lambda point_id, value: actual.append(value),
                                  reset_active=row.get('reset_active', False), completed_stalls={})
            except Exception as exc:
                raise OperationSamplingError(f'OBSERVER_CONTRACT_CASE_ERROR point={identity!r} case={case["id"]!r} step={step}: {type(exc).__name__}: {exc}') from exc
            if actual != list(case['expected']):
                raise OperationSamplingError(
                    f'OBSERVER_CONTRACT_MISMATCH point={identity!r} case={case["id"]!r}; '
                    f'contract_basis={case["basis"]!r}; expected_emissions={list(case["expected"])!r}; '
                    f'actual_emissions={actual!r}. Repair the bound classifier or a demonstrably incorrect witness from frozen semantics; '
                    'do not rename functions, copy the observed answer into expected, or award coverage for these synthetic controls.')
            checked.append({'id': case['id'], 'basis': case['basis'], 'snapshots': len(case['trace']),
                            'expected': list(case['expected']), 'actual': actual})
        reports[identity] = {'status': 'DECLARED_WITNESSES_PASS', 'cases': checked,
            'expected_source': 'declared_contract_witness_not_independent_proof',
            'awards_dut_coverage': False, 'semantic_qualification': 'NOT_ESTABLISHED'}
    return reports
