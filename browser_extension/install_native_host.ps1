param(
  [Parameter(Mandatory = $true)]
  [string]$ExtensionId,
  [string]$TargetCookiePath = "",
  [ValidateSet("Both", "Chrome", "Edge")]
  [string]$Browser = "Both"
)

$ErrorActionPreference = "Stop"
$HostName = "com.qqdl.cookie_sync"
$ExtRoot  = Split-Path -Parent $MyInvocation.MyCommand.Path
$ToolRoot = Split-Path -Parent $ExtRoot
$HostDir  = Join-Path $ExtRoot "native_host"
$BatPath  = Join-Path $HostDir "cookie_sync_host.bat"

if (-not $TargetCookiePath) {
  $TargetCookiePath = Join-Path $ToolRoot "cookie.txt"
}

$LocalCookie = Join-Path $env:LOCALAPPDATA "qq_dl_cache\cookie.txt"
$Targets = @($LocalCookie, $TargetCookiePath) | Select-Object -Unique

# Write config.json
$ConfigObj = @{ targets = $Targets }
$ConfigPath = Join-Path $HostDir "config.json"
$ConfigObj | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $ConfigPath -Encoding UTF8

# Write native messaging host manifest
$ManifestObj = @{
  name            = $HostName
  description     = "Tencent Video Cookie Auto-Sync Native Messaging Host"
  path            = $BatPath
  type            = "stdio"
  allowed_origins = @("chrome-extension://$ExtensionId/")
}
$ManifestPath = Join-Path $HostDir "$HostName.json"
$ManifestObj | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $ManifestPath -Encoding UTF8

# Register HKCU (no admin required)
$RegKeys = @()
if ($Browser -in @("Both", "Chrome")) {
  $RegKeys += "HKCU:\Software\Google\Chrome\NativeMessagingHosts\$HostName"
}
if ($Browser -in @("Both", "Edge")) {
  $RegKeys += "HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\$HostName"
}
foreach ($key in $RegKeys) {
  New-Item -Path $key -Force | Out-Null
  Set-ItemProperty -Path $key -Name "(Default)" -Value $ManifestPath
  Write-Output "Registered: $key -> $ManifestPath"
}

Write-Output "Sync targets:"
foreach ($t in $Targets) { Write-Output "  - $t" }
Write-Output "Done! Reopen Chrome/Edge or click '立即同步' in the extension popup."
