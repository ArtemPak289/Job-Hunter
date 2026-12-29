targetScope = 'resourceGroup'

@description('Owner email for Resource Group cost notices. No credentials.')
param alertEmail string
@description('UTC month boundary. Preserve the original date on subsequent deployments.')
param startDate string

resource budget 'Microsoft.Consumption/budgets@2023-05-01' = {
  name: 'job-hunter-monthly'
  properties: {
    category: 'Cost'
    amount: 8
    timeGrain: 'Monthly'
    timePeriod: {
      startDate: startDate
    }
    notifications: {
      halfway: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 50
        thresholdType: 'Actual'
        contactEmails: [alertEmail]
      }
      nearLimit: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 90
        thresholdType: 'Actual'
        contactEmails: [alertEmail]
      }
      atLimit: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 100
        thresholdType: 'Actual'
        contactEmails: [alertEmail]
      }
    }
  }
}
