"""Regression tests for the Inference Failover sample assets."""

import ast
import json
import re
from pathlib import Path
from xml.etree import ElementTree

# APIM Samples imports
from ai_models import ApprovedModel
from aoai_models import deployment_slug

SAMPLE_PATH = Path(__file__).resolve().parents[2] / 'samples' / 'inference-failover'
SIMPLE_APIM_BICEP_PATH = Path(__file__).resolve().parents[2] / 'infrastructure' / 'simple-apim' / 'main.bicep'
BICEP_PATH = SAMPLE_PATH / 'main.bicep'
DIAGNOSTICS_BICEP_PATH = Path(__file__).resolve().parents[2] / 'shared' / 'bicep' / 'modules' / 'apim' / 'v1' / 'diagnostics.bicep'
NOTEBOOK_PATH = SAMPLE_PATH / 'create.ipynb'
POLICY_PATH = SAMPLE_PATH / 'apim-policies' / 'inference-api-policy.xml'
RETRY_TRACKED_POLICY_PATH = SAMPLE_PATH / 'apim-policies' / 'inference-api-policy-with-retry-tracked.xml'
README_PATH = SAMPLE_PATH / 'README.md'
WORKBOOK_PATH = SAMPLE_PATH / 'inference-failover.workbook.json'
WORKBOOK_UPDATE_PATH = SAMPLE_PATH / 'update-workbook.ps1'
QUERIES_PATH = SAMPLE_PATH / 'queries'
KQL_PATHS = [
    QUERIES_PATH / 'api-delivery-modes.kql',
    QUERIES_PATH / 'backend-retry-attempts.kql',
    QUERIES_PATH / 'backend-distribution.kql',
    QUERIES_PATH / 'failure-analysis.kql',
    QUERIES_PATH / 'failover-outcomes.kql',
    QUERIES_PATH / 'llm-telemetry-coverage.kql',
    QUERIES_PATH / 'request-details.kql',
    QUERIES_PATH / 'token-throughput.kql',
    QUERIES_PATH / 'token-cost-allocation.kql',
    QUERIES_PATH / 'verify-llm-ingestion.kql',
]
EXPECTED_BACKENDS = {
    'gpt-5-1-PTU-eastus2',
    'gpt-5-1-PAYG-eastus2',
    'gpt-5-1-PTU-westus3',
    'gpt-5-1-PAYG-westus3',
    'gpt-5-1-PAYG-southcentralus',
    'gpt-5-4-mini-PTU-eastus2',
    'gpt-5-4-mini-PAYG-eastus2',
    'gpt-5-4-mini-PTU-westus3',
    'gpt-5-4-mini-PAYG-southcentralus',
}
EXPECTED_POOL_MEMBERS = [
    ('gpt-5.1', 'A', 'gpt-5-1-PTU-eastus2', 'In-region PTU', 1, 50),
    ('gpt-5.1', 'D', 'gpt-5-1-PTU-westus3', 'Out-of-region PTU', 1, 50),
    ('gpt-5.1', 'B', 'gpt-5-1-PAYG-eastus2', 'In-region PAYG', 2, 100),
    ('gpt-5.1', 'E', 'gpt-5-1-PAYG-westus3', 'Out-of-region PAYG', 3, 50),
    ('gpt-5.1', 'G', 'gpt-5-1-PAYG-southcentralus', 'Out-of-region PAYG', 3, 50),
    ('gpt-5.4-mini', 'C', 'gpt-5-4-mini-PTU-eastus2', 'In-region PTU', 1, 50),
    ('gpt-5.4-mini', 'F', 'gpt-5-4-mini-PTU-westus3', 'Out-of-region PTU', 1, 50),
    ('gpt-5.4-mini', 'D', 'gpt-5-4-mini-PAYG-eastus2', 'In-region PAYG', 2, 100),
    ('gpt-5.4-mini', 'H', 'gpt-5-4-mini-PAYG-southcentralus', 'Out-of-region PAYG', 3, 100),
]


def _resolved_bicep() -> str:
    """Resolve only the asserted catalog-derived Bicep slug variables for golden contracts."""
    source = BICEP_PATH.read_text(encoding = 'utf-8')
    for role, model in (('primary', ApprovedModel.GPT_5_1), ('secondary', ApprovedModel.GPT_5_4_MINI)):
        assert f"var {role}ModelSlug = replace({role}ModelName, '.', '-')" in source
        source = source.replace('${' + role + 'ModelSlug}', deployment_slug(model))
    return source


def _model_expression(node: ast.expr):
    """Evaluate the small model-derived expression grammar without executing a notebook."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.List):
        return [_model_expression(value) for value in node.elts]
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.attr == 'model_name':
        return {'primary_model': ApprovedModel.GPT_5_1, 'secondary_model': ApprovedModel.GPT_5_4_MINI}[node.value.id].model_name
    if isinstance(node, ast.Call) and ast.unparse(node.func) == 'aoai_models.deployment_slug' and len(node.args) == 1 and not node.keywords:
        assert isinstance(node.args[0], ast.Name)
        return deployment_slug({'primary_model': ApprovedModel.GPT_5_1, 'secondary_model': ApprovedModel.GPT_5_4_MINI}[node.args[0].id])
    if isinstance(node, ast.JoinedStr):
        return ''.join(_model_expression(value.value) if isinstance(value, ast.FormattedValue) else value.value for value in node.values)
    raise AssertionError(f'Unexpected model expression: {ast.dump(node)}')


def _load_workbook() -> dict:
    """Read and parse the failover workbook source."""
    return json.loads(WORKBOOK_PATH.read_text(encoding='utf-8'))


def _get_dataframe_columns(code_cells: list[dict], frame_name: str) -> list[str]:
    """Return the literal columns assigned when constructing a notebook DataFrame."""
    assignment_prefix = f'{frame_name} = pd.DataFrame('
    source = next(''.join(cell['source']) for cell in code_cells if assignment_prefix in ''.join(cell['source']))

    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == frame_name for target in node.targets):
            continue
        if not isinstance(node.value, ast.Call):
            continue
        columns_keyword = next((keyword for keyword in node.value.keywords if keyword.arg == 'columns'), None)
        if columns_keyword is not None:
            columns = ast.literal_eval(columns_keyword.value)
            assert isinstance(columns, list)
            assert all(isinstance(column, str) for column in columns)
            return columns

    raise AssertionError(f'No literal columns found for {frame_name}')


def _collect_item_names(items: list[dict]) -> set[str]:
    """Collect workbook item names recursively from nested tab groups."""
    names = {item['name'] for item in items if item.get('name')}
    for item in items:
        names.update(_collect_item_names(item.get('content', {}).get('items', [])))
    return names


def _collect_workbook_items(items: list[dict]) -> list[dict]:
    """Collect workbook items recursively from nested tab groups."""
    collected = list(items)
    for item in items:
        collected.extend(_collect_workbook_items(item.get('content', {}).get('items', [])))
    return collected


def _find_workbook_item(items: list[dict], name: str) -> dict:
    """Find a workbook item recursively by name."""
    for item in items:
        if item.get('name') == name:
            return item
        nested_items = item.get('content', {}).get('items', [])
        if nested_items:
            try:
                return _find_workbook_item(nested_items, name)
            except KeyError:
                pass
    raise KeyError(name)


def test_inference_failover_workbook_is_ai_telemetry_and_cost_query_backed() -> None:
    """Keep failover, API-mode, streaming, and token-cost telemetry available."""
    workbook = _load_workbook()
    serialized = json.dumps(workbook).lower()
    item_names = _collect_item_names(workbook['items'])

    assert workbook['$schema'].endswith('/schema/workbook.json')
    assert workbook['fallbackResourceIds'] == []
    assert 'query - outcome-summary' in item_names
    assert 'query - outcome-status-matrix' in item_names
    assert 'query - backend-distribution' in item_names
    assert 'query - failover-summary' in item_names
    assert 'query - backend-retry-attempts' in item_names
    assert 'query - failover-request-trails' in item_names
    assert 'query - failure-taxonomy' in item_names
    assert 'query - raw-failure-explorer' in item_names
    assert 'query - token-throughput' in item_names
    assert 'query - api-delivery-mode-chart' in item_names
    assert 'query - api-delivery-mode-table' in item_names
    assert 'query - token-cost-allocation' in item_names
    assert 'query - token-cost-chart' in item_names
    assert 'query - llm-telemetry-coverage' in item_names
    assert 'query - backend-latency-trend' in item_names
    assert 'query - request-explorer' in item_names
    assert 'apimanagementgatewayllmlog' in serialized
    assert 'appdependencies' in serialized
    assert 'apprequests' in serialized
    assert 'inferenceattempt' in serialized
    assert r'inferenceattempt\\|attempt=[0-9]+/[0-9]+\\|backendid=[^|]+\\|backend=[^|]+\\|code=' in serialized
    assert 'selectedbackendid' not in serialized
    assert 'inferencebackendattemptcomplete' not in serialized
    assert 'inferencefallbackexhausted' not in serialized
    assert "lasterrorreason in ('backendconnectionfailure', 'timeout')" in serialized
    assert 'max_of(attempts - 1, 0)' in serialized
    assert 'api surface' in serialized
    assert 'streaming' in serialized
    assert 'token cost allocation' in serialized
    assert 'business unit' not in serialized
    assert 'budget' not in serialized


def test_inference_failover_workbook_queries_follow_time_range_parameter() -> None:
    """Keep every Log Analytics query aligned with the visible time-range selection."""
    workbook_items = _collect_workbook_items(_load_workbook()['items'])
    query_items = [item for item in workbook_items if item.get('type') == 3]

    assert query_items
    for item in query_items:
        content = item['content']
        assert content['timeContext'] == {'durationMs': 0}, item['name']
        assert content['timeContextFromParameter'] == 'TimeRange', item['name']


def test_inference_failover_workbook_preserves_summary_visualizations() -> None:
    """Keep the visual summaries alongside the detailed diagnostic tables."""
    workbook = _load_workbook()
    expected_visualizations = {
        'query - outcome-summary': 'tiles',
        'query - outcome-chart': 'piechart',
        'query - backend-distribution-chart': 'barchart',
        'query - backend-latency-trend': 'timechart',
        'query - api-delivery-mode-chart': 'piechart',
        'query - token-cost-chart': 'barchart',
    }

    for item_name, visualization in expected_visualizations.items():
        content = _find_workbook_item(workbook['items'], item_name)['content']
        assert content['visualization'] == visualization


def test_inference_failover_workbook_leaves_missing_numeric_aggregates_empty() -> None:
    """Render absent backend latency values as empty numeric cells rather than NaN text."""
    serialized = json.dumps(_load_workbook())

    assert 'round(avg(' not in serialized
    assert 'round(percentile(' not in serialized
    assert 'AverageBackendMs = avg(BackendTime)' in serialized
    assert 'P95BackendMs = percentile(BackendTime, 95)' in serialized
    assert 'AverageBackendMs = iff(isfinite(toreal(AverageBackendMs)), round(AverageBackendMs, 1), real(null))' in serialized
    assert 'P95BackendMs = iff(isfinite(toreal(P95BackendMs)), round(P95BackendMs, 1), real(null))' in serialized


def test_backend_distribution_reports_exact_and_exhaustive_outcomes() -> None:
    """Expose exact statuses and classify every caller response in both distribution views."""
    standalone_query = (QUERIES_PATH / 'backend-distribution.kql').read_text(encoding='utf-8')
    workbook_query = _find_workbook_item(_load_workbook()['items'], 'query - backend-distribution')['content']['query']

    for query in (standalone_query, workbook_query):
        assert 'CallerResponseCodes = make_set(ResponseCode)' in query
        assert 'FinalBackendResponseCodes = make_set(BackendResponseCode)' in query
        assert "CallerResponseCodes = strcat_array(array_sort_asc(CallerResponseCodes), ', ')" in query
        assert "FinalBackendResponseCodes = strcat_array(array_sort_asc(FinalBackendResponseCodes), ', ')" in query
        assert 'ClientErrors = countif(ResponseCode between (400 .. 499) and ResponseCode != 429)' in query
        assert 'Throttled = countif(ResponseCode == 429)' in query
        assert 'ServerErrors = countif(ResponseCode >= 500)' in query
        assert 'OtherResponses = Requests - Successes - ClientErrors - Throttled - ServerErrors' in query


def test_inference_queries_report_final_aoai_account_instance() -> None:
    """Derive the Azure OpenAI account from the final backend URL in every placement view."""
    instance_expression = "AOAIInstance = iff(isnotempty(BackendUrl), tostring(split(tostring(parse_url(BackendUrl).Host), '.')[0]), '')"
    standalone_paths = [
        QUERIES_PATH / 'backend-distribution.kql',
        QUERIES_PATH / 'failure-analysis.kql',
        QUERIES_PATH / 'failover-outcomes.kql',
        QUERIES_PATH / 'request-details.kql',
        QUERIES_PATH / 'token-throughput.kql',
    ]
    workbook = _load_workbook()
    workbook_item_names = [
        'query - backend-distribution',
        'query - failover-request-trails',
        'query - failure-taxonomy',
        'query - raw-failure-explorer',
        'query - token-throughput',
        'query - request-explorer',
    ]

    assert all(instance_expression in path.read_text(encoding='utf-8') for path in standalone_paths)
    assert all(instance_expression in _find_workbook_item(workbook['items'], name)['content']['query'] for name in workbook_item_names)


def test_inference_failover_request_explorer_shows_many_rows() -> None:
    """Keep Request Explorer auto-sized with a high row limit and filtering."""
    request_explorer = _find_workbook_item(_load_workbook()['items'], 'query - request-explorer')['content']

    assert request_explorer['size'] == 0
    assert request_explorer['gridSettings']['filter'] is True
    assert request_explorer['gridSettings']['rowLimit'] == 10000


def test_inference_failover_workbook_uses_readable_table_column_titles() -> None:
    """Keep workbook table headers readable without changing internal telemetry names."""
    workbook = _load_workbook()
    expected_aliases = {
        'query - outcome-status-matrix': ("['API'] = ApiId", "['Average Total (ms)'] = AverageTotalMs"),
        'query - backend-distribution': ("['AOAI Instance'] = AOAIInstance", "['APIM Statuses'] = CallerResponseCodes"),
        'query - failover-summary': ("['Maximum Attempts'] = MaximumAttempts", "['P95 Total (ms)'] = P95TotalMs"),
        'query - backend-retry-attempts': ("['Operation ID'] = OperationId", "['Model Deployment'] = ModelDeployment"),
        'query - failover-request-trails': ("['Correlation ID'] = CorrelationId", "['Model Deployment'] = ModelDeployment"),
        'query - failure-taxonomy': ("['Failure Type'] = FailureType", "['Last Error Reason'] = LastErrorReason"),
        'query - raw-failure-explorer': ("['Backend URL'] = BackendUrl", "['Trace Records'] = TraceRecords"),
        'query - token-throughput': ("['Model Deployment'] = DeploymentName", "['Total Tokens'] = TotalTokens"),
        'query - api-delivery-mode-table': ("['API Surface'] = ApiSurface", "['Delivery Mode'] = DeliveryMode"),
        'query - llm-telemetry-coverage': ("['LLM Rows'] = LlmRows", "['Response Message Chunks'] = ResponseMessageChunks"),
        'query - request-explorer': ("['AOAI Instance'] = AOAIInstance", "['LLM Request ID'] = LlmRequestId"),
    }

    for item_name, aliases in expected_aliases.items():
        query = _find_workbook_item(workbook['items'], item_name)['content']['query']
        assert '| project-rename ' in query
        assert all(alias in query for alias in aliases)


def test_inference_failover_workbook_groups_quantitative_table_values() -> None:
    """Use grouped numeric display with metric-appropriate precision in every table."""
    workbook = _load_workbook()
    expected_precision = {
        'query - outcome-status-matrix': [0, 2, 1],
        'query - backend-distribution': [0, 1],
        'query - failover-summary': [0, 2, 1],
        'query - backend-retry-attempts': [1, 1],
        'query - failover-request-trails': [0],
        'query - failure-taxonomy': [0, 2, 1],
        'query - raw-failure-explorer': [1],
        'query - token-throughput': [0],
        'query - api-delivery-mode-table': [0],
        'query - token-cost-allocation': [0, 6],
        'query - llm-telemetry-coverage': [0],
        'query - request-explorer': [0, 1],
    }

    for item_name, precision in expected_precision.items():
        grid_settings = _find_workbook_item(workbook['items'], item_name)['content']['gridSettings']
        formatters = [formatter for formatter in grid_settings['formatters'] if 'numberFormat' in formatter]
        expected_renderers = [0] * len(precision)

        assert len(formatters) == len(precision)
        for formatter, fraction_digits, expected_renderer in zip(formatters, precision, expected_renderers, strict=True):
            options = formatter['numberFormat']['options']
            assert formatter['formatter'] == expected_renderer
            assert formatter['numberFormat']['unit'] == 0
            assert options['style'] == 'decimal'
            assert options['useGrouping'] is True
            assert options['minimumFractionDigits'] == fraction_digits
            assert options['maximumFractionDigits'] == fraction_digits


def test_inference_failover_kql_queries_scope_to_ai_gateway_signals() -> None:
    """Ensure focused KQL query files remain available and tied to AI telemetry tables."""
    query_text = '\n'.join(path.read_text(encoding='utf-8') for path in KQL_PATHS)

    assert all(path.exists() for path in KQL_PATHS)
    assert 'ApiManagementGatewayLogs' in query_text
    assert 'ApiManagementGatewayLlmLog' in query_text
    assert 'AppDependencies' in query_text
    assert 'AppRequests' in query_text
    assert 'OperationId' in query_text
    assert 'DurationMs' in query_text
    assert 'BackendResponseCode' in query_text
    assert 'BackendUrl' in query_text
    assert 'TraceRecords' in query_text
    assert 'LastErrorReason' in query_text
    assert 'InferenceAttempt' in query_text
    assert 'InferenceBackendAttemptComplete' not in query_text
    assert 'InferenceFallbackExhausted' not in query_text
    assert "LastErrorReason in ('BackendConnectionFailure', 'Timeout')" in query_text
    assert 'inference-gpt-5-1' in query_text
    assert 'inference-gpt-5-4-mini' in query_text
    assert 'CostManagement' not in query_text


def test_backend_retry_attempts_query_reports_attempt_progress_and_durations() -> None:
    """Keep retry spans sequenced with X/Y progress and backend and APIM durations."""
    workbook = _load_workbook()
    query = (QUERIES_PATH / 'backend-retry-attempts.kql').read_text(encoding='utf-8')
    workbook_query = _find_workbook_item(workbook['items'], 'query - backend-retry-attempts')['content']['query']

    for query_text in (query, workbook_query):
        assert 'AppRequests' in query_text
        assert 'AppDependencies' in query_text
        assert "ApimRequestId = tostring(Properties['Request Id'])" in query_text
        assert 'CallerStatus = tostring(ResultCode)' in query_text
        assert 'TotalApimDurationMs = DurationMs' in query_text
        assert 'ApimRequestId = CorrelationId' in query_text
        assert "RetryAfter = tolong(extract(@'\\|retryAfter=([^|\"]+)', 1, AttemptRecord))" in query_text
        assert '| where isnotnull(RetryAfter)' in query_text
        assert 'join kind=inner frontendRequests on OperationId' in query_text
        assert '| where Attempts > 1' in query_text
        assert "BackendUrl = replace_regex(tostring(Data), @'^POST\\s+-\\s+', '')" in query_text
        assert 'BackendHost = tostring(parse_url(BackendUrl).Host)' in query_text
        assert 'BackendStatus = tostring(ResultCode)' in query_text
        assert 'BackendUrl = Data' not in query_text
        assert 'AttemptNumber = row_number(1, prev(OperationId) != OperationId)' in query_text
        assert "Attempt = strcat(AttemptNumber, '/', Attempts)" in query_text
        assert 'CumulativeBackendMs = row_cumsum(BackendDurationMs, prev(OperationId) != OperationId)' in query_text
        assert "ModelDeployment = extract(@'/deployments/([^/?]+)', 1, BackendUrl)" in query_text
        assert 'join kind=leftouter retryAfterAttempts on ApimRequestId, AttemptNumber' in query_text
        assert "RetryAfter = iff(BackendStatus == '429', RetryAfter, long(null))" in query_text
        assert '| order by RequestTime desc, AttemptNumber asc' in query_text
        assert '| project-away RequestTime, AttemptNumber' in query_text
        displayed_columns = query_text.split('| project-away RequestTime, AttemptNumber', maxsplit=1)[1]
        assert 'AttemptNumber' not in displayed_columns
        assert 'Attempts' not in displayed_columns
        assert displayed_columns.index("['API'] = API") < displayed_columns.index("['Caller Status'] = CallerStatus")
        assert displayed_columns.index("['Caller Status'] = CallerStatus") < displayed_columns.index("['Backend Start'] = BackendStart")
        assert displayed_columns.index("['Backend Start'] = BackendStart") < displayed_columns.index("['AOAI Instance'] = AOAIInstance")
        assert displayed_columns.index("['AOAI Instance'] = AOAIInstance") < displayed_columns.index("['Model Deployment'] = ModelDeployment")
        assert displayed_columns.index("['Model Deployment'] = ModelDeployment") < displayed_columns.index("['Backend URL'] = BackendUrl")
        assert displayed_columns.index("['Backend Status'] = BackendStatus") < displayed_columns.index("['Retry-After (s)'] = RetryAfter")
        assert displayed_columns.index("['Retry-After (s)'] = RetryAfter") < displayed_columns.index("['Backend Succeeded'] = BackendSucceeded")
        assert "['Backend Duration (ms)'] = BackendDurationMs" in query_text
        assert "['Cumulative Backend (ms)'] = CumulativeBackendMs" in query_text
        assert displayed_columns.index("['Cumulative Backend (ms)'] = CumulativeBackendMs") < displayed_columns.index("['Total APIM Duration (ms)'] = TotalApimDurationMs")
        assert displayed_columns.rstrip().endswith("['Total APIM Duration (ms)'] = TotalApimDurationMs")

    grid_settings = _find_workbook_item(workbook['items'], 'query - backend-retry-attempts')['content']['gridSettings']
    assert grid_settings['hierarchySettings'] == {
        'expandTopLevel': False,
        'groupBy': ['Operation ID'],
        'treeType': 1,
    }
    assert grid_settings['labelSettings'] == [{'columnId': 'Group', 'label': 'Operation ID Group'}]
    assert any(formatter == {'columnMatch': 'Operation ID', 'formatter': 5} for formatter in grid_settings['formatters'])
    assert all(formatter['columnMatch'] != '^(Attempt|Attempts)$' for formatter in grid_settings['formatters'])
    assert all(formatter['formatter'] != 18 for formatter in grid_settings['formatters'])
    assert any(
        formatter
        == {
            'columnMatch': r'^(Backend Duration \(ms\)|Cumulative Backend \(ms\))$',
            'formatter': 0,
            'numberFormat': {
                'unit': 0,
                'options': {
                    'style': 'decimal',
                    'useGrouping': True,
                    'minimumFractionDigits': 1,
                    'maximumFractionDigits': 1,
                },
            },
        }
        for formatter in grid_settings['formatters']
    )
    assert any(
        formatter
        == {
            'columnMatch': r'Total APIM Duration \(ms\)',
            'formatter': 0,
            'numberFormat': {
                'unit': 0,
                'options': {
                    'style': 'decimal',
                    'useGrouping': True,
                    'minimumFractionDigits': 1,
                    'maximumFractionDigits': 1,
                },
            },
        }
        for formatter in grid_settings['formatters']
    )


def test_failover_trails_tables_have_adjacent_names_and_descriptions() -> None:
    """Place each detailed trail table immediately after its explanatory heading."""
    trails_group = _find_workbook_item(_load_workbook()['items'], 'group - tab-4-trails')
    items = trails_group['content']['items']
    item_names = [item['name'] for item in items]

    retry_text_index = item_names.index('text - backend-retry-attempts')
    policy_text_index = item_names.index('text - failover-request-trails')

    assert item_names[retry_text_index + 1] == 'query - backend-retry-attempts'
    assert item_names[policy_text_index + 1] == 'query - failover-request-trails'
    assert items[retry_text_index]['content']['json'].startswith('## Retried Backend Requests\n\n')
    assert '`X/Y` attempt position' in items[retry_text_index]['content']['json']
    assert 'model deployment parsed from the backend URL' in items[retry_text_index]['content']['json']
    assert 'cumulative backend duration' in items[retry_text_index]['content']['json']
    assert items[policy_text_index]['content']['json'].startswith('## Policy Attempt Trails\n\n')
    assert 'policy-recorded attempt sequence' in items[policy_text_index]['content']['json']
    assert 'final AOAI instance and model deployment' in items[policy_text_index]['content']['json']


def test_policy_attempt_trails_reports_final_model_deployment() -> None:
    """Derive the final deployment from its backend URL and keep identity columns together."""
    workbook = _load_workbook()
    query = _find_workbook_item(workbook['items'], 'query - failover-request-trails')['content']['query']

    assert ("ModelDeployment = iff(isnotempty(BackendUrl), extract(@'/deployments/([^/?]+)', 1, tostring(BackendUrl)), '')") in query
    displayed_columns = query.split('| project-rename', maxsplit=1)[1]
    assert displayed_columns.index("['AOAI Instance'] = AOAIInstance") < displayed_columns.index("['Model Deployment'] = ModelDeployment")
    assert displayed_columns.index("['Model Deployment'] = ModelDeployment") < displayed_columns.index("['Backend URL'] = BackendUrl")


def test_failover_trails_uses_compact_summary_and_dynamic_details() -> None:
    """Keep the small summary compact while letting detailed trail tables fit their results."""
    trails_group = _find_workbook_item(_load_workbook()['items'], 'group - tab-4-trails')
    summary = _find_workbook_item(trails_group['content']['items'], 'query - failover-summary')
    dynamic_query_names = {
        'query - backend-retry-attempts',
        'query - failover-request-trails',
    }
    dynamic_queries = [item for item in trails_group['content']['items'] if item['name'] in dynamic_query_names]

    assert trails_group['styleSettings'] == {'margin': '0 0 16px 0'}
    assert summary['content']['size'] == 1
    assert {item['name'] for item in dynamic_queries} == dynamic_query_names
    assert all(item['content']['size'] == 0 for item in dynamic_queries)


def test_inference_failover_workbook_has_model_rates_and_delivery_dimensions() -> None:
    """Require explicit model rates and API-surface/streaming cost dimensions."""
    workbook = _load_workbook()
    parameter_item = _find_workbook_item(workbook['items'], 'parameters - shared')
    parameter_names = {parameter['name'] for parameter in parameter_item['content']['parameters']}
    expected_rates = {
        'Gpt51PromptTokenRate',
        'Gpt51CompletionTokenRate',
        'Gpt5MiniPromptTokenRate',
        'Gpt5MiniCompletionTokenRate',
    }
    cost_query = _find_workbook_item(workbook['items'], 'query - token-cost-allocation')['content']['query']
    delivery_query = _find_workbook_item(workbook['items'], 'query - api-delivery-mode-table')['content']['query']

    assert expected_rates <= parameter_names
    assert all(f'{{{rate}}}' in cost_query for rate in expected_rates)
    assert "ApiSurface = iff(OperationId contains 'responses', 'Responses', 'Chat Completions')" in delivery_query
    assert "DeliveryMode = iff(IsStreamCompletion == true, 'Streaming', 'Non-Streaming')" in delivery_query
    assert "['AOAI Instance'] = AOAIInstance" in cost_query
    assert 'Backend' in cost_query
    assert "['Total Cost ($)'] = TotalCost" in cost_query


def test_inference_policies_use_managed_identity_retries_and_generic_terminal_error() -> None:
    """Protect managed identity routing and the non-disclosing terminal response contract."""
    api_policy = POLICY_PATH.read_text(encoding='utf-8')
    policy_root = ElementTree.fromstring(api_policy)
    backend = policy_root.find('backend')

    assert backend is not None
    assert [policy.tag for policy in backend] == ['retry']
    retry = backend.find('retry')
    assert retry is not None
    outbound_retry_header = policy_root.find("outbound/set-header[@name='X-Backend-Retry']")
    terminal_response = policy_root.find('outbound/choose/when/return-response')
    transport_response = policy_root.find('on-error/choose/when/return-response')
    retry_condition = retry.attrib['condition']
    terminal_condition = policy_root.find('outbound/choose/when').attrib['condition']
    generic_failure_condition = policy_root.find('on-error/choose/when').attrib['condition']
    assert outbound_retry_header is not None
    assert terminal_response is not None
    assert transport_response is not None
    assert 'count="RETRY_COUNT"' in api_policy
    assert 'api-key' not in api_policy
    assert all(f'StatusCode == {status_code}' in retry_condition for status_code in (408, 409, 429, 499, 500, 502, 503, 504))
    assert 'Headers.ContainsKey("Retry-After")' in retry_condition
    assert all(f'StatusCode == {status_code}' in terminal_condition for status_code in (500, 502, 503, 504))
    assert all(f'StatusCode == {status_code}' not in terminal_condition for status_code in (408, 409, 429, 499))
    assert 'context.Response == null' in retry_condition
    assert 'BackendConnectionFailure' in generic_failure_condition
    assert 'Timeout' in generic_failure_condition
    assert 'ClientConnectionFailure' not in generic_failure_condition
    assert retry.attrib['interval'] == '0'
    assert 'interval="1"' not in api_policy
    assert 'buffer-request-body="true"' in api_policy
    assert 'Inference service is temporarily unavailable.' in api_policy
    assert 'context.Backend.Id' not in api_policy
    assert 'InferenceAttempt|attempt=' in api_policy
    assert '/" + (RETRY_COUNT + 1).ToString()' in api_policy
    assert '|backendId=' not in api_policy
    assert 'selectedBackendId' not in api_policy
    assert '|backend=" + context.Request.Url.ToString()' in api_policy
    assert '|code=' in api_policy
    assert '|retryAfter=' in api_policy
    assert 'context.Response.StatusCode == 429 &amp;&amp; context.Response.Headers.ContainsKey("Retry-After")' in api_policy
    assert 'InferenceBackendAttemptComplete' not in api_policy
    assert 'InferenceFallbackExhausted' not in api_policy
    assert 'InferenceTransportFailure' not in api_policy
    assert 'InferenceRequestAccepted' not in api_policy
    assert 'InferenceGatewayResponse' not in api_policy
    assert api_policy.count('<trace source="InferenceBackendAttempt"') == 1
    assert '<metadata ' not in api_policy
    assert api_policy.count('<set-variable name="backendRetry"') == 2
    assert terminal_response.find("set-header[@name='X-Backend-Retry']") is None
    transport_retry_header = transport_response.find("set-header[@name='X-Backend-Retry']")
    assert transport_retry_header is not None
    assert transport_retry_header.findtext('value') == '@((string)context.Variables["backendRetry"])'
    assert '<set-variable name="willRetry"' not in api_policy
    assert 'cache-lookup-value' not in api_policy
    assert 'cache-store-value' not in api_policy
    assert 'updatedRetryEpoch' not in api_policy
    assert 'retryAfterSeconds' not in api_policy
    assert 'Inference capacity is temporarily unavailable.' not in api_policy
    assert api_policy.index('name="backendAttempt"') < api_policy.index('<authentication-managed-identity')
    assert not (SAMPLE_PATH / 'inference-api-policy.xml').exists()


def test_inference_retry_tracked_policy_requires_all_attempts_and_finalizes_in_outbound() -> None:
    """Keep the optional tracked route bounded and outside the APIM on-error path."""
    api_policy = RETRY_TRACKED_POLICY_PATH.read_text(encoding='utf-8')
    policy_root = ElementTree.fromstring(api_policy)
    retry = policy_root.find('backend/retry')
    outbound = policy_root.find('outbound')
    on_error = policy_root.find('on-error')

    assert retry is not None
    assert outbound is not None
    assert on_error is not None
    retry_tracking_condition = retry.find('choose/when').attrib['condition']
    capacity_branch, infrastructure_branch = outbound.findall('choose/when')

    assert 'StatusCode == 429' in retry_tracking_condition
    assert 'StatusCode == 503' not in retry_tracking_condition
    assert 'Headers.ContainsKey("Retry-After")' in api_policy
    assert api_policy.count('<trace source="InferenceBackendAttempt"') == 1
    assert 'InferenceAttempt|attempt=' in api_policy
    assert '/" + (RETRY_COUNT + 1).ToString()' in api_policy
    assert '|backendId=' not in api_policy
    assert 'selectedBackendId' not in api_policy
    assert '|backend=" + context.Request.Url.ToString()' in api_policy
    assert '|retryAfter=' in api_policy
    assert api_policy.count('key="inference-retry-min-BACKEND_POOL_ID"') == 2
    assert 'currentEpoch &gt; nowEpoch &amp;&amp; currentEpoch &lt; candidateEpoch' in api_policy
    assert 'cachedEpoch &gt; nowEpoch &amp;&amp; cachedEpoch &lt; candidateEpoch' in api_policy
    assert 'parsedEpoch &lt;= nowEpoch' in api_policy
    assert 'Math.Max(0L, parsedEpoch - nowEpoch) + 1L' in api_policy
    assert 'context.Response.StatusCode == 429' in capacity_branch.attrib['condition']
    assert 'backendAttempt", 0) > 1' in capacity_branch.attrib['condition']
    assert 'backend429Attempt", 0) == context.Variables.GetValueOrDefault<int>("backendAttempt", 0)' in capacity_branch.attrib['condition']
    assert 'BACKEND_COUNT' not in api_policy
    assert capacity_branch.find('return-response/set-status').attrib == {'code': '429', 'reason': 'Too Many Requests'}
    assert all(f'StatusCode == {status_code}' in infrastructure_branch.attrib['condition'] for status_code in (500, 502, 503, 504))
    assert infrastructure_branch.find('return-response/set-status').attrib == {'code': '503', 'reason': 'Inference Service Unavailable'}
    for branch in (capacity_branch, infrastructure_branch):
        retry_header = branch.find("return-response/set-header[@name='X-Backend-Retry']")
        assert retry_header is not None
        assert retry_header.findtext('value') == '@((string)context.Variables["backendRetry"])'
    assert on_error.findall('.//trace') == []
    assert len(on_error.findall('.//set-status')) == 1
    assert len(on_error.findall(".//set-header[@name='X-Backend-Retry']")) == 1
    assert len(on_error.findall(".//set-header[@name='Content-Type']")) == 1
    assert len(on_error.findall('.//set-body')) == 1
    retry_after_header = capacity_branch.find("return-response/set-header[@name='Retry-After']")
    assert retry_after_header is not None
    assert retry_after_header.find('value') is not None
    assert 'Inference capacity is temporarily unavailable.' in api_policy
    assert 'GetValueOrDefault&lt;int&gt;("backendAttempt", 0)' in api_policy
    assert 'GetValueOrDefault&lt;int&gt;("backend429Attempt", 0)' in api_policy
    assert 'context.LastError.Reason == "BackendConnectionFailure"' in api_policy
    assert 'context.LastError.Reason == "Timeout"' in api_policy
    assert 'context.Response.StatusCode == 429' not in on_error.find('choose/when').attrib['condition']
    assert '&quot;' not in api_policy


def test_inference_kql_backend_id_lookup_matches_bicep_deployments() -> None:
    """Keep the workbook-side backend member lookup aligned with the Bicep inventory."""
    bicep = _resolved_bicep()
    deployment_pairs = set(re.findall(r"backendName: '([^']+)'\s+deploymentName: '([^']+)'", bicep))

    assert {backend_name for backend_name, _ in deployment_pairs} == EXPECTED_BACKENDS
    expected_lookup_pairs = {(deployment_name, backend_name) for backend_name, deployment_name in deployment_pairs}
    query = (QUERIES_PATH / 'request-details.kql').read_text(encoding='utf-8')
    query_lookup_pairs = set(re.findall(r"deployments/([^/]+)/\)', @'\|backendId=([^\\]+)\\1'", query))
    workbook_items = _load_workbook()['items']
    workbook_queries = '\n'.join(_find_workbook_item(workbook_items, item_name)['content']['query'] for item_name in ('query - failover-request-trails', 'query - request-explorer'))
    workbook_lookup_pairs = set(re.findall(r"deployments/([^/]+)/\)', @'\|backendId=([^\\]+)\\1'", workbook_queries))

    assert query_lookup_pairs == expected_lookup_pairs
    assert workbook_lookup_pairs == expected_lookup_pairs


def test_request_details_parses_backend_member_id_and_url_per_attempt() -> None:
    """Derive the member ID while preserving the URL-only policy trace contract."""
    query = (QUERIES_PATH / 'request-details.kql').read_text(encoding='utf-8')

    assert "replace_regex(TraceText, @'(\\|attempt=[0-9]+/[0-9]+)\\|backendId=[^|]+(\\|backend=)'" in query
    assert "extract_all(@'(InferenceAttempt\\|attempt=" in query
    assert r'InferenceAttempt\|attempt=[0-9]+/[0-9]+\|backendId=[^|]+\|backend=[^|]+\|code=' in query
    assert 'EnrichedTraceText)' in query


def test_inference_policy_uses_exact_managed_identity_resource() -> None:
    """Require the exact Cognitive Services resource in the parsed policy structure."""
    for policy_path in (POLICY_PATH, RETRY_TRACKED_POLICY_PATH):
        policy_root = ElementTree.fromstring(policy_path.read_text(encoding='utf-8'))
        managed_identity = policy_root.find('inbound/authentication-managed-identity')

        assert managed_identity is not None
        assert managed_identity.attrib['resource'] == 'https://cognitiveservices.azure.com'


def test_inference_policy_decisions_cover_every_documented_status() -> None:
    """Lock retry and terminal-failover decisions for every response-matrix row."""
    policy_root = ElementTree.fromstring(POLICY_PATH.read_text(encoding='utf-8'))
    retry_condition = policy_root.find('backend/retry').attrib['condition']
    terminal_condition = policy_root.find('outbound/choose/when').attrib['condition']
    retry_statuses = {int(value) for value in re.findall(r'StatusCode == (\d+)', retry_condition)}
    terminal_statuses = {int(value) for value in re.findall(r'StatusCode == (\d+)', terminal_condition)}
    expected_decisions = {
        200: (False, False),
        400: (False, False),
        401: (False, False),
        403: (False, False),
        404: (False, False),
        408: (True, False),
        409: (True, False),
        429: (True, False),
        499: (True, False),
        500: (True, True),
        501: (False, False),
        502: (True, True),
        503: (True, True),
        504: (True, True),
    }

    for status_code, (should_retry, should_failover) in expected_decisions.items():
        assert (status_code in retry_statuses) is should_retry, f'Unexpected retry decision for HTTP {status_code}'
        assert (status_code in terminal_statuses) is should_failover, f'Unexpected failover decision for HTTP {status_code}'

    assert '(context.Response.StatusCode == 409 && context.Response.Headers.ContainsKey("Retry-After"))' in retry_condition


def test_inference_readme_documents_exact_response_handling_matrix() -> None:
    """Keep the documented status-code contract synchronized with the policy."""
    readme = README_PATH.read_text(encoding='utf-8')
    normalized_table_rows = {'| ' + ' | '.join(cell.strip() for cell in line.strip().strip('|').split('|')) + ' |' for line in readme.splitlines() if line.startswith('|')}
    expected_rows = [
        '| 200 | - | - | 200 | Success | None | Return the successful response. |',
        '| 400 | No | No | 400 | Client | Low | Return unchanged; may indicate an invalid request or content filtering. |',
        '| 401 | No | No | 401 | Auth | Medium | Return unchanged; correct backend authentication. |',
        '| 403 | No | No | 403 | AuthZ | Medium | Return unchanged; correct backend authorization. |',
        '| 404 | No | No | 404 | Config | Medium | Return unchanged; correct the backend URL or deployment name. |',
        ('| 408 | Yes | Yes | 200 or 408 | Timeout | Medium | Retry another backend; return the explicit HTTP timeout if the fallback chain is exhausted. |'),
        '| 409 | No | Sometimes | 200 or 409 | Conflict | Medium | Retry only when `Retry-After` marks the conflict as transient. |',
        ('| 429 | Yes | Yes | 200 or 429 | Capacity | Medium | Retry another eligible backend; return the final `429` unchanged if all fallbacks are exhausted. |'),
        ('| 499 | Yes | Yes | 200 or 499 | Custom | Medium | Retry another backend when PTU exhaustion is represented by a transformed `408`. |'),
        '| 500 | Yes | Yes | 200 or 503 | Infra | High | Retry another eligible backend; normalize an exhausted chain to `503`. |',
        '| 502 | Yes | Yes | 200 or 503 | Infra | High | Retry another eligible backend; normalize an exhausted chain to `503`. |',
        '| 503 | Yes | Yes | 200 or 503 | Infra | High | Retry another eligible backend; normalize an exhausted chain to `503`. |',
        '| 504 | Yes | Yes | 200 or 503 | Infra | High | Retry another eligible backend; normalize an exhausted chain to `503`. |',
        ('| null | No | Yes | 200 or 503 | Transport | High | Retry after no backend response; normalize handled transport failures to `503`. |'),
    ]

    assert all(row in normalized_table_rows for row in expected_rows)
    assert '| Backend Code | Trip Breaker | Retry | Caller Codes | Category | Severity | Handling |' in normalized_table_rows
    assert '"Trip Breaker" applies to the backend that returned the response' in readme
    assert '`https://unresolvable.invalid`' in readme
    assert 'does **not** simulate a client disconnect' in readme
    assert '`409` without `Retry-After`' in readme
    assert '`409` with `Retry-After`' in readme
    assert '`curl --max-time 1`' in readme
    assert '`POST /inference/gpt-5-1-retry-tracked/chat/completions`' in readme
    assert 'returns a rewritten `429` only when every attempt in the bounded retry chain returns `429`' in readme


def test_inference_readme_defines_load_balancer_source_of_truth() -> None:
    """Keep the documented priority and weight contract complete and explicit."""
    readme = README_PATH.read_text(encoding='utf-8')

    assert '### Load Balancer Configuration' in readme
    assert 'table is the source of truth for both model-safe APIM backend pools' in readme
    assert '**Priority 1 - all PTUs:**' in readme
    assert '**Priority 2 - in-region PAYG:**' in readme
    assert '**Priority 3 - any PAYG:**' in readme

    for model, label, backend_name, capacity_tier, priority, weight in EXPECTED_POOL_MEMBERS:
        expected_cells = [f'`{model}`', label, f'`{backend_name}`', capacity_tier, str(priority), str(weight)]
        assert any([cell.strip() for cell in row.strip().strip('|').split('|')] == expected_cells for row in readme.splitlines() if row.startswith('|'))


def test_inference_bicep_contains_only_compatible_model_backend_pools() -> None:
    """Check the model deployment constellation, pool scope, and circuit breaker contract."""
    bicep = _resolved_bicep()
    single_quote = chr(39)

    assert all(backend in bicep for backend in EXPECTED_BACKENDS)
    assert bicep.count('modelName: primaryModelName') == 5
    assert bicep.count('modelVersion: primaryModelVersion') == 5
    assert bicep.count('modelName: secondaryModelName') == 4
    assert bicep.count('modelVersion: secondaryModelVersion') == 4
    assert 'param primaryModelName string' in bicep
    assert 'param primaryModelVersion string' in bicep
    assert 'param secondaryModelName string' in bicep
    assert 'param secondaryModelVersion string' in bicep
    assert "param secondaryDeploymentSku string = 'Standard'" in bicep
    assert "kind: 'OpenAI'" in bicep
    deployment_configs = re.findall(r'modelName: (\w+)\s+modelVersion: \w+\s+sku: ([^\n]+)', bicep)
    assert deployment_configs == [('primaryModelName', "'Standard'")] * 5 + [('secondaryModelName', 'secondaryDeploymentSku')] * 4
    assert 'name: deployment.sku' in bicep
    assert 'capacity: 1' in bicep
    assert f'name: {single_quote}Standard{single_quote}' in bicep
    assert 'acceptRetryAfter: true' in bicep
    assert bicep.count("name: 'failover-on-capacity-or-infrastructure-failure'") == 1
    assert "name: 'capacity-throttled'" not in bicep
    assert "name: 'sustained-internal-error'" not in bicep
    assert "name: 'infrastructure-unavailable'" not in bicep
    circuit_breaker_block = re.search(
        r"name: 'failover-on-capacity-or-infrastructure-failure'(?P<body>.*?)tripDuration: 'PT1M'",
        bicep,
        re.DOTALL,
    )
    assert circuit_breaker_block is not None
    breaker_body = circuit_breaker_block.group('body')
    assert re.search(r'count:\s*1\b', breaker_body)

    status_ranges = {status_code for minimum, maximum in re.findall(r'min:\s*(\d+)\s+max:\s*(\d+)', breaker_body) for status_code in range(int(minimum), int(maximum) + 1)}
    assert status_ranges == {408, 429, 499, 500, 502, 503, 504}
    assert 'enableLlmLogs: true' in bicep
    assert f'backendPoolName: {single_quote}inference-gpt-5-1-pool{single_quote}' in bicep
    assert f'backendPoolName: {single_quote}inference-gpt-5-4-mini-pool{single_quote}' in bicep
    for _, _, backend_name, _, priority, weight in EXPECTED_POOL_MEMBERS:
        expected_member = f"name: '{backend_name}'\n        priority: {priority}\n        weight: {weight}"
        assert expected_member in bicep
    backend_declaration_order = [
        'gpt-5-1-PTU-eastus2',
        'gpt-5-1-PTU-westus3',
        'gpt-5-1-PAYG-eastus2',
        'gpt-5-1-PAYG-westus3',
        'gpt-5-1-PAYG-southcentralus',
        'gpt-5-4-mini-PTU-eastus2',
        'gpt-5-4-mini-PTU-westus3',
        'gpt-5-4-mini-PAYG-eastus2',
        'gpt-5-4-mini-PAYG-southcentralus',
    ]
    declaration_offsets = [bicep.index(f"backendName: '{backend}'") for backend in backend_declaration_order]
    assert declaration_offsets == sorted(declaration_offsets)


def test_inference_event_hub_export_is_regional_comprehensive_and_default_off() -> None:
    """Keep external APIM telemetry streaming optional, regional, and broadly configured."""
    bicep = BICEP_PATH.read_text(encoding='utf-8')
    diagnostics_bicep = DIAGNOSTICS_BICEP_PATH.read_text(encoding='utf-8')

    assert 'param enableEventHubExport bool = false' in bicep
    assert "resource eventHubNamespace 'Microsoft.EventHub/namespaces@2024-01-01' = if (enableEventHubExport)" in bicep
    assert 'location: location' in bicep
    assert "resource eventHub 'Microsoft.EventHub/namespaces/eventhubs@2024-01-01' = if (enableEventHubExport)" in bicep
    assert 'messageRetentionInDays: 7' in bicep
    assert 'partitionCount: 4' in bicep
    assert "resource eventHubConsumerGroup 'Microsoft.EventHub/namespaces/eventhubs/consumergroups@2024-01-01'" in bicep
    assert "var eventHubConsumerGroupName = 'external-observability'" in bicep
    assert "resource eventHubExportAuthorizationRule 'Microsoft.EventHub/namespaces/authorizationRules@2024-01-01'" in bicep
    assert "'Listen'\n      'Send'\n      'Manage'" in bicep
    assert "module apimEventHubDiagnostics '../../shared/bicep/modules/apim/v1/diagnostics.bicep' = if (enableEventHubExport)" in bicep
    assert "eventHubAuthorizationRuleId: enableEventHubExport ? eventHubExportAuthorizationRule.id : ''" in bicep
    assert "eventHubName: enableEventHubExport ? eventHub.name : ''" in bicep
    assert 'output eventHubExportEnabled bool = enableEventHubExport' in bicep
    assert 'output eventHubId string' in bicep
    assert 'output eventHubConsumerGroupName string' in bicep
    assert 'listKeys(' not in bicep

    assert 'param enableEventHub bool = false' in diagnostics_bicep
    assert 'eventHubAuthorizationRuleId: enableEventHubDestination ? eventHubAuthorizationRuleId : null' in diagnostics_bicep
    assert 'eventHubName: enableEventHubDestination ? eventHubName : null' in diagnostics_bicep
    assert "category: 'GatewayLogs'" in diagnostics_bicep
    assert "category: 'GatewayLlmLogs'" in diagnostics_bicep
    assert "category: 'WebSocketConnectionLogs'" in diagnostics_bicep
    assert "category: 'AllMetrics'" in diagnostics_bicep


def test_inference_notebook_is_clean_and_defaults_to_simple_apim() -> None:
    """Retain the intended first-run experience and output-free checked-in notebook."""
    notebook = json.loads(NOTEBOOK_PATH.read_text(encoding='utf-8'))
    code_cells = [cell for cell in notebook['cells'] if cell['cell_type'] == 'code']
    code_source = '\n'.join(''.join(cell['source']) for cell in code_cells)

    assert all(not cell['outputs'] for cell in code_cells)
    initialization_source = ''.join(code_cells[0]['source'])
    assert 'index = 1' in initialization_source
    assert 'deployment = INFRASTRUCTURE.SIMPLE_APIM' in code_source
    assert 'enable_event_hub_export = False' in code_source
    assert initialization_source.index('enable_event_hub_export = False') < initialization_source.index('#    SYSTEM CONFIGURATION')
    assert "'enableEventHubExport': {'value': enable_event_hub_export}" in code_source
    assert "output.get('eventHubNamespaceId', 'Event Hubs namespace ID')" in code_source
    retry_tracked_cells = [''.join(cell['source']) for cell in code_cells if "}-retry-tracked'" in ''.join(cell['source'])]
    assert len(retry_tracked_cells) == 1
    assert "utils.read_policy_xml(\n    'inference-api-policy-with-retry-tracked.xml'" in retry_tracked_cells[0]
    assert 'backend_retry_count = 2' in retry_tracked_cells[0]
    assert "f'inference-{aoai_models.deployment_slug(primary_model)}-pool',\n        backend_retry_count," in retry_tracked_cells[0]
    assert 'backend_count' not in retry_tracked_cells[0]
    assert 'gpt_5_1_retry_tracked_api' in retry_tracked_cells[0]
    non_deployment_source = code_source.replace(retry_tracked_cells[0], '')
    assert '}-retry-tracked' not in non_deployment_source
    required_apis = next(node.value for node in ast.walk(ast.parse(non_deployment_source)) if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == 'required_api_names')
    assert _model_expression(required_apis) == ['inference-gpt-5-1', 'inference-gpt-5-4-mini']
    api_ids = next(node.value for node in ast.walk(ast.parse(non_deployment_source)) if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == 'api_ids_binding')
    assert _model_expression(api_ids) == "let apiIds = dynamic(['inference-gpt-5-1', 'inference-gpt-5-4-mini']);\n"
    assert "importlib.import_module('inference_failover_helpers')" in code_source
    assert 'configure_notebook_autoreload()' in code_source
    assert 'inference_failover_helpers.InferenceTrafficRunner(' in code_source
    assert 'probe_runner.run_contract_probes(' in code_source
    assert 'traffic_runner.run_scenario(scenario)' in code_source
    assert 'probe_results.unknown_operation.status_code, 404' in code_source
    assert "probe_results.malformed.headers.get('X-Backend-Retry'), '0'" in code_source
    assert "'X-Backend-Retry' in probe_results.missing_key.headers" in code_source
    assert "'X-Backend-Retry' in probe_results.unknown_operation.headers" in code_source
    assert 'X-Backend-Id' not in code_source
    assert "queries_path = Path(utils.get_project_root()) / 'samples' / sample_folder / 'queries'" in code_source
    assert "queries_path / 'verify-llm-ingestion.kql'" in code_source
    assert "queries_path / 'backend-distribution.kql'" in code_source
    assert "queries_path / 'api-delivery-modes.kql'" in code_source
    assert "queries_path / 'token-throughput.kql'" in code_source
    expected_distribution_columns = [
        'API',
        'AOAI Instance',
        'Backend URL',
        'Requests',
        'APIM Statuses',
        'Final Backend Statuses',
        'Successes',
        'Client Errors',
        'Throttled',
        'Server Errors',
        'Other Responses',
        'AverageBackendMs',
        'SuccessRate',
    ]
    assert _get_dataframe_columns(code_cells, 'distribution_frame') == expected_distribution_columns
    assert 'def with_backend_identifier(' not in code_source
    assert 'def format_gateway_distribution(' not in code_source
    assert 'distribution_frame = inference_failover_helpers.with_backend_identifier(distribution_frame)' in code_source
    assert 'distribution_frame = inference_failover_helpers.format_gateway_distribution(distribution_frame)' in code_source
    assert code_source.count("distribution_frame.pivot(index='API', columns='Backend', values='Requests')") == 1
    expected_delivery_columns = [
        'API',
        'Model',
        'API Surface',
        'Delivery Mode',
        'Requests',
        'Prompt Tokens',
        'Completion Tokens',
        'Total Tokens',
    ]
    assert _get_dataframe_columns(code_cells, 'delivery_frame') == expected_delivery_columns
    assert "[['Chat Completions', 'Responses'], ['Non-Streaming', 'Streaming']]" in code_source
    assert "delivery_summary['Requests'].unstack(fill_value=0)" in code_source
    assert "delivery_summary['Total Tokens'].unstack(fill_value=0)" in code_source
    assert "axes[0].set_title('Requests by API surface and delivery mode')" in code_source
    assert "axes[1].set_title('Tokens by API surface and delivery mode')" in code_source
    assert "hatches = ['', '//']" in code_source
    expected_token_columns = ['API', 'AOAI Instance', 'Backend URL', 'Model', 'Requests', 'PromptTokens', 'CompletionTokens', 'TotalTokens']
    assert _get_dataframe_columns(code_cells, 'token_frame') == expected_token_columns
    assert 'token_frame = inference_failover_helpers.with_backend_identifier(token_frame)' in code_source
    assert 'token_frame = inference_failover_helpers.with_one_based_row_index(token_frame)' in code_source
    assert 'plt.show()' in code_source
    assert 'Route Graph' in '\n'.join(''.join(cell['source']) for cell in notebook['cells'])


def test_inference_notebook_passes_supported_model_and_sku_to_bicep() -> None:
    """Keep the replacement snapshot and explicit data-zone SKU wired through deployment."""
    notebook = json.loads(NOTEBOOK_PATH.read_text(encoding = 'utf-8'))
    code = ast.parse('\n'.join(''.join(cell['source']) for cell in notebook['cells'] if cell['cell_type'] == 'code'))
    configuration_names = {'sample_models', 'primary_model', 'secondary_model', 'secondary_deployment_sku'}
    parameter_names = {'primaryModelName', 'primaryModelVersion', 'secondaryModelName', 'secondaryModelVersion', 'secondaryDeploymentSku'}
    selected = []
    for node in code.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            continue
        if node.targets[0].id in configuration_names:
            selected.append(node)
        elif node.targets[0].id == 'bicep_parameters':
            assert isinstance(node.value, ast.Dict)
            parameters = [(key, value) for key, value in zip(node.value.keys, node.value.values) if isinstance(key, ast.Constant) and key.value in parameter_names]
            selected.append(ast.Assign(targets = node.targets, value = ast.Dict(keys = [key for key, _ in parameters], values = [value for _, value in parameters])))

    namespace = {'ApprovedModel': ApprovedModel}
    exec(compile(ast.fix_missing_locations(ast.Module(body = selected, type_ignores = [])), str(NOTEBOOK_PATH), 'exec'), namespace)
    assert namespace['bicep_parameters'] == {
        'primaryModelName': {'value': ApprovedModel.GPT_5_1.model_name},
        'primaryModelVersion': {'value': ApprovedModel.GPT_5_1.version},
        'secondaryModelName': {'value': ApprovedModel.GPT_5_4_MINI.model_name},
        'secondaryModelVersion': {'value': ApprovedModel.GPT_5_4_MINI.version},
        'secondaryDeploymentSku': {'value': 'DataZoneStandard'},
    }


def test_inference_notebook_runs_deterministic_http_contract_probes() -> None:
    """Keep safe live status probes executable and fault-only paths explained."""
    notebook = json.loads(NOTEBOOK_PATH.read_text(encoding='utf-8'))
    code_source = '\n'.join(''.join(cell['source']) for cell in notebook['cells'] if cell['cell_type'] == 'code')
    markdown_source = '\n'.join(''.join(cell['source']) for cell in notebook['cells'] if cell['cell_type'] == 'markdown')

    expected_status_assertions = [
        'probe_results.success.status_code, 200',
        'probe_results.malformed.status_code, 400',
        'probe_results.missing_key.status_code, 401',
        'probe_results.unknown_operation.status_code, 404',
    ]
    assert all(assertion in code_source for assertion in expected_status_assertions)
    assert "probe_results.malformed.headers.get('X-Backend-Retry'), '0'" in code_source
    assert "'X-Backend-Retry' in probe_results.missing_key.headers" in code_source
    assert "'X-Backend-Retry' in probe_results.unknown_operation.headers" in code_source
    assert 'contract_tests.print_summary()' in code_source
    assert 'if contract_tests.tests_failed:' in code_source
    assert 'controlled `403`, both `409` branches, deterministic `429`' in markdown_source
    assert 'DNS/TLS failures, timeouts, and true caller disconnects' in markdown_source


def test_inference_notebook_generates_local_html_report() -> None:
    """Keep the end-of-run local report and link in the notebook flow."""
    notebook = json.loads(NOTEBOOK_PATH.read_text(encoding='utf-8'))
    code_source = '\n'.join(''.join(cell['source']) for cell in notebook['cells'] if cell['cell_type'] == 'code')

    assert 'inference_failover_helpers.InferenceReportContext(' in code_source
    assert 'importlib.reload(' not in code_source
    assert 'inference_failover_helpers.generate_local_html_report(' in code_source
    assert 'scenario_results=scenario_results' in code_source
    assert 'primary_model.model_name: gpt_5_1_backend_url_index' in code_source
    assert 'secondary_model.model_name: gpt_5_mini_backend_labels' in code_source
    assert "distribution_frame=distribution_frame if 'distribution_frame' in locals() else None" in code_source
    assert "token_frame=token_frame if 'token_frame' in locals() else None" in code_source
    assert 'htmlreport.HtmlReport' not in code_source
    assert 'def add_scenario_figure(' not in code_source
    assert 'report.add_table(' not in code_source
    assert 'report.add_figure(' not in code_source
    assert "print_ok(f'Local HTML report ready: {report_url}')" in code_source


def test_inference_notebook_uses_tuned_gpt_5_mini_pressure_window() -> None:
    """Keep the independent pool pressure run demonstrative without flooding callers with terminal failures."""
    notebook = json.loads(NOTEBOOK_PATH.read_text(encoding='utf-8'))
    notebook_source = '\n'.join(''.join(cell['source']) for cell in notebook['cells'])

    expected_cells = ['3', 'Sustained pressure', 'gpt-5.4-mini', '15', 'none', 'Independent pool exhausts and fails over on its own']
    assert any([cell.strip() for cell in row.strip('|').split('|')] == expected_cells for row in notebook_source.splitlines() if row.startswith('|'))
    scenario_calls = [
        node for node in ast.walk(ast.parse('\n'.join(''.join(cell['source']) for cell in notebook['cells'] if cell['cell_type'] == 'code')))
        if isinstance(node, ast.Call) and ast.unparse(node.func) == 'inference_failover_helpers.InferenceScenario'
    ]
    assert _model_expression(scenario_calls[3].args[0]) == '3/5: Sustained pressure - gpt-5.4-mini (no spacing)'
    assert ast.literal_eval(scenario_calls[3].args[4]) == 15
    assert "(f'{secondary_model.model_name} sustained pressure', scenario3_gpt_5_mini, 15)" in notebook_source
    assert '(`134` requests)' in notebook_source


def test_simple_apim_exposes_backend_url_for_learning_by_default() -> None:
    """Keep the default infrastructure consistent with the learn-only routing test harness."""
    bicep = SIMPLE_APIM_BICEP_PATH.read_text(encoding='utf-8')

    assert 'param revealBackendApiInfo bool = true' in bicep
    assert "revealBackendApiInfo ? loadTextContent('../../shared/apim-policies/all-apis-reveal-backend.xml')" in bicep


def test_inference_workbook_update_preserves_live_parameter_values() -> None:
    """Keep portal-edited workbook parameters intact when source visuals are republished."""
    update_script = WORKBOOK_UPDATE_PATH.read_text(encoding='utf-8')

    assert '$existingParameterValues' in update_script
    assert '$parameter.value = $existingParameterValues[$parameter.name]' in update_script
