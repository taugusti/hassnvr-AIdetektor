# Henter MegaDetector v6 fra zenodo og eksporterer til OpenVINO i models\ (kører i en separat venv: mdexport).
param([string]$Root = "C:\hassnvr-aidetektor", [string]$Models = "MDV6-yolov9-c", [string]$Sizes = "640,1280")
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$m = "$Root\mdexport"
New-Item -ItemType Directory -Force $m | Out-Null
$py = "$m\venv\Scripts\python.exe"
if (-not (Test-Path $py)) { & "C:\Program Files\Python312\python.exe" -m venv "$m\venv" }
& $py -m pip install -q --upgrade pip
& $py -c "import torch" 2>$null; if ($LASTEXITCODE -ne 0) { & $py -m pip install -q torch torchvision --index-url https://download.pytorch.org/whl/cpu }
& $py -m pip install -q ultralytics openvino
foreach ($name in $Models.Split(",")) {
  $pt = "$m\$name.pt"
  if (-not (Test-Path $pt)) {
    Write-Host "Henter $name.pt"
    Invoke-WebRequest "https://zenodo.org/records/15398270/files/$name.pt?download=1" -OutFile $pt -UseBasicParsing
  }
  foreach ($sz in $Sizes.Split(",")) {
    $tag = ($name -replace '^MDV6-', 'mdv6_' -replace '-', '') + "_$sz"
    $out = "$Root\models\${tag}_openvino_model"
    Write-Host "Eksporterer $name ved $sz -> $out"
    Push-Location $m
    & $py -c "from ultralytics import YOLO; m=YOLO(r'$pt'); print('names', m.names); p=m.export(format='openvino', imgsz=$sz, half=True); print('EXPORTED', p)"
    Pop-Location
    $src = Get-ChildItem $m -Directory -Filter "*_openvino_model" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (Test-Path $out) { Remove-Item $out -Recurse -Force }
    Move-Item $src.FullName $out
    Write-Host "OK $out"
  }
}
Write-Host "FAERDIG"
