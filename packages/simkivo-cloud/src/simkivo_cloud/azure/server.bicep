// Infrastructure for one Azure CycleCloud server, deployed into its own resource group:
// network (CycleCloud and compute subnets), the CycleCloud VM from the Marketplace image with a
// system-assigned identity, a public IP reachable only from `allowedSourceIp`, and the storage
// account CycleCloud uses as its locker. CycleCloud itself is set up afterwards over SSH, so no
// secret is passed through this template (VM metadata would keep it).

@description('Short name; resource names are derived from it')
param name string
param location string = resourceGroup().location
param vmSize string = 'Standard_D4s_v3'
param adminUser string = 'cycleadmin'
@secure()
param sshPublicKey string
@description('Public IP (or CIDR) allowed to reach HTTPS 443 and SSH 22 of the CycleCloud VM')
param allowedSourceIp string
param imageVersion string = 'latest'
param vnetCidr string = '10.40.0.0/16'
param cyclecloudSubnetCidr string = '10.40.0.0/24'
param computeSubnetCidr string = '10.40.1.0/24'
@description('NVMe for sizes that only have NVMe (AMD/Intel v6 and newer), else SCSI')
@allowed(['SCSI', 'NVMe'])
param diskControllerType string = 'SCSI'
@minLength(3)
@maxLength(24)
param storageName string

// every resource is findable in the portal: filter by tag managed-by = simkivo
var tags = { 'managed-by': 'simkivo', 'simkivo-server': name }

resource nsgCc 'Microsoft.Network/networkSecurityGroups@2024-05-01' = {
  name: '${name}-cyclecloud-nsg'
  location: location
  tags: tags
  properties: {
    securityRules: [
      {
        name: 'AllowHttpsFromUser'
        properties: {
          priority: 100, direction: 'Inbound', access: 'Allow', protocol: 'Tcp'
          sourceAddressPrefix: allowedSourceIp, sourcePortRange: '*'
          destinationAddressPrefix: '*', destinationPortRange: '443'
        }
      }
      {
        name: 'AllowSshFromUser'
        properties: {
          priority: 110, direction: 'Inbound', access: 'Allow', protocol: 'Tcp'
          sourceAddressPrefix: allowedSourceIp, sourcePortRange: '*'
          destinationAddressPrefix: '*', destinationPortRange: '22'
        }
      }
      {
        // cluster nodes report to CycleCloud (as in CycleCloud Workspace for Slurm)
        name: 'AllowCycleClientComputeIn'
        properties: {
          priority: 460, direction: 'Inbound', access: 'Allow', protocol: 'Tcp'
          sourceAddressPrefix: computeSubnetCidr, sourcePortRange: '*'
          destinationAddressPrefix: '*', destinationPortRanges: ['9443', '5672']
        }
      }
    ]
  }
}

resource nsgCompute 'Microsoft.Network/networkSecurityGroups@2024-05-01' = {
  name: '${name}-compute-nsg'
  location: location
  tags: tags
  properties: { securityRules: [] }  // defaults: inside the VNet only, no Internet inbound
}

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: '${name}-vnet'
  location: location
  tags: tags
  properties: {
    addressSpace: { addressPrefixes: [vnetCidr] }
    subnets: [
      { name: 'cyclecloud', properties: { addressPrefix: cyclecloudSubnetCidr, networkSecurityGroup: { id: nsgCc.id } } }
      { name: 'compute', properties: { addressPrefix: computeSubnetCidr, networkSecurityGroup: { id: nsgCompute.id } } }
    ]
  }
}

resource pip 'Microsoft.Network/publicIPAddresses@2024-05-01' = {
  name: '${name}-cyclecloud-ip'
  location: location
  tags: tags
  sku: { name: 'Standard' }
  properties: { publicIPAllocationMethod: 'Static' }
}

resource nic 'Microsoft.Network/networkInterfaces@2024-05-01' = {
  name: '${name}-cyclecloud-nic'
  location: location
  tags: tags
  properties: {
    ipConfigurations: [
      {
        name: 'ipconfig1'
        properties: {
          subnet: { id: vnet.properties.subnets[0].id }
          privateIPAllocationMethod: 'Dynamic'
          publicIPAddress: { id: pip.id }
        }
      }
    ]
  }
}

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageName
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
    supportsHttpsTrafficOnly: true
  }
}

resource vm 'Microsoft.Compute/virtualMachines@2024-07-01' = {
  name: '${name}-cyclecloud'
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  plan: { name: 'cyclecloud8-gen2', publisher: 'azurecyclecloud', product: 'azure-cyclecloud' }
  properties: {
    hardwareProfile: { vmSize: vmSize }
    storageProfile: {
      diskControllerType: diskControllerType
      imageReference: { publisher: 'azurecyclecloud', offer: 'azure-cyclecloud', sku: 'cyclecloud8-gen2', version: imageVersion }
      osDisk: { createOption: 'FromImage', managedDisk: { storageAccountType: 'StandardSSD_LRS' } }
      // the image carries a data disk (CycleCloud's data) at LUN 0
      dataDisks: [ { lun: 0, createOption: 'FromImage', managedDisk: { storageAccountType: 'StandardSSD_LRS' } } ]
    }
    osProfile: {
      computerName: '${name}-cc'
      adminUsername: adminUser
      linuxConfiguration: {
        disablePasswordAuthentication: true
        ssh: { publicKeys: [ { path: '/home/${adminUser}/.ssh/authorized_keys', keyData: sshPublicKey } ] }
      }
    }
    networkProfile: { networkInterfaces: [ { id: nic.id } ] }
  }
}

output publicIp string = pip.properties.ipAddress
output privateIp string = nic.properties.ipConfigurations[0].properties.privateIPAddress
output principalId string = vm.identity.principalId
output vmName string = vm.name
output computeSubnetId string = vnet.properties.subnets[1].id
output storageName string = storage.name
