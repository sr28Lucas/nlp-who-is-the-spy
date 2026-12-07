param(
    [ValidateSet("auto", "ssh", "cloudflare", "ngrok", "none")]
    [string]$Tunnel = "auto",
    [int]$Port = 8000,
    [switch]$Offline,
    [switch]$NoBrowser,
    [switch]$Interactive
)

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$pyArgs = @("run", "python", "scripts\start_demo.py", "--tunnel", $Tunnel, "--port", "$Port")
if ($Offline) { $pyArgs += "--offline" }
if ($NoBrowser) { $pyArgs += "--no-browser" }
if ($Interactive) { $pyArgs += "--interactive" }

Push-Location -LiteralPath $ProjectRoot
try {
    & uv @pyArgs
} finally {
    Pop-Location
}
