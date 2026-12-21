# Spørger efter kodeord og gemmer dem i secrets.json (kun SYSTEM og Administrators kan læse filen).
param([string]$Root = "C:\hassnvr-aidetektor")
$ErrorActionPreference = "Stop"
$secPath = "$Root\secrets.json"
$sec = @{}
if (Test-Path $secPath) { (Get-Content $secPath -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $sec[$_.Name] = $_.Value } }
function Ask($label) {
  $s = Read-Host $label -AsSecureString
  [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))
}
$p = Ask "Kameraernes kodeord (fælles, brugernavn admin) - tom = uændret"
if ($p) { $sec["camera_password"] = $p }
$u = Read-Host "MQTT-brugernavn (Mosquitto i Home Assistant) - tom = uændret"
if ($u) { $sec["mqtt_user"] = $u; $sec["mqtt_password"] = Ask "MQTT-kodeord" }
$ans = Read-Host "Har nogle kameraer et andet kodeord? Skriv kamera-id (fx dorklokke) eller tom for nej"
while ($ans) {
  if (-not $sec["camera_passwords"]) { $sec["camera_passwords"] = @{} }
  $cp = @{}; if ($sec["camera_passwords"] -is [pscustomobject]) { $sec["camera_passwords"].PSObject.Properties | ForEach-Object { $cp[$_.Name] = $_.Value } } else { $cp = $sec["camera_passwords"] }
  $cp[$ans] = Ask "Kodeord for $ans"; $sec["camera_passwords"] = $cp
  $ans = Read-Host "Flere? Kamera-id eller tom"
}
$sec | ConvertTo-Json -Depth 5 | Set-Content $secPath -Encoding UTF8
icacls $secPath /inheritance:r /grant:r "SYSTEM:F" "Administrators:F" | Out-Null
Write-Host "GEMT. Genstarter detektoren..."
Stop-ScheduledTask -TaskName "hassnvr-aidetektor" -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*aidetektor*" } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-ScheduledTask -TaskName "hassnvr-aidetektor"
Write-Host "KLAR"
