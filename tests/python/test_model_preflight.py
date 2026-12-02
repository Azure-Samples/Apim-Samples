"""Offline evidence and failure-policy tests for live model deployment preflight."""

import ast
import json
import logging
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

# APIM Samples imports
import model_preflight
from ai_models import ApprovedModel
from aoai_models import to_deployment_config
from apimtypes import Output
from setup.model_catalog import sample_models

NOW = datetime(2026, 12, 2, 23, 59, tzinfo = timezone.utc)
REQUIREMENT = model_preflight.ModelDeployment(ApprovedModel.GPT_5_1, 'eastus2', 'Standard', 10)
ROOT = Path(__file__).resolve().parents[2]


def catalog(requirement = REQUIREMENT):
    """Return CLI-shaped metadata with explicit identity, SKU and lifecycle evidence."""
    return [{
        'kind': requirement.account_kind,
        'model': {
            'format': 'OpenAI', 'name': requirement.model.model_name, 'version': requirement.model.version,
            'lifecycleStatus': 'GenerallyAvailable', 'deprecation': {'inference': '2027-07-13T00:00:00Z'},
            'skus': [{'name': requirement.sku, 'capacity': {'minimum': 1, 'maximum': 100, 'step': 1}}],
        },
    }]


def runner_for(data):
    return Mock(return_value = Output(True, json.dumps(data)))


@pytest.mark.parametrize('field,value,message', [
    ('location', None, 'Azure region identifier'),
    ('location', 'East US 2', 'Azure region identifier'),
    ('sku', None, 'non-empty, trimmed string'),
    ('sku', '', 'non-empty, trimmed string'),
    ('sku', ' Standard ', 'non-empty, trimmed string'),
    ('account_kind', 'unsupported', 'OpenAI or AIServices'),
])
def test_invalid_deployment_requirements_are_rejected(field, value, message):
    with pytest.raises(ValueError, match = message):
        replace(REQUIREMENT, **{field: value})


def test_exact_requirements_deduplicate_queries_without_persisting_stale_evidence():
    west = replace(REQUIREMENT, location = 'westus3')
    runner = runner_for({'value': catalog()})
    requirements = [REQUIREMENT, REQUIREMENT, replace(REQUIREMENT, capacity = 20), west]
    results = model_preflight.check_model_deployments(requirements, runner = runner, now = NOW)
    assert [result.status for result in results] == ['verified'] * 3
    assert runner.call_count == 2
    assert [call.args[0][-3] for call in runner.call_args_list] == ['eastus2', 'westus3']
    model_preflight.check_model_deployments([west], runner = runner, now = NOW)
    assert runner.call_count == 3


@pytest.mark.parametrize('change,message', [
    ('version', 'Exact model snapshot'),
    ('kind', 'account kind'),
    ('sku', 'Available SKUs: GlobalStandard'),
    ('capacity', 'outside the advertised range'),
])
def test_generally_available_does_not_imply_deployability(change, message):
    data = catalog()
    metadata = data[0]['model']
    if change == 'version':
        metadata['version'] = 'another-snapshot'
    elif change == 'kind':
        data[0]['kind'] = 'AIServices'
    elif change == 'sku':
        metadata['skus'][0]['name'] = 'GlobalStandard'
    else:
        metadata['skus'][0]['capacity']['maximum'] = 5
    result, = model_preflight.check_model_deployments([REQUIREMENT], runner = runner_for(data), now = NOW)
    assert result.status == 'blocked'
    assert message in result.message


def test_foundry_kind_is_matched_independently_of_openai_kind():
    requirement = replace(REQUIREMENT, account_kind = 'AIServices')
    result, = model_preflight.check_model_deployments([requirement], runner = runner_for(catalog() + catalog(requirement)), now = NOW)
    assert result.status == 'verified'


@pytest.mark.parametrize('constraints,capacity,status', [
    ({'minimum': 15, 'maximum': 100, 'step': 5}, 15, 'verified'),
    ({'minimum': 15, 'maximum': 100, 'step': 5}, 16, 'blocked'),
    ({'allowedValues': [10, 20]}, 15, 'blocked'),
    ({'allowedValues': [10, 20]}, 20, 'verified'),
    ({'minimum': True}, 10, 'unable-to-verify'),
    ({'step': 0}, 10, 'unable-to-verify'),
    ({}, 10, 'unable-to-verify'),
    (None, 10, 'unable-to-verify'),
    ({'allowedValues': []}, 10, 'unable-to-verify'),
    ({'allowedValues': [True]}, 10, 'unable-to-verify'),
])
def test_advertised_capacity_limits_and_malformed_constraints(constraints, capacity, status):
    data = catalog()
    data[0]['model']['skus'][0]['capacity'] = constraints
    requirement = replace(REQUIREMENT, capacity = capacity)
    result, = model_preflight.check_model_deployments([requirement], runner = runner_for(data), now = NOW)
    assert result.status == status


@pytest.mark.parametrize('days,status', [(-1, 'blocked'), (0, 'blocked'), (30, 'warning'), (31, 'verified')])
def test_earliest_model_or_sku_retirement_is_checked_in_utc(days, status):
    data = catalog()
    cutoff = (NOW.date() + timedelta(days = days)).isoformat()
    data[0]['model']['skus'][0]['deprecationDate'] = cutoff + 'T00:00:00+00:00'
    result, = model_preflight.check_model_deployments([REQUIREMENT], runner = runner_for(data), now = NOW)
    assert result.status == status
    assert result.retirement == cutoff


@pytest.mark.parametrize('lifecycle,status', [
    ('Legacy', 'warning'), ('Deprecating', 'warning'), ('Preview', 'warning'),
    ('Deprecated', 'blocked'), ('Retired', 'blocked'), ('future-state', 'unable-to-verify'),
])
def test_lifecycle_policy_is_explicit(lifecycle, status):
    data = catalog()
    data[0]['model']['lifecycleStatus'] = lifecycle
    result, = model_preflight.check_model_deployments([REQUIREMENT], runner = runner_for(data), now = NOW)
    assert result.status == status


def test_missing_retirement_date_is_an_explicit_warning_not_an_invented_expiry():
    data = catalog()
    data[0]['model'].pop('deprecation')
    result, = model_preflight.check_model_deployments([REQUIREMENT], runner = runner_for(data), now = NOW)
    assert result.status == 'warning'
    assert result.retirement == 'unknown'
    assert 'unknown' in result.message


@pytest.mark.parametrize('data', [
    {'unexpected': []}, [None], [{'kind': 'OpenAI'}], [{'kind': 'OpenAI', 'model': {}}],
])
def test_malformed_catalog_never_produces_a_success(data):
    result, = model_preflight.check_model_deployments([REQUIREMENT], runner = runner_for(data), now = NOW)
    assert result.status == 'unable-to-verify'


@pytest.mark.parametrize('field,value', [
    ('skus', None), ('lifecycleStatus', None), ('deprecation', 'invalid'),
    ('deprecation', {'inference': 'No earlier than 2027-01-01'}),
    ('deprecation', {'inference': 123}),
    ('skus', [{'name': REQUIREMENT.sku}] * 2),
    ('skus', [{'name': REQUIREMENT.sku, 'capacity': {'minimum': 1}, 'deprecationDate': 123}]),
])
def test_malformed_selected_metadata_is_unverifiable(field, value):
    data = catalog()
    data[0]['model'][field] = value
    result, = model_preflight.check_model_deployments([REQUIREMENT], runner = runner_for(data), now = NOW)
    assert result.status == 'unable-to-verify'


def test_duplicate_model_snapshots_are_unverifiable():
    result, = model_preflight.check_model_deployments([REQUIREMENT], runner = runner_for(catalog() * 2), now = NOW)
    assert result.status == 'unable-to-verify'
    assert 'ambiguous entries for the exact model snapshot' in result.message


def test_preflight_rejects_a_naive_clock_before_querying_azure():
    runner = Mock()
    with pytest.raises(ValueError, match = 'clock must include a timezone'):
        model_preflight.check_model_deployments([REQUIREMENT], runner = runner, now = NOW.replace(tzinfo = None))
    runner.assert_not_called()


def test_failed_catalog_lookup_is_deduplicated_and_keeps_other_regions_results():
    runner = Mock(side_effect = [Output(False, 'AuthorizationFailed'), Output(True, json.dumps(catalog()))])
    results = model_preflight.check_model_deployments(
        [REQUIREMENT, replace(REQUIREMENT, capacity = 20), replace(REQUIREMENT, location = 'westus3')],
        runner = runner, now = NOW,
    )
    assert [result.status for result in results] == ['unable-to-verify', 'unable-to-verify', 'verified']
    assert 'az login' in results[0].message
    assert runner.call_count == 2


def test_network_execution_failure_is_unverifiable_not_model_unavailability():
    runner = Mock(side_effect = OSError('network unavailable'))
    result, = model_preflight.check_model_deployments([REQUIREMENT], runner = runner, now = NOW)
    assert result.status == 'unable-to-verify'
    assert 'network unavailable' in result.message


def test_mock_only_and_existing_reference_paths_do_not_query_azure(monkeypatch):
    runner = Mock()
    monkeypatch.setattr(model_preflight.az, 'run', runner)
    model_preflight.ensure_model_deployments(())
    runner.assert_not_called()


def test_lifecycle_warning_is_visible_without_blocking_compatible_deployment(monkeypatch, caplog):
    data = catalog()
    data[0]['model']['deprecation'] = None
    monkeypatch.setattr(model_preflight.az, 'run', runner_for(data))
    caplog.set_level(logging.INFO, logger = 'console')
    model_preflight.ensure_model_deployments([REQUIREMENT])
    assert 'retirement timing is unknown' in caplog.text
    assert 'not guaranteed' in caplog.text


def test_verified_deployment_report_does_not_emit_warnings_or_errors(monkeypatch, caplog):
    result = model_preflight.ModelPreflightResult(REQUIREMENT, 'verified', 'Exact deployment requirements verified.')
    checker = Mock(return_value = (result,))
    monkeypatch.setattr(model_preflight, 'check_model_deployments', checker)
    caplog.set_level(logging.INFO, logger = 'console')
    model_preflight.ensure_model_deployments([REQUIREMENT])
    assert checker.call_args.args == ([REQUIREMENT],)
    assert 'verified' in caplog.text
    assert all(record.levelno < logging.WARNING for record in caplog.records)


def test_actual_bicep_records_are_projected_without_using_sample_defaults():
    config = to_deployment_config(ApprovedModel.GPT_5_NANO, 25)
    requirements = model_preflight.deployment_requirements([config], 'westus3', 'DataZoneStandard', 'AIServices')
    assert requirements == (model_preflight.ModelDeployment(ApprovedModel.GPT_5_NANO, 'westus3', 'DataZoneStandard', 25, 'AIServices'),)
    with pytest.raises(ValueError, match = 'ApprovedModel'):
        model_preflight.deployment_requirements([{**config, 'version': 'unknown-snapshot'}], 'westus3', 'DataZoneStandard')


@pytest.mark.parametrize('models', [[], [None]])
def test_missing_model_records_cannot_silently_disable_preflight(models):
    with pytest.raises(ValueError):
        model_preflight.deployment_requirements(models, 'eastus2', 'Standard')


def test_blocking_report_has_actionable_diagnostics_and_does_not_hide_unverified_evidence(monkeypatch, caplog):
    data = catalog()
    data[0]['model']['skus'][0]['name'] = 'GlobalStandard'
    monkeypatch.setattr(model_preflight.az, 'run', runner_for(data))
    caplog.set_level(logging.INFO, logger = 'console')
    with pytest.raises(SystemExit, match = 'blocked deployment'):
        model_preflight.ensure_model_deployments([REQUIREMENT])
    text = caplog.text
    assert 'Available SKUs' in text
    assert 'sample_models' in text
    assert 'restart the notebook kernel' in text
    assert 'model_catalog.py --write' in text
    assert 'data residency' in text


@pytest.mark.parametrize('sample', sorted(sample_models(ROOT)))
def test_every_active_model_sample_deployment_passes_explicit_requirements(sample):
    notebook = json.loads((ROOT / 'samples' / sample / 'create.ipynb').read_text(encoding = 'utf-8'))
    calls = [
        node for cell in notebook['cells'] if cell['cell_type'] == 'code'
        for node in ast.walk(ast.parse(''.join(cell['source'])))
        if isinstance(node, ast.Call) and ast.unparse(node.func) == 'nb_helper.deploy_sample'
    ]
    assert calls
    assert all(any(keyword.arg == 'model_deployments' for keyword in call.keywords) for call in calls)
    if sample == 'costing':
        expression = next(keyword.value for keyword in calls[0].keywords if keyword.arg == 'model_deployments')
        factory = Mock()
        assert eval(compile(ast.Expression(expression), '<costing requirements>', 'eval'), {'enable_foundry': False, 'model_preflight': factory}) == ()
        factory.deployment_requirements.assert_not_called()
    elif sample == 'aoai-v1-routing':
        expression = next(keyword.value for keyword in calls[0].keywords if keyword.arg == 'model_deployments')
        namespace = {
            'model_preflight': model_preflight,
            'bicep_parameters': {
                'models': {'value': [to_deployment_config(ApprovedModel.GPT_5_MINI, 25), to_deployment_config(ApprovedModel.GPT_5_NANO, 30)]},
                'location': {'value': 'westus3'},
                'modelSku': {'value': 'Standard'},
            },
        }
        requirements = eval(compile(ast.Expression(expression), '<routing requirements>', 'eval'), namespace)
        assert requirements == (
            model_preflight.ModelDeployment(ApprovedModel.GPT_5_MINI, 'westus3', 'Standard', 25, 'AIServices'),
            model_preflight.ModelDeployment(ApprovedModel.GPT_5_NANO, 'westus3', 'Standard', 30, 'AIServices'),
        )
    elif sample == 'inference-failover':
        expression = next(keyword.value for keyword in calls[0].keywords if keyword.arg == 'model_deployments')
        namespace = {
            'model_preflight': model_preflight, 'primary_model': ApprovedModel.GPT_5_1,
            'secondary_model': ApprovedModel.GPT_5_4_MINI, 'secondary_deployment_sku': 'DataZoneStandard',
        }
        requirements = eval(compile(ast.Expression(expression), '<inference requirements>', 'eval'), namespace)
        template = (ROOT / 'samples' / sample / 'main.bicep').read_text(encoding = 'utf-8')
        regions = set(re.findall(r"location: '([a-z0-9]+)'", template))
        assert len(requirements) == len(regions) * 2
        assert {item.location for item in requirements} == regions
        assert all(item.capacity == 1 and item.account_kind == 'OpenAI' for item in requirements)
        assert {item.sku for item in requirements if item.model == ApprovedModel.GPT_5_4_MINI} == {'DataZoneStandard'}
