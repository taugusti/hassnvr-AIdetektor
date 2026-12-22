# Genstarter detektorens planlagte opgave (bruges af MCP-værktøjet restart).
param([string]$Root = "C:\hassnvr-aidetektor")
Start-Sleep 2
Stop-ScheduledTask -TaskName "hassnvr-aidetektor" -ErrorAction SilentlyContinue
Start-Sleep 2
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*-m aidetektor*" } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-ScheduledTask -TaskName "hassnvr-aidetektor"
Write-Host "Genstartet $(Get-Date -Format s)"
