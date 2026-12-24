# Kører optagelser fra hassnvr gennem detektoren (samme kæde som live) – se aidetektor/replay.py.
param([string]$Root = "C:\hassnvr-aidetektor", [string]$Camera, [string]$Start, [string]$End,
      [string]$NvrId = "", [string]$Storage = "D:\nvr", [string]$Device = "GPU", [string]$Tag = "")
$ErrorActionPreference = "Continue"
Set-Location $Root
$a = @("-m", "aidetektor.replay", "--root", $Root, "--camera", $Camera, "--start", $Start, "--end", $End,
       "--storage", $Storage, "--device", $Device)
if ($NvrId) { $a += @("--nvr-id", $NvrId) }
if ($Tag) { $a += @("--tag", $Tag) }
& "$Root\venv\Scripts\python.exe" @a 2>&1 | ForEach-Object { "$_" }
if ($LASTEXITCODE -ne 0) { throw "replay fejlede (exit $LASTEXITCODE)" }
