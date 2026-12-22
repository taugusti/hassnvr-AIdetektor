# Installerer/opdaterer hassnvr-aidetektor på denne Windows-maskine. Kør som administrator.
#   powershell -ExecutionPolicy Bypass -File install.ps1 [-Root C:\hassnvr-aidetektor] [-Branch main]
param([string]$Root = "C:\hassnvr-aidetektor", [string]$Branch = "main", [int]$Port = 8765,
      [string[]]$AllowFrom = @("10.99.98.0/24", "10.99.99.0/24"))
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$TaskName = "hassnvr-aidetektor"
function Invoke-Native([string]$Exe, [string[]]$Arguments) {
  $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
  & $Exe @Arguments 2>&1 | ForEach-Object { "$_" }
  $rc = $LASTEXITCODE; $ErrorActionPreference = $old
  if ($rc -ne 0) { throw "$Exe $($Arguments -join ' ') fejlede (exit $rc)" }
}
New-Item -ItemType Directory -Force $Root | Out-Null

Write-Host "Henter kode ($Branch)..."
$zip = Join-Path $env:TEMP "aidetektor.zip"; $tmp = Join-Path $env:TEMP "aidetektor-src"
Invoke-WebRequest "https://github.com/taugusti/hassnvr-AIdetektor/archive/refs/heads/$Branch.zip" -OutFile $zip -UseBasicParsing
if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
Expand-Archive $zip $tmp
$src = (Get-ChildItem $tmp -Directory | Select-Object -First 1).FullName

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($task) { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue; Start-Sleep 2
             Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*-m aidetektor*" } |
               ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } }

foreach ($d in "aidetektor", "scripts") {
  if (Test-Path "$Root\$d") { Remove-Item "$Root\$d" -Recurse -Force }
  Copy-Item "$src\$d" "$Root\$d" -Recurse
}
# models: replace only the models that ship with the repo; keep exported ones (MegaDetector)
New-Item -ItemType Directory -Force "$Root\models" | Out-Null
foreach ($md in Get-ChildItem "$src\models" -Directory) {
  if (Test-Path "$Root\models\$($md.Name)") { Remove-Item "$Root\models\$($md.Name)" -Recurse -Force }
  Copy-Item $md.FullName "$Root\models\$($md.Name)" -Recurse
}
try {
  $sha = (Invoke-RestMethod "https://api.github.com/repos/taugusti/hassnvr-AIdetektor/commits/$Branch" -Headers @{ "User-Agent" = "hassnvr-aidetektor" }).sha
  Set-Content "$Root\installed_commit.txt" $sha -Encoding ascii
  Write-Host "Version: $sha"
} catch { Write-Host "Kunne ikke læse commit-id: $($_.Exception.Message)" }
Copy-Item "$src\requirements.txt", "$src\config.example.yaml", "$src\README.md" $Root -Force
if (-not (Test-Path "$Root\config.yaml")) { Copy-Item "$Root\config.example.yaml" "$Root\config.yaml" }

$py = "C:\Program Files\Python312\python.exe"
if (-not (Test-Path "$Root\venv\Scripts\python.exe")) { Invoke-Native $py @("-m", "venv", "$Root\venv") }
Invoke-Native "$Root\venv\Scripts\python.exe" @("-m", "pip", "install", "-q", "--disable-pip-version-check", "--upgrade", "pip")
Invoke-Native "$Root\venv\Scripts\python.exe" @("-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", "$Root\requirements.txt")
# Ingen OpenVINO-telemetri (sender ellers statistik til Google Analytics)
if (Test-Path "$Root\venv\Scripts\opt_in_out.exe") { try { Invoke-Native "$Root\venv\Scripts\opt_in_out.exe" @("--opt_out") | Out-Null } catch {} }

# MCP-token (tilfældig) – resten af secrets.json udfyldes med setup-secrets.ps1
$secPath = "$Root\secrets.json"
$sec = @{}
if (Test-Path $secPath) { (Get-Content $secPath -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $sec[$_.Name] = $_.Value } }
if (-not $sec["mcp_token"]) {
  $b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
  $sec["mcp_token"] = ([Convert]::ToBase64String($b) -replace '[+/=]', '')
  $sec | ConvertTo-Json -Depth 5 | Set-Content $secPath -Encoding UTF8
}
Invoke-Native "icacls" @($secPath, "/inheritance:r", "/grant:r", "SYSTEM:F", "Administrators:F") | Out-Null

# Firewall: MCP-port kun fra LAN
$rule = "hassnvr-aidetektor MCP"
Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName $rule -Direction Inbound -Protocol TCP -LocalPort $Port -RemoteAddress $AllowFrom -Action Allow -Profile Any | Out-Null

# Planlagt opgave: kører som SYSTEM ved opstart, genstartes ved fejl
$action = New-ScheduledTaskAction -Execute "$Root\venv\Scripts\python.exe" -Argument "-m aidetektor --root `"$Root`"" -WorkingDirectory $Root
$trigger = @((New-ScheduledTaskTrigger -AtStartup),
             # vagthund: forsøger at starte hvert 5. minut; ignoreres hvis den allerede kører
             (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)))
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -RunLevel Highest
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "INSTALLERET i $Root – opgaven '$TaskName' kører. Log: $Root\aidetektor.log"
