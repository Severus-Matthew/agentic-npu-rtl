"""Offline fixtures exercise native recovery; no model calls or physical PPA."""
import copy
import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from multigent.agents.base import AgentRuntimeError
from multigent.agents.debugger import DebuggerAgent
from multigent.agents.rtl_generator import RTLGeneratorAgent
from multigent.orchestration import artifacts, graph, ppa_node
from multigent.orchestration.routes import route_start
from multigent.tools import vivado
from multigent.tools.synthesis_failure import capture_failure, validate_failure
from multigent.tests.test_contract_parallel_flow import workspace, initial
from multigent.tests.test_debugger import valid_repair_result
from multigent.tests.test_verifier import generic_fir_context
from multigent.tests.test_vivado_pipeline import bundle, reports


def illegal_reports(out):
    reports(out)
    path = out/'timing.tsv'
    path.write_text(path.read_text().replace('routed_fully\t1', 'routed_fully\t0')
                    .replace('routing_errors\t0', 'routing_errors\t1'))
    (out/'vivado.log').write_text('CRITICAL WARNING: [Route 35-162] signals failed to route\n')
    (out/'pre_route_critical_paths.rpt').write_text('placed path to result_selector/data1\n')


@pytest.mark.parametrize('flags,expected', [
    (('0','1'), 'ROUTING_FAILED'), (('0','0'), 'ROUTING_FAILED'),
    (('1','1'), 'ROUTING_FAILED'), (('invalid','0'), 'REPORT_INCOMPLETE'),
    (('1',''), 'REPORT_INCOMPLETE'),
])
def test_zero_exit_route_classification(tmp_path, monkeypatch, flags, expected):
    out = bundle(tmp_path)
    monkeypatch.setattr(vivado.shutil, 'which', lambda _: '/fixture/vivado')
    def execute(*args, **kwargs):
        reports(out)
        path = out/'timing.tsv'
        path.write_text(path.read_text().replace('routed_fully\t1', 'routed_fully\t'+flags[0])
                        .replace('routing_errors\t0', 'routing_errors\t'+flags[1]))
        return CompletedProcess([], 0, '', '')
    monkeypatch.setattr(vivado, 'run_process', execute)
    result = vivado.run_bundle(out)
    assert result['status'] == expected and result['metrics'] is None
    assert result['return_code'] == 0
    if expected == 'REPORT_INCOMPLETE':
        assert capture_failure(result) is None


@pytest.mark.parametrize('legacy', [False, True])
def test_diagnostic_provenance_and_legacy_result(tmp_path, monkeypatch, legacy):
    out = bundle(tmp_path)
    monkeypatch.setattr(vivado.shutil, 'which', lambda _: '/fixture/vivado')
    def execute(*args, **kwargs):
        illegal_reports(out)
        return CompletedProcess([], 0, '', '')
    monkeypatch.setattr(vivado, 'run_process', execute)
    result = vivado.run_bundle(out)
    if legacy:
        result['status'] = 'REPORT_INCOMPLETE'
    original = copy.deepcopy(result)
    failure = capture_failure(result)
    assert result == original
    assert failure['failure_class'] == 'IMPLEMENTATION_ROUTING_FAILURE'
    assert 'result_selector/data1' in failure['diagnostic_excerpts']['pre_route_critical_paths.rpt']['text']
    sources = {'top.sv': (out/'rtl/top.sv').read_text()}
    validate_failure(failure, sources)
    with pytest.raises(ValueError, match='Current RTL differs'):
        validate_failure(failure, {'top.sv': sources['top.sv']+'// changed\n'})
    (out/'pre_route_critical_paths.rpt').write_text('changed diagnostic\n')
    with pytest.raises(ValueError, match='diagnostic report changed'):
        validate_failure(failure)
    (out/'route_status.rpt').write_text('changed route\n')
    with pytest.raises(ValueError, match='Routing status report changed'):
        capture_failure(result)


def test_synthesis_repair_scope_and_resume():
    feedback = {'repair_plan': {'affected_modules': ['core'], 'protected_modules': ['top']}, 'frozen_verifier': True}
    RTLGeneratorAgent._validate_authorized_change_scope(changed_modules={'core'}, task_type='SYNTHESIS_REPAIR', feedback=feedback)
    with pytest.raises(AgentRuntimeError):
        RTLGeneratorAgent._validate_authorized_change_scope(changed_modules={'top'}, task_type='SYNTHESIS_REPAIR', feedback=feedback)
    state = {'architecture_status': 'READY', 'contract_review_status': 'APPROVED', 'synthesis_failure': {'present': True}}
    assert route_start(state) == 'debugger'
    assert route_start({**state, 'synthesis_repair_iteration': 3}) == 'synthesis_repair_exhausted'
    assert route_start({**state, 'debugger_status': 'REPAIR_PLAN_READY', 'history': [{'stage': 'debugger'}]}) == 'rtl_generator'


@pytest.mark.parametrize('always_fail,regression_fails', [(False, False), (True, False), (False, True)])
def test_native_graph_retries_vivado_only_after_fresh_full_regression(workspace, monkeypatch, always_fail, regression_fails):
    import multigent.agents.debugger as debugger_module
    ctx = generic_fir_context()
    frozen = ctx['frozen_architecture']
    frozen['module_manifest'] = {'top': 'top', 'modules': [{'name': 'top'}]}
    frozen['interface_contract']['clock'] = 'clk'
    frozen['interface_contract']['signals'] = [{'name': 'clk'}, {'name': 'y'}]
    for key, value in frozen.items():
        suffix = 'json' if key == 'module_manifest' else 'yaml'
        (workspace/'architecture'/f'{key}.{suffix}').write_text(json.dumps(value))
    for module in (ppa_node, debugger_module):
        monkeypatch.setattr(module, 'WORKSPACE_ROOT', workspace)
    monkeypatch.setattr(vivado.shutil, 'which', lambda _: '/fixture/vivado')
    calls = {'rtl': 0, 'verify': 0, 'vivado': 0, 'debugger': 0}

    class RTL:
        def run_from_state(self, state):
            calls['rtl'] += 1
            if calls['rtl'] > 1:
                assert state['rtl_task_type'] == 'SYNTHESIS_REPAIR'
            (workspace/'rtl').mkdir(exist_ok=True)
            (workspace/'rtl/top.sv').write_text(f'module top(input logic clk, output logic y); assign y=clk; // revision {calls["rtl"]}\nendmodule\n')
            return {'rtl_status': 'RTL_GENERATED', 'rtl_files': ['top.sv'], 'needs_regression': True,
                    'verification_status': 'PENDING', 'verification_evidence': None, 'synthesis_result': None, 'synthesis_failure': None}

    class Verifier:
        def run_from_state(self, state):
            (workspace/'tests').mkdir(exist_ok=True)
            (workspace/'tests/test_top.py').write_text('# independent fixture, frozen during repair\n')
            return {'verifier_status': 'VERIFICATION_READY', 'verification_plan': {'top_module': 'top'}}

    class Debugger(DebuggerAgent):
        def run_structured(self, **kwargs):
            calls['debugger'] += 1
            assert 'IMPLEMENTATION FAILURE' in kwargs['task'] and 'prior PASS' in kwargs['task']
            result = valid_repair_result()
            result['diagnosis'].update(failure_class='IMPLEMENTATION_ROUTING_FAILURE', affected_modules=['top'])
            result['repair_plan'].update(affected_modules=['top'], protected_modules=[], protected_interfaces=['clk','y'])
            return result

    def review(state):
        return {'verifier_review_status': 'APPROVED', 'verifier_review_hashes': artifacts.review_definition_hashes(state)}

    def verify(state):
        calls['verify'] += 1
        assert state['needs_regression'] and state['verification_status'] == 'PENDING'
        failed = regression_fails and calls['verify'] > 1
        status = 'SIMULATION_FAILURE' if failed else 'PASS'
        return {'verification_status': status, 'verification_evidence': {'status': status},
                'needs_regression': False, 'failure_class': 'NUMERICAL_MISMATCH' if failed else None}

    def execute(command, **kwargs):
        calls['vivado'] += 1
        assert calls['verify'] == calls['vivado']
        out = Path(kwargs['cwd'])
        if calls['vivado'] == 1 or always_fail:
            illegal_reports(out)
        else:
            reports(out)
        return CompletedProcess(command, 0, '', '')

    monkeypatch.setattr(graph, 'make_verifier_review_node', lambda _: review)
    monkeypatch.setattr(graph, 'verification_tools_node', verify)
    monkeypatch.setattr(vivado, 'run_process', execute)
    state = {**initial(workspace), 'verification_only': False, 'max_ppa_iterations': 0,
             'max_architecture_escalations': 0,
             'max_repair_iterations': 0, 'repair_cycle_iteration': 0,
             'max_synthesis_repair_iterations': 1, 'vivado_config': {'part':'fixture','clock_port':'clk','period_ns':5}}
    result = graph.build_workflow_graph(rtl_agent=RTL(), verifier_agent=Verifier(), debugger_agent=Debugger()).invoke(state, {'recursion_limit': 100})
    assert not result.get('orchestration_error'), result.get('orchestration_error')
    assert calls['debugger'] == 1 and calls['rtl'] == 2 and calls['verify'] == 2
    assert result.get('ppa_iteration', 0) == 0 and result['repair_cycle_iteration'] == 0
    if regression_fails:
        assert calls['vivado'] == 1 and result['status'] == 'REPAIR_BUDGET_EXHAUSTED'
    elif always_fail:
        assert calls['vivado'] == 2 and result['status'] == 'SYNTHESIS_REPAIR_BUDGET_EXHAUSTED'
    else:
        assert calls['vivado'] == 2 and result['status'] == 'SUCCESS'
        assert result['synthesis_result']['status'] == 'PASS'
