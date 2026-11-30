"""Concrete non-weakening checks for the stimulus-only workflow lane.

Not a semantic proof of arbitrary Python. Normal whole-artifact validation and
actual simulation still apply; unresolved predicate meaning goes to diagnosis.
"""
import ast
from collections import Counter
from collections.abc import Mapping
from copy import deepcopy

from .errors import ArtifactValidationError


def _source_contracts(result):
    assertions, sampling = Counter(), {}
    for field in ('test_files', 'reference_files'):
        for item in result.get(field, []):
            tree = ast.parse(item['content'])
            for node in ast.walk(tree):
                if isinstance(node, ast.Assert):
                    assertions[ast.dump(node, include_attributes=False)] += 1
                elif isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id in {
                        'OPERATION_SAMPLING_BINDINGS', 'OPERATION_IO_DECODERS',
                        'OPERATION_OBSERVER_TESTS', 'COVERAGE_OBLIGATIONS'} for t in node.targets):
                    sampling[(field, item['path'], ast.dump(node.targets[0]))] = ast.dump(node.value)
    return assertions, sampling


def _protected_callables(result):
    definitions, roots = {}, set()
    for field in ('test_files', 'reference_files'):
        for item in result.get(field, []):
            for node in ast.parse(item['content']).body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    definitions[(item['path'], node.name)] = node
                if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in {
                    'OPERATION_SAMPLING_BINDINGS', 'OPERATION_IO_DECODERS', 'OPERATION_OBSERVER_TESTS'} for t in node.targets):
                    try:
                        records = ast.literal_eval(node.value)
                    except (ValueError, TypeError):
                        continue  # Incomplete static inference is not a semantic gate.
                    for record in records:
                        if isinstance(record, dict):
                            roots.update(record[k] for k in ('observer', 'decoder', 'factory')
                                         if isinstance(record.get(k), str))
    for extension in result.get('feature_extensions', []):
        for branch in ('assertion', 'coverage'):
            implementation = extension.get(branch, {}).get('implementation', {})
            if isinstance(implementation.get('symbol'), str):
                roots.add(implementation['symbol'])
    protected = {}
    while roots:
        name = roots.pop()
        for key, node in definitions.items():
            if key[1] != name or key in protected:
                continue
            protected[key] = ast.dump(node, include_attributes=False)
            roots.update(n.func.id for n in ast.walk(node)
                         if isinstance(n, ast.Call) and isinstance(n.func, ast.Name))
    return protected


def validate_stimulus_only_patch(baseline: Mapping, candidate: Mapping) -> None:
    if candidate.get('status') != 'VERIFICATION_READY':
        return  # Ordinary frozen-contract conflict validation remains authoritative.
    if candidate.get('operation_coverage') != baseline.get('operation_coverage'):
        raise ArtifactValidationError('Stimulus-only closure may not change coverage predicates, bins or obligations; report concrete predicate defects for separate diagnosis')
    for key in ('verification_plan',):
        before, after = deepcopy(baseline.get(key)), deepcopy(candidate.get(key))
        # A new seed is real stimulus, not a change to expected behavior.
        if isinstance(before, dict) and isinstance(after, dict):
            before.pop('seed', None)
            after.pop('seed', None)
        if before != after:
            raise ArtifactValidationError('Stimulus-only closure must retain the full regression plan and policy limits')
    before_assertions, before_sampling = _source_contracts(baseline)
    after_assertions, after_sampling = _source_contracts(candidate)
    if before_assertions - after_assertions:
        raise ArtifactValidationError('Stimulus-only closure removed or changed an existing assertion; preserve checks and add/repair traffic only')
    if before_sampling != after_sampling:
        raise ArtifactValidationError('Stimulus-only closure may not change sampling, decoding or observer-witness declarations to claim coverage')
    before_functions, after_functions = _protected_callables(baseline), _protected_callables(candidate)
    if any(after_functions.get(key) != value for key, value in before_functions.items()):
        raise ArtifactValidationError('Stimulus-only closure changed a bound checker, observer, decoder or witness factory; preserve it for separate diagnosis')
    for before in baseline.get('feature_extensions', []):
        after = next((e for e in candidate.get('feature_extensions', []) if e.get('id') == before.get('id')), None)
        if after is None:
            raise ArtifactValidationError('Stimulus-only closure may not remove feature extensions')
        old, new = deepcopy(before), deepcopy(after)
        old.pop('stimulus', None)
        new.pop('stimulus', None)
        if old != new:
            raise ArtifactValidationError('Stimulus-only closure may not weaken feature-extension checks or coverage')
