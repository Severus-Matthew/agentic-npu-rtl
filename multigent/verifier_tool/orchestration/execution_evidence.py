"""Recover failed background tasks from simulator-owned xUnit evidence.

Some cocotb child-task exceptions terminate a test before its decorator can
record the failure. Preserve these failures without guessing RTL/TB blame or
counting every AssertionError as a checker violation. No generated code is run.
"""
from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from .failure_reporting import exception_role, reusable_stimulus_frame, source_assertion_feature

_FRAME = re.compile(r'^[ \t|]*File "([^"\n]+)", line (\d+), in ([^\n]+)', re.MULTILINE)
_GROUP_BOUNDARY = re.compile(r'^[ \t|+]*(?:-+\+)*-+\s+\d+\s+-+[ \t]*$', re.MULTILINE)
_LEAF_ERROR = re.compile(r'^[ \t|]*([A-Za-z_][\w.]*):[ \t]*(.*)$', re.MULTILINE)


def _exception_leaves(failure):
    """Preserve separate ExceptionGroup failures and their own traceback roles."""
    trace=failure.text or ''
    exception=failure.get('type','UnknownException')
    if exception.rsplit('.',1)[-1] not in {'ExceptionGroup','BaseExceptionGroup'}:
        return [(exception,failure.get('message') or '',trace)]
    leaves=[]
    for section in _GROUP_BOUNDARY.split(trace)[1:]:
        errors=list(_LEAF_ERROR.finditer(section))
        if not errors:
            continue
        last=errors[-1]
        kind=last.group(1).rsplit('.',1)[-1]
        if kind in {'ExceptionGroup','BaseExceptionGroup'}:
            continue
        leaves.append((kind,last.group(0).strip(' |\t'),section))
    return leaves or [(exception,failure.get('message') or '',trace)]


def _roles(path: Path) -> dict:
    try:
        tree = ast.parse(path.read_text())
        candidates = [n for n in tree.body if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == 'CONTRACT_EXECUTION_ROLES' for t in n.targets)]
        if len(candidates) != 1:
            return {}
        value = ast.literal_eval(candidates[0].value)
        return value if isinstance(value, dict) and all(isinstance(k,str) and v in {'assertion','stimulus','coverage'} for k,v in value.items()) else {}
    except (OSError, ValueError, SyntaxError, TypeError):
        return {}


def recover_xunit_failures(path: Path, known_records: list, test_sources: Mapping[str, Path]) -> list[dict]:
    try:
        cases = ET.parse(path).getroot().findall('.//testcase')
    except (OSError, ET.ParseError):
        return []  # Existing runner handles missing/malformed xUnit as an error.
    counts = Counter(c.get('name') for c in cases)
    sources = {name:p.resolve() for name,p in test_sources.items()}
    recovered = []
    for case in cases:
        failure = case.find('failure')
        if failure is None:
            failure = case.find('error')
        if failure is None:
            continue
        name, module = case.get('name', 'unknown_test'), case.get('classname', '')
        source = sources.get(module)
        for exception,message,trace in _exception_leaves(failure):
            known = [r for r in known_records if r.get('test') == name
                     and (counts[name] == 1 or (source and r.get('file') == str(source)))
                     and message and (message in r.get('detail','') or r.get('detail','')
                                      and r['detail'] in message)]
            if known:
                continue
            frames = [{'file':m.group(1), 'line':int(m.group(2)), 'function':m.group(3).strip()}
                      for m in _FRAME.finditer(trace)]
            owned = [f for f in frames if source is not None and Path(f['file']).is_absolute()
                     and Path(f['file']).resolve() == source]
            role = exception_role(owned, _roles(source) if source else {}, None)
            direct_feature=(source_assertion_feature(source,owned[-1]['line'])
                            if exception=='AssertionError' and owned and frames[-1] is owned[-1] else None)
            if direct_feature and role=='stimulus':
                role='configuration' if direct_feature=='verifier.configuration_precondition' else 'assertion'
            if role == 'unknown' and reusable_stimulus_frame(frames):
                role = 'stimulus'
            kind = ('STIMULUS_BLOCKED' if role == 'stimulus' else 'CHECKER_VIOLATION'
                    if role == 'assertion' and exception == 'AssertionError' else 'EXECUTION_ERROR')
            location = (owned or frames or [{}])[-1]
            recovered.append({'test':name, 'test_module':module, 'check':direct_feature or 'runtime.unrecorded_test_exception',
                'origin':'xunit_execution_fallback', 'failure_role':role, 'failure_kind':kind,
                'exception_type':exception, 'detail':message or trace[-4000:],
                'direct_annotated_assertion':bool(direct_feature),
                'file':location.get('file'), 'line':location.get('line'), 'function':location.get('function'),
                'owned_frames':owned, 'traceback_frames':frames[-24:], 'results_xml':str(path),
                'related_signal_names':[], 'current_snapshot':{}, 'recent_snapshots':[]})
    return recovered


def reconcile_xunit_failures(coverage: Mapping, path: Path, test_sources: Mapping[str,Path]) -> dict:
    result = deepcopy(dict(coverage))
    records = list(result.get('failure_records', []))
    recovered = recover_xunit_failures(path, records, test_sources)
    if not recovered:
        return result
    result['failure_records'] = records + recovered
    for record in recovered:
        key = 'assertion_failures' if record['failure_kind'] == 'CHECKER_VIOLATION' else 'execution_failures'
        result.setdefault(key, []).append(f"{record['check']}: {record['detail']}")
    result['xunit_recovered_failure_count'] = len(recovered)
    result['status'] = 'FAIL'
    return result
