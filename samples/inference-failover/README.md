# Samples: Inference Failover

<!-- markdownlint-disable MD013 -->
<!-- Long technical prose and wide telemetry tables are intentionally not hard-wrapped. -->

This sample uses Azure API Management to route requests to two Azure OpenAI models, combining priority and weighted backend failover with focused LLM telemetry in Log Analytics and an Azure Monitor Workbook. The AI Scenarios category describes sample content, not an APIM SKU; this sample does not require the AI Gateway SKU.

⚙️ **Supported infrastructures**: All infrastructures

**Category**: AI Scenarios

👟 **Expected _Run All_ runtime (excl. infrastructure prerequisite): ~15 minutes**

## 🎯 Objectives

1. Route each model only to compatible Azure OpenAI deployments through model-specific APIM backend pools.
1. Observe priority failover and equal-weight terminal routing when `Standard` or `DataZoneStandard` deployments return `429` or `503` responses.
1. Capture request, retry-trail, per-backend-attempt, total APIM, failure, and token telemetry through gateway logs and Application Insights.
1. Use a controlled low-capacity model constellation to generate observable failover without treating simulated PTU tiers as real provisioned deployments.

## ✅ Prerequisites

Beyond the [general prerequisites](../../README.md#-getting-started) (Azure subscription, CLI, Python environment), this sample requires permissions and quota for Azure OpenAI deployments.

- **Cognitive Services Contributor** at resource group scope to create three Azure OpenAI resources and nine model deployments.
- **Role Based Access Control Administrator** or equivalent role-assignment permission at resource group scope to assign APIM's managed identity the **Cognitive Services OpenAI User** role.
- Model availability and quota in `eastus2`, `westus3`, and `southcentralus` for `gpt-5.1` with regional `Standard` and `gpt-5.4-mini` with US `DataZoneStandard`.

## 📝 Scenario

An AI platform prefers all provisioned capacity before using pay-as-you-go capacity: all PTUs, then in-region PAYG, then any remaining PAYG. This lab exercises that routing shape using regional `Standard` for the primary and US `DataZoneStandard` for the secondary. Names containing `PTU` identify the simulated preference tier, not real provisioned capacity. Secondary region labels identify account endpoints, not guaranteed inference locality: processing may occur anywhere within the US data zone.

### Response Handling Rules

The primary inference policy used by the notebook scenarios follows this response-handling matrix. "Trip Breaker" applies to the backend that returned the response. "Caller Codes" lists the recovery code first and the exhausted terminal code second when both are possible.

| Backend Code | Trip Breaker | Retry     | Caller Codes | Category  | Severity | Handling                                                                                         |
| ------------ | ------------ | --------- | ------------ | --------- | -------- | ------------------------------------------------------------------------------------------------ |
| 200          | -            | -         | 200          | Success   | None     | Return the successful response.                                                                  |
| 400          | No           | No        | 400          | Client    | Low      | Return unchanged; may indicate an invalid request or content filtering.                          |
| 401          | No           | No        | 401          | Auth      | Medium   | Return unchanged; correct backend authentication.                                                |
| 403          | No           | No        | 403          | AuthZ     | Medium   | Return unchanged; correct backend authorization.                                                 |
| 404          | No           | No        | 404          | Config    | Medium   | Return unchanged; correct the backend URL or deployment name.                                    |
| 408          | Yes          | Yes       | 200 or 408   | Timeout   | Medium   | Retry another backend; return the explicit HTTP timeout if the fallback chain is exhausted.      |
| 409          | No           | Sometimes | 200 or 409   | Conflict  | Medium   | Retry only when `Retry-After` marks the conflict as transient.                                   |
| 429          | Yes          | Yes       | 200 or 429   | Capacity  | Medium   | Retry another eligible backend; return the final `429` unchanged if all fallbacks are exhausted. |
| 499          | Yes          | Yes       | 200 or 499   | Custom    | Medium   | Retry another backend when PTU exhaustion is represented by a transformed `408`.                 |
| 500          | Yes          | Yes       | 200 or 503   | Infra     | High     | Retry another eligible backend; normalize an exhausted chain to `503`.                           |
| 502          | Yes          | Yes       | 200 or 503   | Infra     | High     | Retry another eligible backend; normalize an exhausted chain to `503`.                           |
| 503          | Yes          | Yes       | 200 or 503   | Infra     | High     | Retry another eligible backend; normalize an exhausted chain to `503`.                           |
| 504          | Yes          | Yes       | 200 or 503   | Infra     | High     | Retry another eligible backend; normalize an exhausted chain to `503`.                           |
| null         | No           | Yes       | 200 or 503   | Transport | High     | Retry after no backend response; normalize handled transport failures to `503`.                  |

The sample also deploys `POST /inference/gpt-5-1-retry-tracked/chat/completions` with [inference-api-policy-with-retry-tracked.xml](apim-policies/inference-api-policy-with-retry-tracked.xml). This optional comparison route records the earliest future `Retry-After` value and returns a rewritten `429` only when every attempt in the bounded retry chain returns `429`. The notebook does not call this route or include it in its KQL, charts, assertions, or local report because exhausting the retry budget is intentionally uncommon.

### Failure Test Coverage

The notebook runs deterministic gateway contract probes before its capacity scenarios. These probes verify a valid `200`, an Azure OpenAI `400` from malformed JSON, an APIM `401` from a missing subscription key, and an APIM `404` from an unknown operation. The `400` also verifies `X-Backend-Retry: 0`, proving that client errors pass through without retry. The pressure scenarios exercise organic `429` handling against the intentionally small deployments. The remaining backend statuses require a controllable fault origin because Azure OpenAI does not provide a supported "return this status" test switch.

| Condition                   | Automated here             | Recommended controlled test                                                                                                                                | Expected evidence                                                                                               |
| --------------------------- | -------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| `200`                       | Yes                        | Send a valid small chat-completions request.                                                                                                               | `200` and `X-Backend-Retry: 0`.                                                                                 |
| `400`                       | Yes                        | Send truncated JSON with `Content-Type: application/json`.                                                                                                 | Backend `400`, caller `400`, and `X-Backend-Retry: 0`.                                                          |
| `401`                       | Yes                        | Omit the APIM subscription key.                                                                                                                            | Gateway `401`; the inference policy is not entered.                                                             |
| `403`                       | No                         | On an isolated deployment, remove **Cognitive Services OpenAI User** from APIM or add a temporary deny policy. Restore access immediately after the probe. | Backend/caller `403` and no retry.                                                                              |
| `404`                       | Yes                        | Call an unknown APIM operation. For a backend-side variant, temporarily target a nonexistent model deployment in an isolated backend.                      | `404` and no retry.                                                                                             |
| `408`                       | No                         | Return an explicit `408` from the controlled fault origin.                                                                                                 | Immediate circuit trip and backend failover; an exhausted chain keeps `408`.                                    |
| `409` without `Retry-After` | No                         | Use a local fault server, Mockoon, WireMock, or a temporary Container App that returns `409` without the header.                                           | One attempt; caller keeps `409`.                                                                                |
| `409` with `Retry-After`    | No                         | Return `409` plus `Retry-After: 1` from the controlled fault origin.                                                                                       | Retry count increases, but the backend circuit does not open.                                                   |
| `429`                       | Yes, workload-dependent    | Run the pressure cells. For deterministic CI, return `429` plus `Retry-After` from a controlled fault origin.                                              | Backend selection avoids the constrained backend; an exhausted primary route returns the final backend `429`.   |
| `499`                       | No                         | Transform a PTU-exhaustion `408` into `499`, or return `499` from the controlled fault origin.                                                             | Immediate circuit trip and backend failover; an exhausted chain keeps `499`.                                    |
| `500`                       | No                         | Return an explicit `500` from the controlled fault origin.                                                                                                 | Immediate circuit trip and backend failover; an exhausted chain becomes generic `503`.                          |
| `502`                       | No                         | Return an explicit `502` from the controlled fault origin.                                                                                                 | Immediate circuit trip and backend failover.                                                                    |
| `503`                       | Organic but not guaranteed | Return `503`, optionally with `Retry-After`, from the controlled fault origin.                                                                             | Immediate failover; an exhausted chain becomes generic `503`.                                                   |
| `504`                       | No                         | Return an explicit `504`; separately delay the origin beyond the APIM forwarding timeout to test transport timeout behavior.                               | HTTP `504` trips the circuit; timeout produces no backend HTTP response but is retried and normalized to `503`. |
| DNS/connection failure      | No                         | Point one isolated backend at a reserved nonexistent host such as `https://unresolvable.invalid`.                                                          | `BackendConnectionFailure`, retries, then generic `503` if all destinations fail.                               |
| TLS failure                 | No                         | Point an isolated backend at a host with an expired certificate or a certificate-name mismatch while TLS validation remains enabled.                       | Backend connection failure, retries, and no certificate detail disclosed to the caller.                         |
| Caller disconnect           | No                         | Start a streaming or deliberately slow request, then abort the client socket or use `curl --max-time 1`.                                                   | Native client-connection/cancellation telemetry; this is not backend failover.                                  |

Use a separate APIM API/backend pool or a disposable deployment for controlled origin tests. Do not add public fault-injection headers to the production-shaped inference APIs, and do not remove role assignments from a shared environment. A nonexistent backend hostname is useful for DNS failure, but it does **not** simulate a client disconnect: DNS happens between APIM and the backend, while a client disconnect happens between the caller and APIM.

For the HTTP fault cases, a minimal local origin can return the requested status and optional `Retry-After` header. Expose it only to the test APIM network path, register one backend per region/priority under test, and apply the same inference policy and breaker configuration. Run each case twice: once with a later healthy pool member to prove recovery, and once with every member faulted to prove the terminal caller contract. Inspect `X-Backend-Retry`, `ResponseCode`, `BackendResponseCode`, `LastErrorReason`, and the compact `InferenceAttempt` trace records.

### Model Deployments

Deployments below use regional `Standard` for the primary model and US `DataZoneStandard` for the secondary, each at `1` thousand tokens per minute (TPM). This deliberately small capacity makes concentrated `429`-driven failover practical to observe; it is not production sizing advice.

| Region           | Label | Deployment       | Model          | Version      | Simulates          |
| ---------------- | ----- | ---------------- | -------------- | ------------ | ------------------ |
| East US 2        | A     | `a-gpt-5-1`      | `gpt-5.1`      | `2025-11-13` | In-region PTU      |
| East US 2        | B     | `b-gpt-5-1`      | `gpt-5.1`      | `2025-11-13` | In-region PAYG     |
| East US 2        | C     | `c-gpt-5-4-mini` | `gpt-5.4-mini` | `2026-03-17` | In-region PTU      |
| East US 2        | D     | `d-gpt-5-4-mini` | `gpt-5.4-mini` | `2026-03-17` | In-region PAYG     |
| West US 3        | D     | `d-gpt-5-1`      | `gpt-5.1`      | `2025-11-13` | Out-of-region PTU  |
| West US 3        | E     | `e-gpt-5-1`      | `gpt-5.1`      | `2025-11-13` | Out-of-region PAYG |
| West US 3        | F     | `f-gpt-5-4-mini` | `gpt-5.4-mini` | `2026-03-17` | Out-of-region PTU  |
| South Central US | G     | `g-gpt-5-1`      | `gpt-5.1`      | `2025-11-13` | Out-of-region PAYG |
| South Central US | H     | `h-gpt-5-4-mini` | `gpt-5.4-mini` | `2026-03-17` | Out-of-region PAYG |

> **Model lifecycle note:** Azure OpenAI models move through `GenerallyAvailable`, `Legacy`, and `Deprecating` lifecycle states, and Legacy or Deprecating models eventually stop accepting new deployments. This sample owns its selections from the approved catalog. Before deploying, confirm the lifecycle status and deprecation date for any model in your target regions with `az cognitiveservices model list --location <region> --query "value[?model.name=='<model-name>'].model.lifecycleStatus"`.

### Load Balancer Configuration

The following table is the source of truth for both model-safe APIM backend pools. APIM selects the lowest available priority first and distributes requests among available members at the same priority in proportion to their weights.

The routing rules are:

1. **Priority 1 - all PTUs:** Prefer every simulated PTU deployment, with equal weight across regions.
1. **Priority 2 - in-region PAYG:** Use the East US 2 PAYG deployment after all compatible PTUs are unavailable.
1. **Priority 3 - any PAYG:** Distribute traffic across any remaining compatible PAYG deployments, with equal weight when a model has multiple members in this tier.

| Model          | Label | APIM Backend                       | Capacity Tier      | Priority | Weight |
| -------------- | ----- | ---------------------------------- | ------------------ | -------- | ------ |
| `gpt-5.1`      | A     | `gpt-5-1-PTU-eastus2`              | In-region PTU      | 1        | 50     |
| `gpt-5.1`      | D     | `gpt-5-1-PTU-westus3`              | Out-of-region PTU  | 1        | 50     |
| `gpt-5.1`      | B     | `gpt-5-1-PAYG-eastus2`             | In-region PAYG     | 2        | 100    |
| `gpt-5.1`      | E     | `gpt-5-1-PAYG-westus3`             | Out-of-region PAYG | 3        | 50     |
| `gpt-5.1`      | G     | `gpt-5-1-PAYG-southcentralus`      | Out-of-region PAYG | 3        | 50     |
| `gpt-5.4-mini` | C     | `gpt-5-4-mini-PTU-eastus2`         | In-region PTU      | 1        | 50     |
| `gpt-5.4-mini` | F     | `gpt-5-4-mini-PTU-westus3`         | Out-of-region PTU  | 1        | 50     |
| `gpt-5.4-mini` | D     | `gpt-5-4-mini-PAYG-eastus2`        | In-region PAYG     | 2        | 100    |
| `gpt-5.4-mini` | H     | `gpt-5-4-mini-PAYG-southcentralus` | Out-of-region PAYG | 3        | 100    |

## 🛩️ Lab Components

This lab adds the following to an existing APIM infrastructure:

- Three regional Azure OpenAI resources containing five `Standard` and four `DataZoneStandard` model deployments at `1` thousand TPM each.
- Nine concrete APIM backends named using `<model>-<PTU|PAYG>-<region>`, each with TLS validation and separate circuit breakers for capacity, sustained internal errors, and immediate gateway or availability failures.
- Model-specific APIM backends and one backend pool per model, so a retry never crosses to an incompatible deployment and circuit-breaker state remains isolated. APIM tracks circuit-breaker state at the backend resource; if models shared a backend, a `429` or another configured failure from one model could suppress traffic to a healthy model on that same backend.
- Three AI Gateway APIs with managed identity authentication to Azure OpenAI. Both exercised routes permit two retries after the initial attempt, for three total attempts. This may already be more than sufficient for interactive traffic. The bounded limit is independent of pool size because failed backends are removed from selection by their circuit breakers. Members separated by `/` share a priority and have equal weights.
- An optional `POST /inference/gpt-5-1-retry-tracked/chat/completions` route that shares the gpt-5.1 pool and demonstrates minimum `Retry-After` tracking. It is deployed for manual comparison and excluded from the notebook's automated traffic and verification.
- Model-specific retry policies that buffer the POST body while immediately retrying conditional conflicts, throttling, and listed infrastructure failures; emit an information-level trace after every backend attempt; return caller-visible retry counts; and return a generic `503` when infrastructure failover is exhausted. Only the optional comparison policy caches the soonest recovery time and rewrites retry-budget `429` exhaustion.
- APIM AI Gateway diagnostics using the infrastructure-provided Log Analytics workspace and Application Insights component, plus a workbook for terminal outcomes, retry trails, individual backend-attempt duration, total APIM duration, backend distribution, APIM errors, token coverage, API surface, streaming mode, estimated token cost, and latency.
- An optional Standard Event Hubs namespace, telemetry hub, and `external-observability` consumer group in the APIM region for downstream stream processors, SIEM platforms, or external analytics systems.

### Observability Signals

Every inference call produces one `ApiManagementGatewayLogs` row and one Application Insights `AppRequests` row. APIM also emits one `AppDependencies` row for each forwarded backend call, so a retried request has multiple dependency rows under the same `OperationId`. The workbook and KQL files preserve the difference between the APIM caller response and the final backend response so an operator can determine whether APIM recovered, transformed the result, or exhausted fallback capacity.

| Signal                       | Source                                                                                 | What it explains                                                                                                                       |
| ---------------------------- | -------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| Caller-visible response      | `ApiManagementGatewayLogs.ResponseCode`                                                | The HTTP status ultimately returned by APIM.                                                                                           |
| Caller-visible retries       | `X-Backend-Retry` response header                                                      | The number of backend retries absorbed by APIM after the initial attempt. A healthy-path response normally returns `0`.                |
| Final backend response       | `ApiManagementGatewayLogs.BackendResponseCode`                                         | The HTTP status from the last selected Azure OpenAI backend.                                                                           |
| Final backend placement      | `ApiManagementGatewayLogs.BackendId`, `BackendUrl`                                     | The concrete backend used for the final attempt.                                                                                       |
| AOAI account instance        | First DNS label parsed from `ApiManagementGatewayLogs.BackendUrl`                      | The Azure OpenAI account resource that serviced the final backend request; empty when APIM recorded no backend call.                   |
| Retry trail                  | `ApiManagementGatewayLogs.TraceRecords`                                                | Attempt budget, backend URL, status, and optional `Retry-After`; workbook KQL derives the member ID from the deployment path.          |
| Individual attempt duration  | `AppDependencies.DurationMs` joined to `AppRequests` by `OperationId`                  | The duration of each failed or successful backend call in a retry chain.                                                               |
| Total APIM duration          | `ApiManagementGatewayLogs.TotalTime` or `AppRequests.DurationMs`                       | End-to-end time from APIM receiving the request until it completes, including retries and policy processing.                           |
| Exhausted fallback           | `ApiManagementGatewayLogs.ResponseCode`, `BackendResponseCode`, and `LastErrorReason`  | The workbook derives whether APIM returned capacity exhaustion as `429` or normalized infrastructure or transport exhaustion to `503`. |
| Native APIM failures         | `Errors`, `LastErrorSource`, `LastErrorReason`, `LastErrorSection`, `LastErrorMessage` | Pipeline failures that are not ordinary Azure OpenAI HTTP responses.                                                                   |
| LLM usage and message chunks | `ApiManagementGatewayLlmLog` joined by `CorrelationId`                                 | Model deployment, token usage, and whether prompt/completion message telemetry arrived.                                                |

The sample includes copy-paste KQL for aggregated outcomes, backend distribution, retry-attempt duration, failure taxonomy, telemetry coverage, API delivery modes, estimated token cost, and a per-request investigation view. The workbook's **Failover Trails** tab groups **Retried Backend Requests** by operation ID for drill-down, labels each dependency attempt as `X/Y`, and repeats the complete APIM duration for context. See the [query catalog](queries/README.md) for parameters, signal sources, and investigation guidance.

- [api-delivery-modes.kql](queries/api-delivery-modes.kql) - Chat Completions or Responses API usage split by streaming mode.
- [failover-outcomes.kql](queries/failover-outcomes.kql) - Caller-visible outcomes, final backend outcomes, and retry statistics.
- [backend-distribution.kql](queries/backend-distribution.kql) - Final backend placement, status distribution, and latency.
- [failure-analysis.kql](queries/failure-analysis.kql) - Recovered failovers, exhausted chains, backend failures, and APIM pipeline errors.
- [llm-telemetry-coverage.kql](queries/llm-telemetry-coverage.kql) - Token and prompt/completion message-chunk coverage for successful calls.
- [request-details.kql](queries/request-details.kql) - Joined per-request gateway, retry, failure, and LLM telemetry for incident investigation.
- [token-throughput.kql](queries/token-throughput.kql) - Token volume by API, backend, and model.
- [token-cost-allocation.kql](queries/token-cost-allocation.kql) - Model-aware token-cost estimate by final backend, API surface, and delivery mode.

### Token Cost Rate Configuration

The workbook's **AI Usage & Cost** tab estimates token charges from prompt and completion token counts. Configure the four model-specific rate parameters at the top of the workbook with your current cost per 1,000 tokens. Rates default to `0`, and affected rows display `Configure model rates`, so an unconfigured workbook does not present stale public pricing as authoritative.

The estimate covers token-bearing requests found in `ApiManagementGatewayLlmLog`. It does not model PTU commitments, cached-input discounts, Batch pricing, taxes, negotiated adjustments, or requests without token telemetry. Validate the configured rates and resulting allocation against Azure Cost Management before using it for financial reporting or showback.

### Per-Request Service Tier Requirement

Priority-processing attribution must be recorded for each Azure OpenAI backend request. Aggregate Azure Monitor dimensions such as `ServiceTierRequest` and `ServiceTierResponse` are useful for fleet trends, but they cannot replace per-request evidence or be correlated reliably with one APIM `CorrelationId`.

Azure OpenAI returns the effective `service_tier` as top-level response metadata, normally `default` or `priority`. Treat that value as applying to the complete backend request, including every chunk in one successful stream. Do not infer the effective tier from the requested tier, deployment configuration, APIM pool priority, or another request. One APIM frontend request can make multiple backend attempts during failover, and each attempt is a separate Azure OpenAI request that can have its own effective tier. The caller-visible stream comes from the final successful attempt.

APIM's native LLM diagnostic pipeline already recognizes a terminal streaming usage event and writes its token counts to `ApiManagementGatewayLlmLog` when `stream_options.include_usage = true`. This is how streaming tokens can be captured without a policy-level response-body read. However, the current LLM log schema does not expose `service_tier`, and APIM policies do not provide a callback for inspecting individual SSE events as they pass through the gateway. Reading `context.Response.Body` in an outbound policy would buffer or consume the response and is therefore not the low-impact streaming solution.

Use these per-request extraction rules:

- For Chat Completions streaming, inspect SSE events incrementally and retain the latest nonempty `service_tier`. The final JSON event before `data: [DONE]` can be inspected, including the terminal usage event when `stream_options.include_usage = true`; the consumer does not need to retain or reparse the complete stream.
- For non-streaming responses, parse the completed JSON response once and read its top-level `service_tier`. APIM's policy body API must read the complete response body even if the property appears near the beginning of the serialized JSON.
- Correlate the captured value with `x-ms-client-request-id` or the APIM correlation ID and record `unknown` when the response omits the field. Do not substitute an aggregate result.

This sample's current `ApiManagementGatewayLlmLog` queries provide per-request token attribution but do not yet claim per-request priority-processing attribution. A production implementation that requires `service_tier` must add the streaming-aware consumer described above, or wait for the native APIM LLM diagnostic schema to expose the field.

### Managed Identity And Privacy

The inference API policies authenticate every selected backend request with APIM's system-assigned managed identity and the **Cognitive Services OpenAI User** role. They never store or forward an Azure OpenAI API key. For learning and testing, the infrastructure's global APIM policy returns the selected backend URL in the `X-Backend-URL` response header so the notebook can record routing decisions. Disable `revealBackendApiInfo` for production-like environments. Each inference policy returns `X-Backend-Retry`, including when fallback is exhausted, so callers can see how many backend failures APIM absorbed after the initial attempt. Exhausted infrastructure and transport failures receive a generic `503` response without backend identity or placement information.

This learning sample enables LLM prompt and completion message logging. Treat the Log Analytics workspace as sensitive. Before production use, review retention and role-based access, then disable message capture or reduce logged message size when full prompt/completion bodies are not required. The workbook reports chunk counts for completeness but intentionally does not render prompt or completion bodies.

### Optional Event Hub Export

Set `enable_event_hub_export = True` under _USER CONFIGURATION_ in [create.ipynb](create.ipynb) to stream the APIM diagnostic feed to a sample-scoped Event Hub while retaining Log Analytics ingestion and workbook views. The option defaults to `False` so the normal sample deployment does not add Event Hubs cost. When enabled, the sample deploys a Standard Event Hubs namespace in the selected infrastructure/APIM region, a non-compacted `apim-inference-failover` hub, and an `external-observability` consumer group for downstream processors.

The Event Hub receives the same broad APIM diagnostic stream configured for Log Analytics: `GatewayLogs`, `GatewayLlmLogs`, `WebSocketConnectionLogs`, and `AllMetrics`. This includes caller-visible responses, final backend responses, backend placement, policy `TraceRecords`, native APIM errors, model and token telemetry, and logged prompt/completion message chunks. Workbook calculations are derived views rather than emitted events, so external processors should reconstruct their preferred aggregations from the raw stream.

Treat the Event Hub stream as sensitive for the same reason as the Log Analytics workspace: prompt and completion content can be present. Apply appropriate retention, network controls, role-based access, and consumer-side data handling before using the option beyond the lab. The sample creates the namespace authorization rule required by Azure Monitor diagnostic streaming but does not expose its connection string.

Gateway ingress exposure follows the selected infrastructure: choose a Private Link or VNet architecture when private ingress is required, while the notebook keeps Simple API Management as its approachable default.

Routine probes intentionally do not perform inference: recurring multi-location model calls would consume request and token budgets while still providing an incomplete capacity signal. The notebook harness sends explicit inference traffic when a live readiness or failover observation is needed.

## ⚙️ Configuration

Choose `sample_models` in [create.ipynb](create.ipynb) from [ApprovedModel](../../shared/python/ai_models.py). Check availability and quota in every deployment region before changing models or SKUs.

The deployment cell checks the selected snapshots, OpenAI account kind, all three regions, SKUs, and advertised capacity before creating prerequisite infrastructure or sample resources. Blocking diagnostics explain incompatible or unverifiable requirements and how to update the sample. Lifecycle warnings and unknown retirement dates remain visible. This live preflight does not reserve quota or guarantee capacity, deployment permissions, or API compatibility.

The secondary uses `secondary_deployment_sku = 'DataZoneStandard'` explicitly. The primary remains regional `Standard`; changing the account kind to Foundry does not make an unsupported model/SKU combination valid. For the secondary, account regions identify endpoints only: inference may run anywhere within the US data zone. Confirm each exact snapshot and its supported SKUs with `az cognitiveservices model list --location <region>`.

Existing OpenAI account names, managed identity access, and the primary route remain unchanged. The optional Bicep `secondaryDeploymentSku` parameter defaults to `Standard` for older callers with compatible models; the notebook passes its explicit choice. Secondary APIs, backends, and model deployments use the new catalog-derived names. Incremental deployment does not delete older sample resources. Workbook parameter names remain stable, but review any saved secondary token rates against the replacement model's pricing. The separate [Load Balancer Configuration](APIM%20Load%20Balancer%20Config.md) retains its independently chosen production model.

1. Deploy any [infrastructure architecture](../../README.md#list-of-infrastructures), with [Simple API Management](../../infrastructure/simple-apim/README.md) as the notebook default.
1. Open [create.ipynb](create.ipynb) and adjust only values under _USER CONFIGURATION_ if necessary.
1. To externalize the APIM diagnostic feed, set `enable_event_hub_export = True` under _USER CONFIGURATION_. Leave the default `False` value in place when Event Hub streaming is not needed.
1. Run all notebook cells to deploy the model constellation, APIs, workbook, controlled inference requests, and telemetry charts.
1. Increase `max_completion_tokens` only when the initial traffic does not produce sufficient concentrated pressure for failover observation; requests consume real Azure OpenAI tokens.

## 🖼️ Expected Results

After the traffic cells run and telemetry ingestion completes, the notebook plots terminal outcomes and token usage while the workbook provides longer-lived views of:

- A self-contained local HTML report linked at the end of the run, with assertion totals, scenario outcomes, response-time graphs, available telemetry tables and graphs, and Azure exploration links.
- Per-run response-time charts for baseline, sustained-pressure, paced-recovery, and terminal-burst scenarios, colored by URL-derived backend index and annotated with captured `X-Backend-URL` values.
- Caller-visible `X-Backend-Retry` counts that expose how many backend failures APIM absorbed before returning each response.
- Caller-visible APIM response codes versus final backend response codes.
- Concrete final-backend distribution using gateway-recorded backend IDs and URLs.
- Per-request retry trails, recovered failovers, and terminal fallback exhaustion.
- Native APIM pipeline failures from `Errors` and `LastError*` fields.
- Prompt, completion, and total tokens by model route, plus successful-request token coverage and message-chunk statistics.
- Chat Completions and Responses API usage by streaming or non-streaming delivery mode when those request types reach the sample APIs.
- Estimated token cost by final AOAI account and backend, model, API surface, and delivery mode after current model rates are configured in the workbook.
- Total and backend latency trends during controlled pressure.
- Joined request exploration by `CorrelationId` without rendering sensitive prompt or completion bodies.

## 🧹 Clean Up

The sample resources live in the selected infrastructure resource group. Remove the sample deployment or clean up the infrastructure resource group after experimenting to stop Azure OpenAI and APIM charges.

## 🔗 Additional Resources

- [Backends in API Management](https://learn.microsoft.com/azure/api-management/backends)
- [Authenticate and authorize access to LLM APIs by using API Management](https://learn.microsoft.com/azure/api-management/api-management-authenticate-authorize-ai-apis)
- [Diagnostic settings in Azure Monitor](https://learn.microsoft.com/azure/azure-monitor/platform/diagnostic-settings)
- [Azure Event Hubs documentation](https://learn.microsoft.com/azure/event-hubs/)
- [Azure OpenAI quotas and limits](https://learn.microsoft.com/azure/ai-services/openai/quotas-limits)
