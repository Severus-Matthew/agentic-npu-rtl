"""Curated, source-bound usage and repair retrieval.

Selection is advice only: it neither resolves ownership nor changes obligations.
"""
from __future__ import annotations

import ast
from collections import Counter
from copy import deepcopy
import importlib
import inspect
import json
from pathlib import Path, PurePosixPath
import re

import yaml
from .mutation_lessons import select_mutation_lessons
from .repair import numeric_call_sites, select_repair_patterns

ROOT = Path(__file__).resolve().parent
REVIEW_KEYS = ('deterministic_validation_review', 'semantic_validation_review', 'assertion_definition_review')
_INSPECTED_API_USE_LIMIT = 'Exact imported API only. This describes mechanics, not the cause of the current failure.'
AXI4_RESPONDER = 'multigent.verifier_tool.protocol.stimulus.drivers.axi4_outstanding.serve_axi4_protocol_transactions'
EXAMPLES = {
    'usage.ready_valid_stall': dict(domain='protocol', behavior='stall', files=['stall.py'],
        covers='Concurrent driver/collector, pre-edge capture, VALID/payload stability and observed completed stall lengths.',
        limits='Single clock, ordinary active-high ready/valid and no reset during capture. Does not prove phase ordering, CDC, abort, output math or memory layout.'),
    'usage.reset_job_completion': dict(domain='lifecycle', behavior='reset_job', files=['stall.py', 'reset_job.py'],
        covers='Observed reset epochs, accepted job inputs, output retirement and one later completion pulse.',
        limits='One synchronous active-high reset epoch, one frame and one-cycle done after retirement. Not abort, sticky status, CDC or arbitrary command acceptance.'),
    'solver.explicit_reduction': dict(domain='operation', behavior='reduction', files=['stall.py', 'reduction.py', 'operation.py'],
        covers='Z3 witness decoding, independent Python golden/prefix trace, actual accepted inputs, output comparison and target classification.',
        limits='Signed dot product, exact products and wrap at every add. No scale, rounding, saturation, packing or multi-job association. Rebuild all arithmetic stages for another operation.'),
    'usage.axi4_read_id_order': dict(
        domain='protocol', behavior='axi4_id_order', files=['axi4_read_id_order.py'],
        profiles={'axi4'}, apis=(AXI4_RESPONDER,),
        covers='Match accepted AXI4 reads and beat payloads by RID and issue order within each ID. Exercise legal reordering across IDs.',
        limits='Read-only, aligned 32-bit INCR bursts with bound ARID/RID, disjoint addresses and distinguishable data. Writes, narrow transfers, other burst types and reset need their own cases.',
        bindings={'group': 'Compiled DUT-manager AXI4 group with read_address and read_data channels. Bind the actual clock, AR fields, R fields and ready/valid signals.'},
        returns='run returns observed read requests, response handshakes and responder progress.',
        integration_work=[
            'Issue contract-legal directed reads with two IDs and more than one request on one ID, without waiting for a response between requests.',
            'Populate expected words independently of the received RID and data. Correlate within each ID, then classify an observed cross-ID reorder using the frozen coverage rule.',
        ],
        rebind=['AR/R field and clock bindings', 'legal burst geometry and addresses', 'request source and expected data', 'progress bounds and required scenarios'],
    ),
}
TRACE_PATTERNS = {
    'usage.observed_phase_progress': {
        'behaviors': {'phase', 'reset_job'},
        'domains': {'lifecycle'},
        'symbol': 'drive_after_observed_phase',
        'helps': 'Wait for a settled public prerequisite before driving its corresponding event. Bound the wait and preserve the event/phase ordering.',
        'does_not_solve': 'The contract must supply the phases, drive edges, time bounds, reset epochs and progress conditions.',
    },
    'usage.independent_completed_payload': {
        'behaviors': {'payload_compare', 'reduction'},
        'domains': {'operation', 'protocol'},
        'symbol': 'check_completed_payloads',
        'helps': 'Associate real accepted inputs and completed payloads by public identity. Compute expected values independently and reject changed payload even when control is correct.',
        'does_not_solve': 'This is a one-result-per-job trace check. Supply the contract-specific golden, readback mapping, epoch, arithmetic, and tolerance.',
    },
}

# Exact public identities, not suffix/name matches. Imports are tool-owned.
APIS = {
    'multigent.verifier_tool.protocol.assertion.assertion_checkers.check_stall_stability': ('stall', 'dict mapping completed obligation IDs to observed stall lengths; state retains unfinished presentations and invalid VALID/payload changes raise AssertionError'),
    'multigent.verifier_tool.capture_public_port_trace': ('capture', 'dict with flat cycle_trace snapshots, stimulus_result and sampling diagnostics'),
    'multigent.verifier_tool.capture_protocol_event_trace': ('capture', 'dict: cycle_trace=[{cycle,signals,events}], transaction_trace=[{cycle,event,signals,outstanding_before,outstanding_after}], stimulus_result, observation_clock, sampling'),
    'multigent.verifier_tool.protocol.evidence.capture_protocol_event_traces': ('capture', 'dict keyed by caller binding name; each value has the singular capture schema. Domain cycle indices are not a shared timeline.'),
    'multigent.verifier_tool.drive_protocol_transfers': ('transfer', 'list of accepted beat dictionaries; these are driven values, not independent captured DUT input evidence'),
    'multigent.verifier_tool.drive_protocol_event_transactions': ('transfer', 'list of accepted driven-field dictionaries. Contract source_drive supplies presented/idle/post_accept assignments and acceptance/completion expressions; this return does not replace independently captured input evidence.'),
    'multigent.verifier_tool.collect_protocol_transfers': ('transfer', 'list of accepted beat dictionaries keyed by channel field aliases; count or until_last is required'),
    'multigent.verifier_tool.check_transaction_completion_payloads': ('completion', 'dict with passed:bool, errors:list[str], accepted_count, completion_count, pending_count, checked_payload_count; test result["passed"], not int(result)'),
    'multigent.verifier_tool.partition_reset_epochs': ('reset_job', 'dict with epochs, unscoped_prefix, incomplete_reset_trace, reset_signal, reset_active_value; each epoch has cycle_trace and active_cycle_trace'),
    'multigent.verifier_tool.OperationSolverDAG': ('reduction', 'instance; generate returns SolverWitnessResult (status, inputs, stimulus, reason, attempts), classify returns a set of bin names'),
    AXI4_RESPONDER: ('axi4_id_order', 'dict with read_requests, read_responses, write_requests, write_data, write_responses and progress. Responses are accepted wire handshakes.'),
}
ALIASES = {
    'multigent.verifier_tool.protocol.evidence': ('capture_protocol_event_trace', 'capture_protocol_event_traces'),
    'multigent.verifier_tool.orchestration.evidence': ('capture_public_port_trace',),
    'multigent.verifier_tool.orchestration.epochs': ('partition_reset_epochs',),
    'multigent.verifier_tool.protocol.stimulus.cocotb': ('drive_protocol_transfers', 'collect_protocol_transfers', 'drive_protocol_event_transactions'),
    'multigent.verifier_tool.protocol.components.ready_valid.driver': ('drive_protocol_transfers', 'collect_protocol_transfers', 'drive_protocol_event_transactions'),
    'multigent.verifier_tool.protocol.assertion.completion_payload': ('check_transaction_completion_payloads',),
    'multigent.verifier_tool.operation.stimulus.solver_dag': ('OperationSolverDAG',),
}


def behavior(value):
    text = json.dumps(value, default=str).lower().replace('_', ' ')
    # Specific semantics dominate generic reset/error vocabulary.
    for name, pattern in [('cdc', r'\bcdc\b|clock.cross|cross.domain|synchroniz'),
                          ('abort', r'abort|cancel'), ('phase', r'phase|setup.then.access'),
                          ('stall', r'stall|backpressure|back.pressure|stability'),
                          ('reduction', r'dot.product|matmul|matrix.multiply|\bfir\b|convol|reduction|accumulat|overflow'),
                          ('reset_job', r'reset|completion|complete|job|done')]:
        if re.search(pattern, text):
            return name
    return None


def _diagnostic_text(value):
    """Use concrete failure records before generic repair instructions or bins."""
    if isinstance(value, dict):
        for key in ('failure_evidence', 'failure_records'):
            if value.get(key):
                records = value[key]
                if isinstance(records, list):
                    return ' '.join(str(r.get('detail', '')) for r in records if isinstance(r, dict))
        if isinstance(value.get('detail'), str):
            return value['detail']
        for key in ('simulation', 'runtime_evidence'):
            if text := _diagnostic_text(value.get(key)):
                return text
    return ''


def _trace_behaviors(subject, diagnostic):
    """Match independent implementation steps without appending a whole flow."""
    text = json.dumps(subject['meaning'], default=str).lower().replace('_', ' ')
    if diagnostic:
        text = diagnostic.lower().replace('_', ' ')
    result = set()
    if re.search(r'(?:wait(?:ing)? for (?:state|phase)|startup .{0,30}state|phase order|state transition|prerequisite phase|retire.{0,20}phase)', text):
        result.add('phase')
    if not diagnostic and subject['domain'] == 'lifecycle' and re.search(r'current state|exported .{0,15}state|public .{0,25}state', text) and re.search(r'transitions?|state machine|next state', text):
        result.add('phase')
    if re.search(r'(?:golden|oracle|expected.{0,40}(?:output|result|payload)|(?:payload|lane\d*|digest|parity|numeric(?:al)?|result).{0,25}mismatch|result comparison)', text):
        result.add('payload_compare')
    if not diagnostic and subject['domain'] == 'operation' and re.search(r'\bmatmul\b|matrix multiplication|numerical result|result column writeback', text):
        result.add('payload_compare')
    return result


def _trace_card(identity, rule):
    path = ROOT / 'examples' / 'trace_patterns.py'
    source = path.read_text()
    function = next(node for node in ast.parse(source).body
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == rule['symbol'])
    return {
        'id': identity,
        'kind': 'partial_usage_example',
        'helps': rule['helps'],
        'does_not_solve': rule['does_not_solve'],
        'python_source': ast.get_source_segment(source, function),
    }


def _api(identity):
    module, _, name = identity.rpartition('.')
    return getattr(importlib.import_module(module), name)


def api_card(identity):
    obj = _api(identity)
    card = {'id': identity, 'kind': 'inspected_api_contract',
        'import': 'from ' + identity.rpartition('.')[0] + ' import ' + identity.rpartition('.')[2],
        'signature': str(inspect.signature(obj)), 'returns': APIS[identity][1],
        'documentation': inspect.getdoc(obj),
        'use_limit': _INSPECTED_API_USE_LIMIT}
    if identity.endswith('check_transaction_completion_payloads'):
        card['access_example'] = 'report = check_transaction_completion_payloads(transaction_trace, expected_payloads, payload_signal)\nassert report["passed"], report["errors"]'
    if identity.endswith('capture_protocol_event_trace'):
        card['access_example'] = 'evidence = await capture_protocol_event_trace(dut, profile, transaction, scenario())\nfor record in evidence["transaction_trace"]:\n    event, actual_signals = record["event"], record["signals"]'
    if identity.endswith('OperationSolverDAG'):
        card['methods'] = {name: {'signature': str(inspect.signature(getattr(obj, name))),
            'documentation': inspect.getdoc(getattr(obj, name))} for name in ('generate', 'classify', 'solve')}
    return card


def _technical_feedback(context):
    keys = ('findings', 'already_addressed_findings', 'validator_error', 'patch_validation_error', 'runtime_evidence',
            'missing_bins', 'missing_bin_definitions', 'solver_reachability')
    result = {}
    active = next((name for name in REVIEW_KEYS
                   if isinstance(context.get(name), dict)), None)
    for name in ([active] if active else []) + ['coverage_closure_review']:
        source = context.get(name)
        if isinstance(source, dict):
            result[name] = {key: deepcopy(source[key]) for key in keys if key in source}
    return result


def _source_sites(draft, feedback):
    """Find source sites and resolve imports without executing candidate code."""
    from multigent.verifier_tool.orchestration.source_origin import ImportedAPIs
    functions = set()
    failed_tests = set()
    def frames(value):
        if isinstance(value, dict):
            if isinstance(value.get('function'), str):
                functions.add(value['function'])
            for key, item in value.items():
                if key in ('failure_evidence', 'failure_records') and isinstance(item, list):
                    failed_tests.update(
                        row['test'] for row in item
                        if isinstance(row, dict) and isinstance(row.get('test'), str)
                    )
                frames(item)
        elif isinstance(value, list):
            for item in value: frames(item)
    frames(feedback)
    sources = [
        (item, f"{owner}/{PurePosixPath(item.get('path', '')).name}")
        for field, owner in (('reference_files', 'reference'), ('test_files', 'tests'))
        for item in (draft or {}).get(field, [])
    ]
    basenames = Counter(PurePosixPath(source).name for _, source in sources)
    sites = []
    for item, source in sources:
        try:
            tree = ast.parse(item['content'])
        except (SyntaxError, KeyError, TypeError):
            continue
        origins = ImportedAPIs(tree)
        numeric_sites = numeric_call_sites(tree)
        for node in ast.walk(tree):
            call = isinstance(node, ast.Call)
            if not call and not (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)):
                continue
            owner = node
            while owner in origins.parents and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                owner = origins.parents[owner]
            if functions and getattr(owner, 'name', None) not in functions:
                continue
            identity = origins.resolve(node.func, node) if call else None
            module, _, name = (identity or '').rpartition('.')
            if identity == 'multigent.verifier_tool.protocol.components.axi4.driver.serve_axi4_protocol_transactions':
                identity = AXI4_RESPONDER
            elif identity not in APIS and name in ALIASES.get(module, ()):
                identity = 'multigent.verifier_tool.' + name
            if identity or not call:
                source_kind = {'call': ast.unparse(node)} if call else {
                    'attribute_path': f'{node.value.attr}.{node.attr}' if isinstance(node.value, ast.Attribute) else node.attr
                }
                sites.append({'api': identity, 'function': getattr(owner, 'name', None),
                    'line': node.lineno, 'end_line': node.end_lineno, 'source': source,
                    **source_kind,
                    'unique_basename': basenames[PurePosixPath(source).name] == 1,
                    'numeric_sites': numeric_sites.get(node, {})})
    if not functions and failed_tests:
        # Some contract monitors can name the failed test without an owned frame.
        # Scope API advice only when every reported test maps to an owned call.
        test_sites = [site for site in sites if site['function'] in failed_tests
                      and site['source'].startswith('tests/')]
        if failed_tests <= {site['function'] for site in test_sites if site['api'] in APIS}:
            return test_sites
    return sites


def retrieve_support(context, *, draft=None):
    """Return one material table plus per-request references and explicit gaps."""
    architecture = context.get('frozen_architecture', {}).get('architecture_contract', {})
    interface = context.get('frozen_architecture', {}).get('interface_contract', {})
    declared_profiles = {str(value).lower().replace('-', '_') for value in
        [interface.get('protocol'), *[channel.get('protocol_profile') for channel in interface.get('channels', [])]] if value}
    channel_protocols = {'ready_valid', 'ready_valid_stream', 'axi4', 'axi_lite', 'axi4_lite', 'axis', 'axi_stream'}
    incompatible_transport = bool(declared_profiles and not declared_profiles & channel_protocols)
    feedback = _technical_feedback(context)
    repair = bool(feedback)
    if draft is None:
        draft = next((context[key].get('previous_verifier_output') for key in
            REVIEW_KEYS
            if isinstance(context.get(key), dict)), None)
    sites = _source_sites(draft, feedback) if repair else []
    calls = [site for site in sites if site['api'] in APIS]
    from .relevance import positive_search_semantics
    subjects = [{'id': request['id'], 'domain': request['domain'],
                 'meaning': positive_search_semantics(request.get('semantics', {})),
                 'required_observations': request.get('required_observations', [])}
                for request in architecture.get('verification_extensions', [])]
    subjects += [{'id': 'operation:' + str(op.get('name')), 'domain': 'operation',
                  'meaning': [op.get('kind'), op.get('semantics'), op.get('features')]}
                 for op in architecture.get('operations', [])]
    scope = context.get('verifier_generation_scope', {}).get('domain')
    if scope:
        subjects = [subject for subject in subjects if subject['domain'] == scope]
    if repair:
        # Current evidence replaces the initial behavioral query. Requirements
        # remain in the ordinary worklist, not repeated as the repair search.
        subjects = [{'id': 'current_diagnostic', 'domain': None, 'meaning': feedback}]
    materials, links, incidents = {}, [], []
    lesson_ids = set()
    for subject in subjects:
        primary = next((feedback[name] for name in REVIEW_KEYS if feedback.get(name)), subject['meaning']) if repair else subject['meaning']
        focus = behavior(primary)
        diagnostic = _diagnostic_text(primary) if repair else ''
        query = (diagnostic or json.dumps(subject['meaning'], default=str)).lower().replace('_', ' ')
        if ('axi4' in declared_profiles and subject['domain'] in (None, 'protocol')
                and focus not in {'cdc', 'abort', 'phase'}
                and re.search(r'\brid\b|\barid\b|\breads?\b', query)
                and re.search(r'\boutstanding\b|out.of.order|reorder|\brid\b|\bid\b.{0,30}(?:order|match|correlat)|(?:order|match|correlat).{0,30}\bid\b', query)):
            focus = 'axi4_id_order'
        trace_behaviors = _trace_behaviors(subject, diagnostic)
        if repair:
            incidents = select_repair_patterns(
                context.get('frozen_architecture', {}), primary, sites, draft=draft,
            )
            if 'typeerror' in query or 'exception type' in query and 'dict' in query:
                focus = 'api_shape'
            elif 'payload_compare' in trace_behaviors:
                focus = 'payload_compare'
            elif 'phase' in trace_behaviors:
                focus = 'phase'
            elif calls and ('completion' in query or 'completed' in query) and any(
                    APIS[row['api']][0] == 'capture' for row in calls):
                focus = 'capture'
        selected, remaining = [], []
        for identity, example in EXAMPLES.items():
            if example['behavior'] != focus or (example.get('profiles') and not declared_profiles & example['profiles']):
                continue
            if subject['domain'] and subject['domain'] != example['domain']: continue
            if incompatible_transport:
                continue
            if focus == 'reduction' and not re.search(
                    r'dot.product|matmul|matrix.multiply|\bfir\b|convol|reduction|accumulat',
                    json.dumps(subject['meaning'], default=str).lower()):
                continue
            material = {'id': identity, 'kind': 'usage_example_not_incident',
                'helps': example['covers'], 'does_not_solve': example['limits'],
                'label': 'Reusable API usage example',
                'authority': 'Example functions are not code-owned components or a replacement frozen contract.',
                'example_bindings': {'clock': 'clk', 'source': {'direction': 'input', 'valid': 'iv', 'ready': 'ir', 'fields': {'a': 'a', 'b': 'b'}},
                    'sink': {'direction': 'output', 'valid': 'ov', 'ready': 'ordy', 'fields': {'result': 'result'}},
                    'scope': 'Validation fixture names only. Bind the frozen DUT ports/roles instead of renaming or replacing its interface.'},
                'returns': 'run returns a dict with evidence and observed coverage; stall adds completed_lengths, reset/job adds epochs, operation adds solve_status, accepted, expected, actual and golden_trace.',
                'integration_work': [
                    'Adapt example-owned functions into your owned sources; retain calls to applicable public tool APIs.',
                    'Map observed measurements to exact frozen assertion/coverage IDs and thresholds; example bin names add no requirements.',
                    'Use the ordinary checked-job recorder with actual accepted I/O and independent expected results. Synthetic controls award no DUT coverage.',
                    'Complete native command/reset/error handling and persistent extra-output observation required by the contract.'],
                'rebind': ['handshake semantics, signal roles and sampling phase',
                    'reset polarity/timing and job boundaries', 'layout, packing and addresses',
                    'arithmetic DAG, rounding, overflow and saturation'],
                'python_source_refs': example['files']}
            for key, target in (('bindings', 'example_bindings'), ('returns', 'returns'),
                                ('integration_work', 'integration_work'), ('rebind', 'rebind')):
                if key in example:
                    material[target] = example[key]
            # Source files shared by multiple examples are emitted only once.
            materials[identity] = material
            selected.append(identity)
        if not selected:
            remaining.append('No executed complete usage pattern for this behavior. Preserve requirements and implement the residual with existing APIs/local extensions.')
            if incompatible_transport:
                remaining.append('The ready/valid example flow does not match the declared protocol. Reuse only compatible API mechanics; implement the actual transport and observation adapter.')
            if focus in {'phase', 'cdc', 'abort'}:
                remaining.append({'phase': 'Implement the actual phase state machine and legal/illegal transitions.',
                    'cdc': 'Implement cross-domain request/response identity, ordering and reset disposition; local cycle indices are not global time.',
                    'abort': 'Implement acceptance/abort boundaries, pending-result disposition and recovery from the frozen policy.'}[focus])
        # A native FSM or memory interface can reuse these individual trace
        # steps even when no complete ready/valid example applies.
        if not repair:
            if subject['domain'] == 'operation' and focus == 'reduction':
                trace_behaviors.add('reduction')
            if subject['domain'] == 'lifecycle' and focus == 'reset_job' and not selected:
                trace_behaviors.add('reset_job')
        for identity, rule in TRACE_PATTERNS.items():
            if subject['domain'] and subject['domain'] not in rule['domains']:
                continue
            if trace_behaviors & rule['behaviors']:
                if identity not in materials:
                    materials[identity] = _trace_card(identity, rule)
                selected.append(identity)
        signals = {s.get('role') for s in interface.get('signals', [])}
        if focus in {'stall', 'reduction'} and not {'valid', 'ready'} <= signals:
            remaining.append('Example transport binding is partial: no proven source/sink ready/valid roles. Supply the actual protocol adapter/driver; do not substitute the example interface.')
        if sum(signal.get('role') == 'clock' for signal in interface.get('signals', [])) > 1 and selected:
            remaining.append('The complete flow example is single-clock; bind one applicable domain or implement cross-domain transport and correlation separately.')
        api_ids = {row['api'] for row in calls}
        if not repair:
            api_ids = {identity for identity, (purpose, _) in APIS.items()
                       if purpose == focus or (purpose == 'capture' and focus in {'phase', 'cdc', 'abort'})}
            if subject['domain'] == 'operation':
                # Accurate solver mechanics remain useful without pretending
                # that an unrelated mathematical example implements this DAG.
                api_ids.add('multigent.verifier_tool.OperationSolverDAG')
            for identity in selected:
                if identity in EXAMPLES:
                    api_ids.update(EXAMPLES[identity].get('apis', (
                        'multigent.verifier_tool.capture_public_port_trace',
                        'multigent.verifier_tool.drive_protocol_transfers',
                        'multigent.verifier_tool.collect_protocol_transfers',
                    )))
            if focus == 'cdc':
                api_ids = {'multigent.verifier_tool.protocol.evidence.capture_protocol_event_traces'}
            elif focus in {'phase', 'abort'}:
                api_ids.discard('multigent.verifier_tool.protocol.evidence.capture_protocol_event_traces')
            if incompatible_transport and focus in {'stall', 'reset_job', 'reduction'}:
                api_ids.add('multigent.verifier_tool.capture_protocol_event_trace')
        for identity in sorted(api_ids):
            materials[identity] = api_card(identity)
            selected.append(identity)
        lesson_query = diagnostic or subject['meaning']
        if repair and isinstance(primary, dict):
            addressed = set(primary.get('already_addressed_findings') or ())
            diagnoses = [
                finding['debugger_diagnosis']
                for index, finding in enumerate(primary.get('findings') or ())
                if index not in addressed and isinstance(finding, dict)
                and finding.get('target_kind') and finding.get('evidence_ref')
                and isinstance(finding.get('debugger_diagnosis'), str)
            ]
            if diagnoses:
                lesson_query = [diagnostic, *diagnoses]
        for lesson in select_mutation_lessons(
            context.get('frozen_architecture', {}), subject['domain'], lesson_query,
        ):
            identity = lesson['id']
            if identity not in lesson_ids and len(lesson_ids) >= 4:
                continue
            lesson_ids.add(identity)
            materials[identity] = lesson
            selected.append(identity)
        links.append({'request': subject['id'], 'behavior': focus, 'material_refs': selected,
            'remaining_work': remaining, 'api_applicability': 'Exact API descriptions require the documented input/output binding. Similar custom names establish no API identity.'})
    files = sorted({file for identity in materials if identity in EXAMPLES for file in EXAMPLES[identity]['files']})
    return {'phase': 'repair' if repair else 'initial', 'materials': materials,
        'shared_python_sources': {file: (ROOT / 'examples' / file).read_text() for file in files},
        'request_links': links, 'diagnostic_basis': feedback,
        'resolved_calls': [{key: call[key] for key in ('api', 'function', 'line', 'call')} for call in calls],
        'incident_matches': incidents,
        'incident_note': 'Apply repair patterns only to the matching expression and preserve the frozen contract.'}


def render_support(context, *, draft=None):
    from multigent.verifier_tool.prompt_context import artifact_feedback_for_prompt
    result = retrieve_support(context, draft=draft)
    # Feedback is already supplied by the normal pipeline. Retain its search
    # interpretation and calls, but do not send the same large evidence twice.
    result.pop('diagnostic_basis')
    shared_guidance = {}
    for card in result['materials'].values():
        if card['kind'] == 'inspected_api_contract' and card.get('use_limit') == _INSPECTED_API_USE_LIMIT:
            shared_guidance['inspected_api_use_limit'] = card.pop('use_limit')
    return 'RETRIEVED IMPLEMENTATION SUPPORT\n' + yaml.safe_dump(
        artifact_feedback_for_prompt({**shared_guidance, **result}), sort_keys=False, default_flow_style=False).rstrip()
