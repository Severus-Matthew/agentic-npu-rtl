"""Source-bound illegal-route diagnostics; never completed or fabricated PPA."""
import json
from pathlib import Path
import re

from .vivado import digest, routing_state


def _safe_file(bundle, name):
    path = bundle/name
    if Path(name).is_absolute() or path.is_symlink() or not path.resolve().is_relative_to(bundle.resolve()) or not path.is_file():
        raise ValueError('Unsafe/missing synthesis evidence: ' + name)
    return path


def _manifest(result):
    bundle = Path(result['bundle']).resolve()
    path = _safe_file(bundle, 'manifest.json')
    if digest(path) != result['manifest_sha256']:
        raise ValueError('Synthesis manifest changed before repair')
    manifest = json.loads(path.read_text())
    for name, expected in manifest['files'].items():
        if digest(_safe_file(bundle, name)) != expected:
            raise ValueError('Synthesis input changed before repair: ' + name)
    return bundle, manifest


def capture_failure(result):
    legacy = (result.get('status') == 'REPORT_INCOMPLETE'
              and result.get('error') == 'Cannot establish complete error-free routing')
    if result.get('status') != 'ROUTING_FAILED' and not legacy:
        return None
    if result.get('metrics') is not None:
        raise ValueError('Illegal routing cannot provide completed PPA metrics')
    bundle, manifest = _manifest(result)
    for name in ('route_status.rpt', 'timing.tsv'):
        if digest(_safe_file(bundle, name)) != result.get('reports', {}).get(name):
            raise ValueError('Routing status report changed before repair: ' + name)
    route = routing_state(bundle)
    if route == {'routed_fully': '1', 'routing_errors': '0'}:
        raise ValueError('Routing failure lacks an explicitly illegal route')
    reports, excerpts, errors = {}, {}, []
    diagnostics = ('route_status.rpt', 'pre_route_critical_paths.rpt', 'pre_route_utilization.rpt')
    for name in ('timing.tsv', 'vivado.log', 'stdout.log', 'stderr.log', *diagnostics):
        if (bundle/name).is_file():
            path = _safe_file(bundle, name)
            reports[name] = digest(path)
            raw = path.read_text(errors='replace')
            errors.extend(line.strip() for line in raw.splitlines()
                          if re.match(r'^\s*(ERROR|FATAL|CRITICAL WARNING):', line))
            if name in diagnostics:
                excerpts[name] = {'text': raw[:12000], 'truncated': len(raw) > 12000,
                                  'scope': 'ILLEGAL_ROUTE_DIAGNOSTIC_ONLY; not completed PPA'}
    return {'phase': 'SYNTHESIS', 'status': result['status'],
        'failure_class': 'IMPLEMENTATION_ROUTING_FAILURE', 'bundle': str(bundle),
        'manifest_sha256': result['manifest_sha256'], 'reports': reports,
        'rtl_hashes': {name[4:]: sha for name, sha in manifest['files'].items() if name.startswith('rtl/')},
        'errors': ['Vivado routing failed: ' + ', '.join(f'{k}={v}' for k, v in route.items())] + list(dict.fromkeys(errors))[:39],
        'routing_state': route, 'diagnostic_excerpts': excerpts,
        'repair_hint': 'Diagnose the measured congestion and failing path families. Localize or stage collection/mux or high-fanout control networks only where supported by evidence. Preserve arithmetic, engines, outputs, clock, interfaces and contractual latency/throughput. Every repair requires fresh full regression and Vivado. Illegal-route timing is diagnostic only.',
        'scope': 'Implementation failure, not functional verification or completed PPA'}


def validate_failure(failure, current_rtl=None):
    if failure.get('phase') != 'SYNTHESIS' or failure.get('failure_class') != 'IMPLEMENTATION_ROUTING_FAILURE':
        raise ValueError('Missing routing failure evidence')
    bundle, manifest = _manifest(failure)
    expected = {name[4:]: sha for name, sha in manifest['files'].items() if name.startswith('rtl/')}
    if not expected or failure.get('rtl_hashes') != expected:
        raise ValueError('Routing failure RTL provenance differs')
    for name, sha in failure['reports'].items():
        if digest(_safe_file(bundle, name)) != sha:
            raise ValueError('Synthesis diagnostic report changed: ' + name)
    if current_rtl is not None:
        import hashlib
        if {name: hashlib.sha256(value.encode()).hexdigest() for name, value in current_rtl.items()} != expected:
            raise ValueError('Current RTL differs from failed synthesis snapshot')


def repair_available(state):
    return int(state.get('synthesis_repair_iteration', 0)) < int(state.get('max_synthesis_repair_iterations', 3))
