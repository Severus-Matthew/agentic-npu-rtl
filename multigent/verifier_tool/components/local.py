"""Per-test component composition without editing the shared catalog.

Declarations supply wiring, not evidence or qualification. Existing pipeline
monitors stay installed; a local component cannot take their authority away.
"""
from __future__ import annotations

import ast
from copy import deepcopy
import inspect
import re
from types import MappingProxyType
from typing import Any, Mapping

from .interfaces import ABI_REQUIRED_PARAMETERS, KNOWN_COMPONENT_TYPES
from .registry import load_component_catalog, load_component_entrypoint


class ComponentExtensionError(ValueError):
    """A contract-local component cannot be connected safely."""


def _declarations(raw):
    if not isinstance(raw, (list, tuple)):
        raise ComponentExtensionError('VERIFIER_COMPONENTS must be a literal list of component records')
    result = {}
    for record in raw:
        required = {'id', 'component_type', 'abi', 'symbol', 'dependencies'}
        if not isinstance(record, Mapping) or not required <= set(record) or set(record) - required - {'replaces', 'reason'}:
            raise ComponentExtensionError(f'Each VERIFIER_COMPONENTS record needs {sorted(required)}; optional replaces/reason identify one insufficient builtin role')
        item = deepcopy(dict(record))
        name = item['id']
        if not isinstance(name, str) or not re.fullmatch(r'local\.[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*', name):
            raise ComponentExtensionError('Local component ids must start with local. and use lowercase dotted identifiers')
        if name in result:
            raise ComponentExtensionError(f'Duplicate local component {name!r}')
        if (not isinstance(item['component_type'], str) or not isinstance(item['abi'], str)
                or item['component_type'] not in KNOWN_COMPONENT_TYPES or item['abi'] not in ABI_REQUIRED_PARAMETERS):
            raise ComponentExtensionError(f'{name}: unknown component_type or ABI; use contract_component_v1 for a new invocation shape')
        if not isinstance(item['symbol'], str) or not item['symbol'].isidentifier() or item['symbol'].startswith('_contract'):
            raise ComponentExtensionError(f'{name}: symbol must name an ordinary module callable')
        dependencies = item['dependencies']
        if (not isinstance(dependencies, Mapping) or
                any(not isinstance(k, str) or not k.isidentifier() or not isinstance(v, str)
                    for k, v in dependencies.items())):
            raise ComponentExtensionError(f'{name}: dependencies must map argument aliases to component ids')
        if ('replaces' in item or 'reason' in item) and any(
                not isinstance(item.get(k), str) or not item[k].strip() for k in ('replaces', 'reason')):
            raise ComponentExtensionError(f'{name}: replaces and a concrete reason must be supplied together')
        result[name] = item
    return result


def _validate_replacement(item, builtins):
    if 'replaces' not in item:
        return
    target = builtins.get(item['replaces'])
    if target is None or target.component_type != item['component_type']:
        raise ComponentExtensionError(f'{item["id"]}: replaces must identify a builtin of the same component_type')
    if target.execution_owner == 'pipeline' and not target.dependency_callable:
        raise ComponentExtensionError(f'{item["id"]}: cannot replace a pipeline-owned monitor/checker')


class LocalComponentRegistry:
    """Call local components and retained builtins through one composition API.

    Local callables with dependencies accept a keyword ``components`` mapping.
    Dependency handles use the actual builtin/local callable, not a copied
    implementation. Classes are factories; constructed instances remain owned
    by the caller. Async calls must still be awaited or scheduled by that caller.
    """

    def __init__(self, namespace: Mapping[str, Any]):
        self.specs = _declarations(namespace.get('VERIFIER_COMPONENTS', []))
        self.builtins = MappingProxyType({s.id: s for s in load_component_catalog()})
        self.functions = {}
        self.calls: list[dict[str, Any]] = []
        for name, spec in self.specs.items():
            _validate_replacement(spec, self.builtins)
            function = namespace.get(spec['symbol'])
            if not callable(function):
                raise ComponentExtensionError(f'{name}: callable {spec["symbol"]!r} is not in this module; import it from its reference helper')
            try:
                signature = inspect.signature(function)
            except (ValueError, TypeError) as exc:
                raise ComponentExtensionError(f'{name}: uninspectable callable') from exc
            required = set(ABI_REQUIRED_PARAMETERS[spec['abi']])
            if spec['dependencies']:
                required.add('components')
            if missing := required - set(signature.parameters):
                raise ComponentExtensionError(f'{name}: missing ABI parameters {sorted(missing)}')
            if spec['abi'] == 'operation_observation_adapter_v1' and (inspect.iscoroutinefunction(function) or inspect.isclass(function)):
                raise ComponentExtensionError(f'{name}: observation adapter must be a synchronous function')
            self.functions[name] = function
        visited, visiting = set(), set()

        def visit(name):
            if name in visiting:
                raise ComponentExtensionError(f'Component dependency cycle at {name!r}')
            if name in visited:
                return
            if name in self.builtins:
                if self.builtins[name].execution_owner == 'pipeline' and not self.builtins[name].dependency_callable:
                    raise ComponentExtensionError(f'{name}: pipeline-owned component is already installed, not a manually callable dependency')
            elif name in self.specs:
                visiting.add(name)
                for target in self.specs[name]['dependencies'].values():
                    visit(target)
                visiting.remove(name)
            else:
                raise ComponentExtensionError(f'Unknown component dependency {name!r}')
            visited.add(name)

        for name in self.specs:
            visit(name)

    def component(self, name: str):
        """Return a callable handle. A declaration/handle alone is not reuse."""
        if name not in self.specs and name not in self.builtins:
            raise ComponentExtensionError(f'Unknown component {name!r}')
        def invoke(*args, **kwargs):
            return self.call(name, *args, **kwargs)
        return invoke

    def call(self, name: str, *args, **kwargs):
        if name in self.specs:
            spec = self.specs[name]
            function = self.functions[name]
            if spec['dependencies'] or spec['abi'] == 'contract_component_v1':
                if 'components' in kwargs:
                    raise ComponentExtensionError('components is injected from declared dependencies, not caller supplied')
                kwargs['components'] = MappingProxyType({alias: self.component(target)
                    for alias, target in spec['dependencies'].items()})
        elif name in self.builtins:
            if self.builtins[name].execution_owner == 'pipeline' and not self.builtins[name].dependency_callable:
                raise ComponentExtensionError(f'{name}: pipeline-owned component must not be called manually')
            function = load_component_entrypoint(self.builtins[name])
        else:
            raise ComponentExtensionError(f'Unknown component {name!r}')
        try:
            inspect.signature(function).bind(*args, **kwargs)
        except TypeError as exc:
            raise ComponentExtensionError(f'{name}: invalid component invocation: {exc}') from exc
        event = {'component': name, 'status': 'CALLED'}
        self.calls.append(event)
        try:
            result = function(*args, **kwargs)
        except BaseException:
            event['status'] = 'FAILED'
            raise
        if inspect.isawaitable(result):
            if name in self.specs and self.specs[name]['abi'] == 'operation_observation_adapter_v1':
                if inspect.iscoroutine(result):
                    result.close()
                event['status'] = 'FAILED'
                raise ComponentExtensionError(f'{name}: observation adapter returned asynchronous work; decoding must be synchronous')
            async def finish():
                try:
                    value = await result
                    event['status'] = 'RETURNED'
                    return value
                except BaseException:
                    event['status'] = 'FAILED'
                    raise
            return finish()
        event['status'] = 'RETURNED'
        return result

    def report(self):
        return {'scope': 'test_local_not_promoted', 'declarations': deepcopy(list(self.specs.values())),
                'calls': deepcopy(self.calls),
                'uncalled_local_components': sorted(set(self.specs) - {r['component'] for r in self.calls}),
                'semantic_qualification': 'NOT_ESTABLISHED'}


def validate_local_component_sources(sources: Mapping[str, str]) -> list[dict[str, Any]]:
    """Check literal wiring without importing or executing generated source.

    Imported declarations/callables are checked by the real per-test binder;
    this validator does not pretend arbitrary Python composition is provable.
    """
    records = []
    builtins = {s.id: s for s in load_component_catalog()}
    for path, source in sources.items():
        tree = ast.parse(source)
        imported = {a.asname or a.name for n in tree.body if isinstance(n, ast.ImportFrom) for a in n.names}
        functions = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        for statement in tree.body:
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target] if isinstance(statement, ast.AnnAssign) else []
            if not any(isinstance(t, ast.Name) and t.id == 'VERIFIER_COMPONENTS' for t in targets):
                continue
            try:
                raw = ast.literal_eval(statement.value)
            except (ValueError, TypeError) as exc:
                raise ComponentExtensionError(f'{path}: VERIFIER_COMPONENTS must be literal wiring, not executable metadata') from exc
            for item in _declarations(raw).values():
                _validate_replacement(item, builtins)
                if item['symbol'] not in functions and item['symbol'] not in imported:
                    raise ComponentExtensionError(f'{path}: local component symbol {item["symbol"]!r} is neither defined nor imported')
                records.append({'file': path, **item})
    return records


def render_component_extension_guidance() -> str:
    return '''COMPOSABLE CONTRACT-LOCAL COMPONENTS
Keep every compatible existing component. Fill only the missing role, never
replace the whole testbench because one driver/adapter is unsupported.
In the owning test module declare literal VERIFIER_COMPONENTS records:
VERIFIER_COMPONENTS = [{"id": "local.custom_source", "component_type": "protocol_source_driver",
 "abi": "contract_component_v1", "symbol": "drive_custom",
 "dependencies": {"pack": "serialization.adapter.dense_tensor_pack"}}]
Use only compatible real catalog ids from the supplied API; this dependency is
an example for a custom source that still uses supported dense packing.
def drive_custom(context, components):
    ... # components['pack'](...) invokes the retained dependency
Import helper functions into the owning module. get_component_registry() gives
the per-test registry installed by @contract_coverage; use registry.call(id, ...).
Await/schedule async calls; call classes as factories and use the returned instance.
All catalog component types can be local: source/sink/memory/lifecycle drivers,
memory model, memory/serialization/evidence adapters, monitor, checker, coverage,
golden, stimulus, formula compiler and solver. Use a supplied ABI when it fits;
contract_component_v1(context, components) supports a novel call shape via an
explicit context mapping. dependencies maps aliases to builtin or local ids;
cycles, missing symbols and shadowing catalog ids are errors. Calls are audited,
but registration alone does not establish execution, correctness or coverage.
If a selected builtin of the SAME component_type is genuinely insufficient,
add replaces="<exact builtin id>" and reason="<specific frozen requirement it
cannot implement>" to that local declaration. Only that role is replaced; keep
all other required reuse. This is not builtin reuse credit or semantic approval:
execute the local component, retain its call evidence, and preserve every DUT
assertion/coverage obligation. Automatic pipeline monitors/checkers cannot be
replaced. Missing public observability is not repaired by an implementation claim.
Keep ordinary direct imports for required builtin reuse where practical. Never
copy an entire supported driver to change only packing: the AXI4, AXI4-Lite
and custom-MMIO read job helpers accept adapter=<preloaded adapter>. The
custom-MMIO write helper already accepts memory=<adapter>. AXI4-Lite also accepts
explicit bases. A custom adapter implements the retained driver's read/write,
address-mapping and output-decode methods; optional word_count(binding, dimensions)
owns a noncanonical physical length. OperationMemoryAdapter(memory=<store>)
reuses a compatible custom read/write byte store. Defaults remain unchanged.
Pure math/solver helpers marked dependency_callable may be called as libraries,
even when the automatic pipeline also uses them. That does not create automatic
assertion/coverage credit. Never replace or manually invoke pipeline-managed
assertions/monitors; local monitors
are additive. Do not edit the frozen contract or shared catalog to install a
contract-local implementation. An absent implementation is a Verifier task;
missing physical observability or unspecified math remains a contract gap.'''
