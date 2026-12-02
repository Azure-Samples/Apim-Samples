"""Verify new Azure model deployment requirements before resource mutations.

Autoreload: reload_conditional
Recreate deployment requirements after changing dataclass fields.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

# APIM Samples imports
import azure_resources as az
from ai_models import ApprovedModel
from aoai_models import to_deployment_config
from apimtypes import Output
from console import Column, TableLogger, print_error, print_info, print_plain, print_warning
from model_lifecycle import WINDOW_DAYS, parse_retirement_date


@dataclass(frozen = True)
class ModelDeployment:
    """One exact model, account kind, region, SKU and per-deployment capacity."""

    model: ApprovedModel
    location: str
    sku: str
    capacity: int
    account_kind: Literal['OpenAI', 'AIServices'] = 'OpenAI'

    def __post_init__(self) -> None:
        to_deployment_config(self.model, self.capacity)
        if not isinstance(self.location, str) or not re.fullmatch(r'[a-z0-9]+', self.location):
            raise ValueError('Model location must be an Azure region identifier, for example eastus2.')
        if not isinstance(self.sku, str) or not self.sku.strip() or self.sku != self.sku.strip():
            raise ValueError('Model SKU must be a non-empty, trimmed string.')
        if self.account_kind not in ('OpenAI', 'AIServices'):
            raise ValueError('Model account kind must be OpenAI or AIServices.')


@dataclass(frozen = True)
class ModelPreflightResult:
    """Catalog evidence, independent of committed model identity approval."""

    deployment: ModelDeployment
    status: Literal['verified', 'warning', 'blocked', 'unable-to-verify']
    message: str
    lifecycle: str = 'unknown'
    retirement: str = 'unknown'


def deployment_requirements(
    models: Sequence[Mapping[str, Any]],
    location: str,
    sku: str,
    account_kind: Literal['OpenAI', 'AIServices'] = 'OpenAI',
) -> tuple[ModelDeployment, ...]:
    """Project actual Bicep model records into approved, typed preflight requirements."""
    if not models:
        raise ValueError('At least one model record is required when projecting deployment requirements.')
    requirements = []
    for config in models:
        if not isinstance(config, Mapping):
            raise ValueError('Each model deployment record must be a mapping.')
        matches = [
            model for model in ApprovedModel
            if model.value.provider == 'openai' and model.model_name == config.get('name') and model.version == config.get('version')
        ]
        if len(matches) != 1:
            raise ValueError('Deployment model name/version must match one ApprovedModel. Update shared/ai-models.json and run python setup/model_catalog.py --write if needed.')
        requirements.append(ModelDeployment(matches[0], location, sku, config.get('capacity'), account_kind))

    return tuple(requirements)


def _catalog(location: str, runner: Callable[..., Output]) -> list[dict[str, Any]]:
    result = runner(
        ['az', 'cognitiveservices', 'model', 'list', '--location', location, '--output', 'json'],
        timeout = 60, retries = 0,
    )
    if not result.success:
        raise ValueError(f'Azure catalog query failed: {result.stderr or result.text}. Check az login, the selected subscription, read permissions and network access.')
    data = result.json_data
    if isinstance(data, dict):
        data = data.get('value')
    if not isinstance(data, list) or not all(
        isinstance(item, dict) and isinstance(item.get('model'), dict) and isinstance(item.get('kind'), str)
        and isinstance(item['model'].get('name'), str) and isinstance(item['model'].get('format'), str)
        and (item['model'].get('version') is None or isinstance(item['model']['version'], str))
        for item in data
    ):
        raise ValueError('Azure returned a malformed model catalog; availability cannot be verified.')

    return data


def _capacity_error(capacity: int, constraints: Any) -> str | None:
    if not isinstance(constraints, dict):
        raise ValueError('Azure did not provide SKU capacity metadata.')
    if not any(key in constraints for key in ('minimum', 'maximum', 'step', 'allowedValues')):
        raise ValueError('Azure did not advertise capacity constraint fields.')
    for key in ('minimum', 'maximum', 'step'):
        value = constraints.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0 or key == 'step' and value == 0):
            raise ValueError(f'Azure returned invalid capacity {key} metadata.')
    allowed = constraints.get('allowedValues')
    if allowed is not None:
        if not isinstance(allowed, list) or not allowed or any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in allowed):
            raise ValueError('Azure returned invalid allowed capacity values.')
        if capacity not in allowed:
            return f'Capacity {capacity} is not in the advertised allowed values {allowed}.'
    minimum, maximum, step = (constraints.get(key) for key in ('minimum', 'maximum', 'step'))
    if minimum is not None and capacity < minimum or maximum is not None and capacity > maximum:
        return f'Capacity {capacity} is outside the advertised range {minimum} to {maximum}.'
    if step is not None and (capacity - (minimum or 0)) % step:
        return f'Capacity {capacity} does not meet the advertised step {step} from {minimum or 0}.'

    return None


def _assess(deployment: ModelDeployment, catalog: list[dict[str, Any]], now: datetime) -> ModelPreflightResult:
    model = deployment.model
    matches = [
        item['model'] for item in catalog
        if item['kind'] == deployment.account_kind and item['model'].get('format') == 'OpenAI'
        and item['model'].get('name') == model.model_name and item['model'].get('version') == model.version
    ]
    if not matches:
        alternatives = sorted({
            f"{item['model'].get('name')} / {item['model'].get('version')}"
            for item in catalog if item['kind'] == deployment.account_kind and item['model'].get('name') == model.model_name
        })
        return ModelPreflightResult(deployment, 'blocked', f'Exact model snapshot is not advertised for this account kind and region. Other advertised snapshots: {", ".join(alternatives) or "none"}.')
    if len(matches) != 1:
        raise ValueError('Azure returned ambiguous entries for the exact model snapshot.')
    metadata = matches[0]
    lifecycle = metadata.get('lifecycleStatus')
    if not isinstance(lifecycle, str) or lifecycle not in ('GenerallyAvailable', 'Preview', 'Legacy', 'Deprecating', 'Deprecated', 'Retired'):
        raise ValueError('Azure lifecycle status is missing or unrecognized.')
    deprecation = metadata.get('deprecation')
    if deprecation is not None and not isinstance(deprecation, dict):
        raise ValueError('Azure retirement metadata is malformed.')
    inference_date = (deprecation or {}).get('inference')
    if inference_date is not None and not isinstance(inference_date, str):
        raise ValueError('Azure inference retirement date is malformed.')
    retirement = parse_retirement_date(inference_date) if inference_date is not None else None
    retirement_text = retirement.isoformat() if retirement else 'unknown'
    if lifecycle in ('Deprecated', 'Retired'):
        return ModelPreflightResult(deployment, 'blocked', 'Model lifecycle does not permit new deployments under this preflight policy.', lifecycle, retirement_text)
    skus = metadata.get('skus')
    if not isinstance(skus, list) or not all(isinstance(sku, dict) and isinstance(sku.get('name'), str) for sku in skus):
        raise ValueError('Azure SKU metadata is missing or malformed.')
    selected = [sku for sku in skus if sku['name'] == deployment.sku]
    if not selected:
        return ModelPreflightResult(
            deployment, 'blocked', f'Requested SKU is not advertised. Available SKUs: {", ".join(sorted({sku["name"] for sku in skus})) or "none"}.',
            lifecycle, retirement_text,
        )
    if len(selected) != 1:
        raise ValueError('Azure returned ambiguous metadata for the requested SKU.')
    capacity_error = _capacity_error(deployment.capacity, selected[0].get('capacity'))
    if capacity_error:
        return ModelPreflightResult(deployment, 'blocked', capacity_error, lifecycle, retirement_text)
    sku_date = selected[0].get('deprecationDate')
    if sku_date is not None:
        if not isinstance(sku_date, str):
            raise ValueError('Azure SKU retirement date is malformed.')
        sku_retirement = parse_retirement_date(sku_date)
        retirement = min(retirement, sku_retirement) if retirement is not None else sku_retirement
    if retirement is not None and retirement <= now.date():
        return ModelPreflightResult(deployment, 'blocked', 'Published model or SKU retirement date has been reached.', lifecycle, retirement.isoformat())
    warnings = []
    if lifecycle != 'GenerallyAvailable':
        warnings.append(f'Model lifecycle is {lifecycle}; confirm eligibility for new deployments.')
    if retirement is None:
        warnings.append('No exact retirement date is published in the Azure catalog; retirement timing is unknown.')
    elif (retirement - now.date()).days <= WINDOW_DAYS:
        warnings.append(f'Model or SKU retires within {WINDOW_DAYS} calendar days.')

    return ModelPreflightResult(
        deployment, 'warning' if warnings else 'verified',
        ' '.join(warnings) if warnings else 'Exact model, account kind, region, SKU and advertised capacity constraints verified.',
        lifecycle, retirement.isoformat() if retirement else 'unknown',
    )


def check_model_deployments(
    deployments: Sequence[ModelDeployment],
    *,
    runner: Callable[..., Output] | None = None,
    now: datetime | None = None,
) -> tuple[ModelPreflightResult, ...]:
    """Check all requirements without mutations; cache catalog responses only within this call."""
    checked_at = now or datetime.now(timezone.utc)
    if checked_at.tzinfo is None:
        raise ValueError('The preflight clock must include a timezone.')
    checked_at = checked_at.astimezone(timezone.utc)
    catalogs: dict[str, list[dict[str, Any]]] = {}
    errors: dict[str, str] = {}
    results = []
    for deployment in dict.fromkeys(deployments):
        location = deployment.location
        if location not in catalogs and location not in errors:
            try:
                catalogs[location] = _catalog(location, runner or az.run)
            except (OSError, ValueError) as error:
                errors[location] = str(error)
        if location in errors:
            results.append(ModelPreflightResult(deployment, 'unable-to-verify', errors[location]))
            continue
        try:
            results.append(_assess(deployment, catalogs[location], checked_at))
        except ValueError as error:
            results.append(ModelPreflightResult(deployment, 'unable-to-verify', str(error)))

    return tuple(results)


def ensure_model_deployments(deployments: Sequence[ModelDeployment]) -> None:
    """Display actionable evidence and stop before deployment on incompatible or unverifiable requirements."""
    if not deployments:
        return
    now = datetime.now(timezone.utc)
    print_info(f'Model deployment preflight (UTC {now.isoformat()})')
    print_plain('Source: Azure Cognitive Services regional model catalog for the authenticated subscription.')
    results = check_model_deployments(deployments, now = now)
    table = TableLogger()
    table.header(*(Column(name) for name in ('Model', 'Version', 'Account', 'Region', 'SKU', 'Capacity', 'Status', 'Lifecycle', 'Retirement')))
    table.populate([
        [result.deployment.model.model_name, result.deployment.model.version, result.deployment.account_kind,
         result.deployment.location, result.deployment.sku, result.deployment.capacity, result.status, result.lifecycle, result.retirement]
        for result in results
    ])
    table.print()
    for result in results:
        requirement = result.deployment
        message = (
            f'{result.status.upper()}: {requirement.model.model_name} / {requirement.model.version} | {requirement.account_kind} | '
            f'{requirement.location} | {requirement.sku} | capacity {requirement.capacity}: {result.message}'
        )
        if result.status in ('blocked', 'unable-to-verify'):
            print_error(message)
        elif result.status == 'warning':
            print_warning(message)
    print_plain('Point-in-time catalog check only: quota, allocatable capacity, deployment permissions and API compatibility are not guaranteed.')
    if any(result.status in ('blocked', 'unable-to-verify') for result in results):
        print_error(
            'Update your checkout, restart the notebook kernel, and review sample_models and the sample deployment SKU/region/capacity settings. '
            'Use az cognitiveservices model list --location <region> to inspect advertised versions and SKUs. '
            'Choose an approved compatible snapshot; never assume a SKU change preserves pricing or data residency. '
            'Maintainers: update shared/ai-models.json if needed, run python setup/model_catalog.py --write and --check, '
            'then validate the sample documentation, policies, telemetry and tests. '
            'See https://learn.microsoft.com/azure/foundry/openai/concepts/model-retirement-schedule and '
            'https://learn.microsoft.com/azure/foundry/foundry-models/concepts/deployment-types.'
        )
        raise SystemExit('Model preflight blocked deployment. Resolve the reported requirements and rerun the deployment cell.')
