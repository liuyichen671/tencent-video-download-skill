param(
  [Parameter(Mandatory = $true)]
  [string]$ExtensionId,
  [string]$TargetCookiePath = "",
  [ValidateSet("Both", "Chrome", "Edge")]
  [string]$Browser = "Both"
)

$ErrorActionPreference = "Stop"
$ExtensionId = $ExtensionId.Trim()
$HostName   = "com.qqdl.cookie_sync"
$ExtRoot    = Split-Path -Parent $MyInvocation.MyCommand.Path
$ToolRoot   = Split-Path -Parent $ExtRoot
$HostDir    = Join-Path $ExtRoot "native_host"
$InstallDir = Join-Path $env:LOCALAPPDATA "qq_dl_cache\native_host"
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null

# Copy host scripts to LocalAppData to avoid '&'/non-ASCII cmd.exe issues
# and keep Native Messaging working when removable drives are unplugged.
Copy-Item -LiteralPath (Join-Path $HostDir "cookie_sync_host.py")  -Destination (Join-Path $InstallDir "cookie_sync_host.py")  -Force
Copy-Item -LiteralPath (Join-Path $HostDir "cookie_sync_host.bat") -Destination (Join-Path $InstallDir "cookie_sync_host.bat") -Force
$BatPath = Join-Path $InstallDir "cookie_sync_host.bat"

if (-not $TargetCookiePath) {
  $TargetCookiePath = Join-Path $ToolRoot "cookie.txt"
}

$LocalCookie = Join-Path $env:LOCALAPPDATA "qq_dl_cache\cookie.txt"
$Targets = @(@($LocalCookie, $TargetCookiePath) | Select-Object -Unique)

$Utf8NoBom = [System.Text.UTF8Encoding]::new($false)

# Write config.json (UTF-8 without BOM)
$ConfigObj = @{ targets = $Targets }
$ConfigPath = Join-Path $InstallDir "config.json"
[System.IO.File]::WriteAllText($ConfigPath, ($ConfigObj | ConvertTo-Json -Depth 4), $Utf8NoBom)

# Write native messaging host manifest (UTF-8 without BOM; Chromium/Edge rejects BOM)
$ManifestObj = @{
  name            = $HostName
  description     = "Tencent Video Cookie Auto-Sync Native Messaging Host"
  path            = $BatPath
  type            = "stdio"
  allowed_origins = @("chrome-extension://$ExtensionId/")
}
$ManifestPath = Join-Path $InstallDir "$HostName.json"
[System.IO.File]::WriteAllText($ManifestPath, ($ManifestObj | ConvertTo-Json -Depth 4), $Utf8NoBom)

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
