param location string = 'switzerlandnorth'
param storageAccountName string = 'stswissreuw'
param searchServiceName string = 'search-swissre-uw'
param documentIntelligenceName string = 'di-swissre-uw'

resource storage '【entity-Micro""soft¦canonical_name=Microsoft】.Storage/storageAccounts@2023-01-01' = {
  name: storageAccountName
  location: location
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    allowBlobPublicAccess: false
  }
}

resource search '【entity-Micro""soft¦canonical_name=Microsoft】.Search/searchServices@2023-11-01' = {
  name: searchServiceName
  location: location
  sku: {
    name: 'standard'
  }
  properties: {
    replicaCount: 1
    partitionCount: 1
  }
}

resource di '【entity-Micro""soft¦canonical_name=Microsoft】.CognitiveServices/accounts@2023-05-01' = {
  name: documentIntelligenceName
  location: location
  kind: 'FormRecognizer'
  sku: {
    name: 'S0'
  }
  properties: {
    publicNetworkAccess: 'Enabled'
  }
}

output storageAccountName string = storage.name
output searchServiceName string = search.name
output diName string = di.name
