"""Validate a Debugger referral and turn it into ordinary Verifier findings."""

from collections.abc import Mapping

from ..feedback_to_debugger.builder import execution_failure_feedback


TARGET_CATEGORIES = {
    'CHECKER': 'INVALID_ASSERTION',
    'GOLDEN_MODEL': 'INVALID_GOLDEN_MODEL',
    'DRIVER': 'INVALID_STIMULUS_MAPPING',
    'TESTBENCH_INFRASTRUCTURE': 'TESTBENCH_INFRASTRUCTURE',
    'COVERAGE_PREDICATE': 'COVERAGE_DEFINITION',
    'COVERAGE_SAMPLING': 'COVERAGE_DEFINITION',
    'STIMULUS': 'MISSING_STIMULUS',
}
REPORT_SENTINELS = {'runtime_report_missing', 'invalid_runtime_report'}
COVERAGE_TARGETS = {'COVERAGE_PREDICATE', 'COVERAGE_SAMPLING'}


def verifier_repair_evidence(simulation):
    """Index measured records, coverage bins and diagnostic text by stable reference."""
    evidence = {}
    projected = execution_failure_feedback(simulation)
    for index, record in enumerate(projected.get('failure_evidence') or (), start=1):
        if isinstance(record, Mapping) and record.get('detail'):
            evidence[f'failure:{index}'] = {'observation': str(record['detail']), 'check_id': record.get('check')}
    coverage = simulation.get('functional_coverage') or {}
    misses = set(coverage.get('missing_bins', []))
    for bin_id, count in sorted({**dict.fromkeys(misses, 0), **coverage.get('bin_hits', {})}.items()):
        if bin_id in REPORT_SENTINELS:
            evidence[f'report:{bin_id}'] = {'observation': f'{bin_id}: {coverage.get("error", "")}'.rstrip(': ')}
        else:
            evidence[f'bin:{bin_id}'] = {'observation': f'Bin {bin_id} recorded {count} hits', 'hits': count}

    for label, report in [('log', projected), *(
        (f'module:{index}', entry) for index, entry in enumerate(projected.get('module_failures', []), start=1)
    )]:
        for stream in ('diagnostic', 'worker_error', 'stdout', 'stderr'):
            if isinstance(report.get(stream), str) and report[stream].strip():
                evidence[f'{label}:{stream}'] = {'log': report[stream]}
    return evidence


def _source_target(item, sources):
    from ..orchestration.instrumentation import (
        AUDIT_BEGIN_MARKER, AUDIT_END_MARKER, BEGIN_MARKER, END_MARKER,
    )

    path, line, snippet = (item[key] for key in ('path', 'line', 'source_line'))
    if path not in sources or type(line) is not int or line < 1:
        raise ValueError('Verifier finding must name an existing tests/ or reference/ file and line')
    lines = sources[path].splitlines()
    quote = (snippet or '').strip()
    if not quote:
        raise ValueError(f'Verifier finding source line does not match the approved artifact at {path}:{line}')
    if line > len(lines) or quote != lines[line - 1].strip():
        matches = [number for number, source in enumerate(lines, start=1) if source.strip() == quote]
        if len(matches) != 1:
            raise ValueError(f'Verifier finding source line does not match the approved artifact at {path}:{line}')
        line = matches[0]
    for begin, end in ((BEGIN_MARKER, END_MARKER), (AUDIT_BEGIN_MARKER, AUDIT_END_MARKER)):
        starts = [index for index, text in enumerate(lines, start=1) if text.strip() == begin]
        ends = [index for index, text in enumerate(lines, start=1) if text.strip() == end]
        if any(start <= line <= next((stop for stop in ends if stop >= start), len(lines)) for start in starts):
            raise ValueError('Verifier finding targets pipeline-generated source')
    return {'path': path, 'line': line, 'source_line': lines[line - 1]}


def _predicate_target(bin_id, operation_coverage):
    from ..operation.coverage.plan import canonical_operation_obligation_id

    for spec in operation_coverage:
        operation = spec['operation_name']
        for point in spec['coverpoints']:
            obligation = canonical_operation_obligation_id(operation, point['id'])
            for bin_spec in point['bins']:
                if f'{obligation}.{bin_spec["name"]}' == bin_id and 'predicate' in bin_spec:
                    return {'operation_name': operation, 'coverpoint_id': point['id'],
                            'bin_name': bin_spec['name'], 'field': 'predicate'}
    raise ValueError('Metadata target must name an existing operation coverage predicate')


def findings_from_debugger(items, *, simulation, sources, operation_coverage=()):
    """Ground the proposed edits in an actual report and the approved Verifier artifacts."""
    evidence = verifier_repair_evidence(simulation)
    findings = []
    seen = set()
    for item in items:
        kind, ref, check_id, bin_id = (item[key] for key in ('kind', 'evidence_ref', 'check_id', 'bin_id'))
        if kind not in TARGET_CATEGORIES or ref not in evidence:
            raise ValueError('Verifier finding has an unknown kind or simulation evidence reference')
        record = evidence[ref]
        observation = record.get('observation')
        if 'log' in record:
            quote = item['log_excerpt']
            if not quote or not quote.strip() or quote.strip() not in record['log']:
                raise ValueError('Verifier finding must cite an exact excerpt from its simulator log')
            observation = quote.strip()
        if bin_id is not None and f'bin:{bin_id}' not in evidence:
            raise ValueError('Verifier finding names a bin absent from the measured report')
        if ref.startswith('bin:') and ref != f'bin:{bin_id}':
            raise ValueError('Verifier finding bin ID does not match its evidence reference')
        if kind in COVERAGE_TARGETS and bin_id is None and not (
            kind == 'COVERAGE_SAMPLING' and not ref.startswith('bin:')
        ):
            raise ValueError('Verifier coverage finding must identify its measured bin')
        category = TARGET_CATEGORIES[kind]
        if kind == 'STIMULUS':
            if bin_id is None:
                if not ref.startswith(('failure:', 'log:', 'module:')):
                    raise ValueError('Stimulus without a bin must cite an actual execution failure or diagnostic')
                category = 'INVALID_STIMULUS_MAPPING'
            elif (evidence[f'bin:{bin_id}'].get('hits') != 0
                  or any(f'report:{sentinel}' in evidence for sentinel in REPORT_SENTINELS)):
                raise ValueError('Missing-stimulus finding must identify a measured unhit bin')

        if item['path'] is None:
            if kind != 'COVERAGE_PREDICATE' or item['line'] is not None or item['source_line'] is not None:
                raise ValueError('Only an operation coverage predicate may use a metadata-only target')
            target = _predicate_target(bin_id, operation_coverage)
        else:
            target = _source_target(item, sources)
        if check_id is not None and check_id != record.get('check_id') and f'[{check_id}]' not in sources.get(item['path'], ''):
            raise ValueError('Verifier finding check ID is absent from the cited failure and target source')
        if not item['diagnosis'].strip() or not item['recommended_change'].strip():
            raise ValueError('Verifier finding requires a diagnosis and a concrete recommended change')
        identity = (kind, item['path'], item['line'], check_id, bin_id)
        if identity in seen:
            raise ValueError('Duplicate Verifier finding for the same target')
        seen.add(identity)
        findings.append({
            'category': category, 'target_kind': kind, 'target': target,
            'check_id': check_id or record.get('check_id'), 'bin_id': bin_id,
            'requirement': 'Repair the independently diagnosed Verifier-owned defect under the frozen contract',
            'evidence_ref': ref, 'evidence': observation,
            'debugger_diagnosis': item['diagnosis'], 'recommended_change': item['recommended_change'],
        })
    return findings
