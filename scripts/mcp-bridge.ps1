# stdio <-> HTTP-bro til hassnvr-aidetektor's MCP-server, til Claude-desktopappen (kræver kun Windows PowerShell).
# Token: miljøvariablen AIDETEKTOR_TOKEN (sættes i claude_desktop_config.json) eller token.txt ved siden af scriptet.
$ErrorActionPreference = 'Stop'
$url = if ($env:AIDETEKTOR_URL) { $env:AIDETEKTOR_URL } else { 'http://10.99.98.213:8765/mcp' }
$token = $env:AIDETEKTOR_TOKEN
if (-not $token) { $tf = Join-Path $PSScriptRoot 'token.txt'; if (Test-Path $tf) { $token = (Get-Content $tf -Raw).Trim() } }
Add-Type -AssemblyName System.Net.Http
$utf8 = New-Object System.Text.UTF8Encoding($false)
$stdin = New-Object System.IO.StreamReader([Console]::OpenStandardInput(), $utf8)
$stdout = New-Object System.IO.StreamWriter([Console]::OpenStandardOutput(), $utf8)
$stdout.AutoFlush = $true
$http = New-Object System.Net.Http.HttpClient
$http.Timeout = [TimeSpan]::FromSeconds(120)
while ($null -ne ($line = $stdin.ReadLine())) {
  if (-not $line.Trim()) { continue }
  $id = $null
  try {
    $msg = $line | ConvertFrom-Json
    if ($msg.PSObject.Properties.Name -contains 'id') { $id = $msg.id }
  } catch { continue }
  try {
    $req = New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::Post, $url)
    $req.Headers.TryAddWithoutValidation('Authorization', "Bearer $token") | Out-Null
    $req.Headers.TryAddWithoutValidation('Accept', 'application/json, text/event-stream') | Out-Null
    $req.Content = New-Object System.Net.Http.StringContent($line, $utf8, 'application/json')
    $resp = $http.SendAsync($req).GetAwaiter().GetResult()
    $body = $utf8.GetString($resp.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult())
    if ($null -eq $id) { continue }                       # notification: no answer
    if (-not $resp.IsSuccessStatusCode) { throw "HTTP $([int]$resp.StatusCode): $body" }
    if ($body.StartsWith('event:') -or $body.StartsWith('data:')) {
      $body = ($body -split "`n" | Where-Object { $_ -like 'data:*' } | ForEach-Object { $_.Substring(5).Trim() }) -join ''
    }
    $stdout.WriteLine(($body -replace "`r?`n", ''))
  } catch {
    if ($null -ne $id) {
      $err = @{ jsonrpc = '2.0'; id = $id; error = @{ code = -32000; message = "aidetektor: $($_.Exception.Message)" } }
      $stdout.WriteLine(($err | ConvertTo-Json -Compress -Depth 5))
    }
  }
}
