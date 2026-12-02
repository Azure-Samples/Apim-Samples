// ------------------------------
//    PARAMETERS
// ------------------------------

@description('Location to be used for sample-scoped resources. Defaults to the resource group location.')
param location string = resourceGroup().location

@description('The unique suffix to append. Defaults to a unique string based on subscription and resource group IDs.')
param resourceSuffix string = uniqueString(subscription().id, resourceGroup().id)

@description('Name of the existing API Management service.')
param apimName string = 'apim-${resourceSuffix}'

@description('Deployment index for readable sample resource naming.')
param index int = 1

@description('Name of the existing infrastructure-deployed Application Insights component to reuse for API diagnostics.')
param appInsightsName string = 'appi-${resourceSuffix}'

@description('Name of the existing infrastructure-deployed Log Analytics workspace to reuse for AI Gateway telemetry.')
param logAnalyticsWorkspaceName string = 'log-${resourceSuffix}'

@description('Array of inference APIs assembled by the notebook.')
param apis array = []

@description('Deploy a regional Event Hub and stream APIM logs and metrics for external consumers.')
param enableEventHubExport bool = false

@description('Primary Azure OpenAI model name supplied by the generated Python enum from shared/ai-models.json.')
param primaryModelName string

@description('Primary Azure OpenAI model snapshot version supplied by the generated Python enum from shared/ai-models.json.')
param primaryModelVersion string

@description('Secondary Azure OpenAI model name supplied by the generated Python enum from shared/ai-models.json.')
param secondaryModelName string

@description('Secondary Azure OpenAI model snapshot version supplied by the generated Python enum from shared/ai-models.json.')
param secondaryModelVersion string

@description('Secondary model deployment SKU. The notebook selects DataZoneStandard; Standard remains the default for existing template callers with supported model snapshots.')
@allowed(['Standard', 'DataZoneStandard', 'GlobalStandard'])
param secondaryDeploymentSku string = 'Standard'


// ------------------------------
//    VARIABLES
// ------------------------------

@description('Resource ID of the Cognitive Services OpenAI User built-in role assigned to the APIM managed identity.')
var primaryModelSlug = replace(primaryModelName, '.', '-')
var secondaryModelSlug = replace(secondaryModelName, '.', '-')

var openAiUserRoleDefinitionId = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd')

@description('Suffix for the optional Event Hub-only APIM diagnostic setting associated with this sample.')
var eventHubDiagnosticsSuffix = 'inference-failover-eventhub-${index}'

@description('Display name of the telemetry workbook deployed for this sample.')
var workbookName = 'APIM Inference Failover ${index}'

@description('Deterministic resource name of the telemetry workbook.')
var workbookResourceName = guid(resourceGroup().id, 'inference-failover', string(index))

@description('Name of the optional Event Hubs namespace deployed in the APIM region.')
var eventHubNamespaceName = 'evhns-if-${index}-${take(resourceSuffix, 6)}'

@description('Name of the optional Event Hub receiving APIM telemetry.')
var eventHubName = 'apim-inference-failover'

@description('Name of the optional Event Hub consumer group for external observability processors.')
var eventHubConsumerGroupName = 'external-observability'

@description('Regional Azure OpenAI resources used as the source of model-safe backend destinations.')
var aoaiAccounts = [
  {
    name: 'oai-if-eastus2-${index}-${take(resourceSuffix, 6)}'
    location: 'eastus2'
  }
  {
    name: 'oai-if-westus3-${index}-${take(resourceSuffix, 6)}'
    location: 'westus3'
  }
  {
    name: 'oai-if-southcentral-${index}-${take(resourceSuffix, 6)}'
    location: 'southcentralus'
  }
]
@description('Azure OpenAI model deployments and their concrete APIM backend identity labels.')
var deployments = [
  {
    accountIndex: 0
    backendName: '${primaryModelSlug}-PTU-eastus2'
    deploymentName: 'a-${primaryModelSlug}'
    modelName: primaryModelName
    modelVersion: primaryModelVersion
    sku: 'Standard'
    region: 'eastus2'
    route: 'In-region PTU'
  }
  {
    accountIndex: 1
    backendName: '${primaryModelSlug}-PTU-westus3'
    deploymentName: 'd-${primaryModelSlug}'
    modelName: primaryModelName
    modelVersion: primaryModelVersion
    sku: 'Standard'
    region: 'westus3'
    route: 'Out-of-region PTU'
  }
  {
    accountIndex: 0
    backendName: '${primaryModelSlug}-PAYG-eastus2'
    deploymentName: 'b-${primaryModelSlug}'
    modelName: primaryModelName
    modelVersion: primaryModelVersion
    sku: 'Standard'
    region: 'eastus2'
    route: 'In-region PAYG'
  }
  {
    accountIndex: 1
    backendName: '${primaryModelSlug}-PAYG-westus3'
    deploymentName: 'e-${primaryModelSlug}'
    modelName: primaryModelName
    modelVersion: primaryModelVersion
    sku: 'Standard'
    region: 'westus3'
    route: 'Out-of-region PAYG'
  }
  {
    accountIndex: 2
    backendName: '${primaryModelSlug}-PAYG-southcentralus'
    deploymentName: 'g-${primaryModelSlug}'
    modelName: primaryModelName
    modelVersion: primaryModelVersion
    sku: 'Standard'
    region: 'southcentralus'
    route: 'Out-of-region PAYG'
  }
  {
    accountIndex: 0
    backendName: '${secondaryModelSlug}-PTU-eastus2'
    deploymentName: 'c-${secondaryModelSlug}'
    modelName: secondaryModelName
    modelVersion: secondaryModelVersion
    sku: secondaryDeploymentSku
    region: 'eastus2'
    route: 'In-region PTU'
  }
  {
    accountIndex: 1
    backendName: '${secondaryModelSlug}-PTU-westus3'
    deploymentName: 'f-${secondaryModelSlug}'
    modelName: secondaryModelName
    modelVersion: secondaryModelVersion
    sku: secondaryDeploymentSku
    region: 'westus3'
    route: 'Out-of-region PTU'
  }
  {
    accountIndex: 0
    backendName: '${secondaryModelSlug}-PAYG-eastus2'
    deploymentName: 'd-${secondaryModelSlug}'
    modelName: secondaryModelName
    modelVersion: secondaryModelVersion
    sku: secondaryDeploymentSku
    region: 'eastus2'
    route: 'In-region PAYG'
  }
  {
    accountIndex: 2
    backendName: '${secondaryModelSlug}-PAYG-southcentralus'
    deploymentName: 'h-${secondaryModelSlug}'
    modelName: secondaryModelName
    modelVersion: secondaryModelVersion
    sku: secondaryDeploymentSku
    region: 'southcentralus'
    route: 'Out-of-region PAYG'
  }
]


// ------------------------------
//    EXISTING INFRASTRUCTURE RESOURCES
// ------------------------------

// https://learn.microsoft.com/azure/templates/microsoft.apimanagement/service
resource apimService 'Microsoft.ApiManagement/service@2024-06-01-preview' existing = {
  name: apimName
}

// https://learn.microsoft.com/azure/templates/microsoft.insights/components
resource appInsights 'Microsoft.Insights/components@2020-02-02' existing = {
  name: appInsightsName
}

// https://learn.microsoft.com/azure/templates/microsoft.operationalinsights/workspaces
resource logAnalyticsWorkspace 'Microsoft.OperationalInsights/workspaces@2022-10-01' existing = {
  name: logAnalyticsWorkspaceName
}


// ------------------------------
//    OPTIONAL EVENT HUB EXPORT
// ------------------------------

// Azure Monitor requires regional resources to export diagnostics to an Event Hubs namespace in the same region.
// The notebook passes its infrastructure/APIM region as the sample location parameter.
// https://learn.microsoft.com/azure/templates/microsoft.eventhub/namespaces
resource eventHubNamespace 'Microsoft.EventHub/namespaces@2024-01-01' = if (enableEventHubExport) {
  name: eventHubNamespaceName
  location: location
  sku: {
    name: 'Standard'
    tier: 'Standard'
    capacity: 1
  }
  properties: {
    disableLocalAuth: false
    isAutoInflateEnabled: true
    kafkaEnabled: false
    maximumThroughputUnits: 5
    minimumTlsVersion: '1.2'
    publicNetworkAccess: 'Enabled'
    zoneRedundant: false
  }
}

// Azure Monitor diagnostic streaming does not support compacted event hubs.
// https://learn.microsoft.com/azure/templates/microsoft.eventhub/namespaces/eventhubs
resource eventHub 'Microsoft.EventHub/namespaces/eventhubs@2024-01-01' = if (enableEventHubExport) {
  name: eventHubName
  parent: eventHubNamespace
  properties: {
    messageRetentionInDays: 7
    partitionCount: 4
    status: 'Active'
  }
}

// Provide a dedicated consumer-group checkpoint scope for downstream observability processors.
// https://learn.microsoft.com/azure/templates/microsoft.eventhub/namespaces/eventhubs/consumergroups
resource eventHubConsumerGroup 'Microsoft.EventHub/namespaces/eventhubs/consumergroups@2024-01-01' = if (enableEventHubExport) {
  name: eventHubConsumerGroupName
  parent: eventHub
  properties: {}
}

// Azure Monitor diagnostic streaming requires Manage, Send, and Listen permissions on a namespace authorization rule.
// https://learn.microsoft.com/azure/templates/microsoft.eventhub/namespaces/authorizationrules
resource eventHubExportAuthorizationRule 'Microsoft.EventHub/namespaces/authorizationRules@2024-01-01' = if (enableEventHubExport) {
  name: 'diagnostic-export'
  parent: eventHubNamespace
  properties: {
    rights: [
      'Listen'
      'Send'
      'Manage'
    ]
  }
}


// ------------------------------
//    AZURE OPENAI DEPLOYMENTS
// ------------------------------

// https://learn.microsoft.com/azure/templates/microsoft.cognitiveservices/accounts
resource openAiAccounts 'Microsoft.CognitiveServices/accounts@2024-10-01' = [for account in aoaiAccounts: {
  name: account.name
  location: account.location
  kind: 'OpenAI'
  sku: {
    name: 'S0'
  }
  properties: {
    customSubDomainName: account.name
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled'
  }
}]

// Both model SKUs use PAYG capacity. The PTU/PAYG label is only the route tier being simulated.
// https://learn.microsoft.com/azure/templates/microsoft.cognitiveservices/accounts/deployments
@batchSize(1)
resource openAiDeployments 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = [for deployment in deployments: {
  name: deployment.deploymentName
  parent: openAiAccounts[deployment.accountIndex]
  sku: {
    name: deployment.sku
    capacity: 1
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: deployment.modelName
      version: deployment.modelVersion
    }
  }
}]

// https://learn.microsoft.com/azure/templates/microsoft.authorization/roleassignments
resource apimOpenAiRoleAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (account, accountIndex) in aoaiAccounts: {
  name: guid(openAiAccounts[accountIndex].id, apimService.id, openAiUserRoleDefinitionId)
  scope: openAiAccounts[accountIndex]
  properties: {
    principalId: apimService.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: openAiUserRoleDefinitionId
  }
}]


// ------------------------------
//    AI GATEWAY ROUTING
// ------------------------------

// Each backend targets exactly one compatible deployment. Managed identity authentication is applied by the inference API policy for the selected backend.
module inferenceBackends '../../shared/bicep/modules/apim/v1/backend.bicep' = [for (deployment, deploymentIndex) in deployments: {
  name: 'backend-${deployment.backendName}'
  params: {
    apimName: apimName
    backendName: deployment.backendName
    backendDescription: '${deployment.route}: ${deployment.deploymentName} (${deployment.modelName})'
    backendType: 'Single'
    url: '${openAiAccounts[deployment.accountIndex].properties.endpoint}openai/deployments/${deployment.deploymentName}'
    tls: {
      validateCertificateChain: true
      validateCertificateName: true
    }
    circuitBreaker: {
      rules: [
        {
          // APIM allows only one circuit breaker rule per backend, so all failure
          // signals share one rule. The first 408, 429, 499, 500, 502, 503, or 504 response
          // trips this backend's circuit. acceptRetryAfter honors the Retry-After
          // header on 429 responses when determining how long to avoid the backend.
          name: 'failover-on-capacity-or-infrastructure-failure'
          acceptRetryAfter: true
          failureCondition: {
            count: 1
            interval: 'PT1M'
            statusCodeRanges: [
              {
                min: 408
                max: 408
              }
              {
                min: 429
                max: 429
              }
              {
                min: 499
                max: 500
              }
              {
                min: 502
                max: 504
              }
            ]
          }
          tripDuration: 'PT1M'
        }
      ]
    }
  }
  dependsOn: [
    apimOpenAiRoleAssignments
    openAiDeployments[deploymentIndex]
  ]
}]

module gpt51BackendPool '../../shared/bicep/modules/apim/v1/backend-pool.bicep' = {
  name: 'pool-${primaryModelSlug}'
  params: {
    apimName: apimName
    backendPoolName: 'inference-${primaryModelSlug}-pool'
    backendPoolDescription: '${primaryModelName} routing preference: equal-weight PTUs, in-region PAYG, then equal-weight remaining PAYG.'
    backends: [
      {
        name: '${primaryModelSlug}-PTU-eastus2'
        priority: 1
        weight: 50
      }
      {
        name: '${primaryModelSlug}-PTU-westus3'
        priority: 1
        weight: 50
      }
      {
        name: '${primaryModelSlug}-PAYG-eastus2'
        priority: 2
        weight: 100
      }
      {
        name: '${primaryModelSlug}-PAYG-westus3'
        priority: 3
        weight: 50
      }
      {
        name: '${primaryModelSlug}-PAYG-southcentralus'
        priority: 3
        weight: 50
      }
    ]
  }
  dependsOn: [
    inferenceBackends
  ]
}

module gpt5MiniBackendPool '../../shared/bicep/modules/apim/v1/backend-pool.bicep' = {
  name: 'pool-${secondaryModelSlug}'
  params: {
    apimName: apimName
    backendPoolName: 'inference-${secondaryModelSlug}-pool'
    backendPoolDescription: '${secondaryModelName} routing preference: equal-weight PTUs, in-region PAYG, then remaining PAYG.'
    backends: [
      {
        name: '${secondaryModelSlug}-PTU-eastus2'
        priority: 1
        weight: 50
      }
      {
        name: '${secondaryModelSlug}-PTU-westus3'
        priority: 1
        weight: 50
      }
      {
        name: '${secondaryModelSlug}-PAYG-eastus2'
        priority: 2
        weight: 100
      }
      {
        name: '${secondaryModelSlug}-PAYG-southcentralus'
        priority: 3
        weight: 100
      }
    ]
  }
  dependsOn: [
    inferenceBackends
  ]
}

module apimDiagnostics '../../shared/bicep/modules/apim/v1/diagnostics.bicep' = {
  name: 'diagnostics-inference-failover'
  params: {
    location: location
    apimServiceName: apimName
    apimResourceGroupName: resourceGroup().name
    diagnosticSettingsNameSuffix: 'diagnostics'
    enableApplicationInsights: false
    enableEventHub: false
    enableLlmLogs: true
    enableLogAnalytics: true
    eventHubAuthorizationRuleId: ''
    eventHubName: ''
    logAnalyticsWorkspaceId: logAnalyticsWorkspace.id
  }
}

module apimEventHubDiagnostics '../../shared/bicep/modules/apim/v1/diagnostics.bicep' = if (enableEventHubExport) {
  name: 'diagnostics-inference-failover-eventhub'
  params: {
    location: location
    apimServiceName: apimName
    apimResourceGroupName: resourceGroup().name
    diagnosticSettingsNameSuffix: eventHubDiagnosticsSuffix
    enableApplicationInsights: false
    enableEventHub: true
    enableLlmLogs: true
    enableLogAnalytics: false
    eventHubAuthorizationRuleId: enableEventHubExport ? eventHubExportAuthorizationRule.id : ''
    eventHubName: enableEventHubExport ? eventHub.name : ''
    logAnalyticsWorkspaceId: ''
  }
}

module inferenceApis '../../shared/bicep/modules/apim/v1/api.bicep' = [for api in apis: if (!empty(apis)) {
  name: 'api-${api.name}'
  params: {
    api: api
    apimName: apimName
    appInsightsId: appInsights.id
    appInsightsInstrumentationKey: appInsights.properties.InstrumentationKey
  }
  dependsOn: [
    apimDiagnostics
    gpt51BackendPool
    gpt5MiniBackendPool
  ]
}]


// ------------------------------
//    TELEMETRY WORKBOOK
// ------------------------------

// https://learn.microsoft.com/azure/templates/microsoft.insights/workbooks
resource workbook 'Microsoft.Insights/workbooks@2023-06-01' = {
  name: workbookResourceName
  location: location
  kind: 'shared'
  properties: {
    category: 'APIM'
    displayName: workbookName
    serializedData: string(loadJsonContent('inference-failover.workbook.json'))
    sourceId: logAnalyticsWorkspace.id
    version: '1.0'
  }
}


// ------------------------------
//    OUTPUTS
// ------------------------------

@description('Name of the existing Application Insights component used for API diagnostics.')
output applicationInsightsName string = appInsights.name

@description('Name of the existing Log Analytics workspace used for gateway and LLM telemetry.')
output logAnalyticsWorkspaceName string = logAnalyticsWorkspace.name

@description('Resource ID of the Log Analytics workspace.')
output logAnalyticsWorkspaceId string = logAnalyticsWorkspace.id

@description('Name of the existing APIM service.')
output apimServiceName string = apimService.name

@description('APIM gateway URL.')
output apimResourceGatewayURL string = apimService.properties.gatewayUrl

@description('Display name of the deployed telemetry workbook.')
output workbookName string = workbookName

@description('Resource ID of the deployed telemetry workbook.')
output workbookId string = workbook.id

@description('Whether optional APIM telemetry streaming to Event Hubs is enabled.')
output eventHubExportEnabled bool = enableEventHubExport

@description('Resource ID of the optional Event Hubs namespace.')
output eventHubNamespaceId string = enableEventHubExport ? eventHubNamespace.id : ''

@description('Name of the optional Event Hubs namespace.')
output eventHubNamespaceName string = enableEventHubExport ? eventHubNamespace.name : ''

@description('Resource ID of the optional Event Hub receiving APIM telemetry.')
output eventHubId string = enableEventHubExport ? eventHub.id : ''

@description('Name of the optional Event Hub receiving APIM telemetry.')
output eventHubName string = enableEventHubExport ? eventHub.name : ''

@description('Name of the optional Event Hub consumer group for external observability processors.')
output eventHubConsumerGroupName string = enableEventHubExport ? eventHubConsumerGroup.name : ''

@description('Location of the optional Event Hubs namespace. This matches the APIM service region.')
output eventHubLocation string = eventHubNamespace.?location ?? ''

@description('Regional Azure OpenAI resource names deployed for the experiment.')
output openAiAccountNames array = [for account in aoaiAccounts: account.name]

@description('Model deployment names deployed for the experiment.')
output modelDeploymentNames array = [for deployment in deployments: deployment.deploymentName]

@description('Per-API subscription metadata and keys required by notebook request tests.')
output apiOutputs array = [for (api, apiIndex) in apis: {
  name: api.name
  resourceId: inferenceApis[apiIndex].?outputs.?apiResourceId ?? ''
  displayName: inferenceApis[apiIndex].?outputs.?apiDisplayName ?? ''
  subscriptionName: inferenceApis[apiIndex].?outputs.?subscriptionName ?? ''
  #disable-next-line outputs-should-not-contain-secrets // Intentional: notebook needs API-scoped keys for test traffic.
  subscriptionPrimaryKey: inferenceApis[apiIndex].?outputs.?subscriptionPrimaryKey ?? ''
}]
