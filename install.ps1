<#
.SYNOPSIS
    KAIUSAGE installer for Windows (PowerShell 5.1+ / pwsh 7+).

.DESCRIPTION
    Per-user installer mirroring install.sh: copies the runtime tree to a
    prefix, writes a connection profile under %APPDATA%\kaiusage, puts a
    kaiusage.cmd launcher on the user PATH, and optionally runs doctor.

    Run it from an extracted release ZIP:
        pwsh -File .\install.ps1
    Or one-line (PowerShell 7):
        irm https://www.ebbwater.net/tools/kaiusage/install.ps1 | iex
        # then: powershell -File "$env:TEMP\kaiusage-install\install.ps1" ...
    (The one-line form downloads the release ZIP for this machine's
    architecture, verifies its .sha256, and re-invokes the extracted
    installer with any arguments passed through $env:KAIUSAGE_INSTALL_ARGS.
    Set $env:KAIUSAGE_PYTHON to override the python3 interpreter the TUI and
    helpers use.)

.PARAMETER Prefix
    Install tree (default: %LOCALAPPDATA%\Programs\kaiusage).

.PARAMETER BinDir
    Directory that receives kaiusage.cmd (default: first entry of Prefix\bin,
    added to the user PATH).

.PARAMETER Config
    Profile file (default: %APPDATA%\kaiusage\kaiusage.env).

.PARAMETER Mode
    Connection mode to write: ssh | local | fixture | offline (default: ssh).

.PARAMETER Host
    SSH alias or user@host (ssh mode).

.PARAMETER Label
    Display label for the tracker host.

.PARAMETER RemoteBin
    aiusage command/path on the tracker host.

.PARAMETER LocalBin
    Local tracker path (local mode).

.PARAMETER Repo
    GitHub repo for the one-line bootstrap (default: Ebbwater/k-ai-usage).

.PARAMETER Version
    Release tag for the bootstrap tarball (default: $env:KAIUSAGE_VERSION or v2.2.1).

.PARAMETER NoPathUpdate
    Skip adding BinDir to the user PATH.

.PARAMETER NoDoctor
    Skip the automatic doctor run.

.PARAMETER Uninstall
    Remove the install tree and command link.
#>
[CmdletBinding()]
param(
    [string]$Prefix = "",
    [string]$BinDir = "",
    [string]$Config = "",
    [ValidateSet("ssh", "local", "fixture", "offline")]
    [string]$Mode = "ssh",
    [string]$Host = "",
    [string]$Label = "",
    [string]$RemoteBin = "aiusage",
    [string]$LocalBin = "",
    [string]$Repo = "Ebbwater/k-ai-usage",
    [string]$Version = "",
    [switch]$NoPathUpdate,
    [switch]$NoDoctor,
    [switch]$Uninstall,
    [switch]$PurgeConfig
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Die([string]$Msg) { Write-Error "install: $Msg"; exit 2 }

if (-not $Prefix) {
    $Prefix = if ($env:KAIUSAGE_INSTALL_PREFIX) { $env:KAIUSAGE_INSTALL_PREFIX }
              else { Join-Path $env:LOCALAPPDATA "Programs\kaiusage" }
}
if (-not $Config) {
    $Config = if ($env:KAIUSAGE_CONFIG) { $env:KAIUSAGE_CONFIG }
              elseif ($env:XDG_CONFIG_HOME) { Join-Path $env:XDG_CONFIG_HOME "kaiusage\kaiusage.env" }
              else { Join-Path $env:APPDATA "kaiusage\kaiusage.env" }
}
if (-not $BinDir) { $BinDir = Join-Path $Prefix "bin" }
if (-not $Version) { $Version = if ($env:KAIUSAGE_VERSION) { $env:KAIUSAGE_VERSION } else { "v2.2.1" } }
if (-not $Host) { $Host = "kaiusage-tracker" }
if (-not $Label) { $Label = "ai-usage-host" }

$scriptRoot = $PSScriptRoot
if (-not $scriptRoot) { $scriptRoot = (Get-Location).Path }

function Test-ReleaseTree([string]$Root) {
    return (Test-Path (Join-Path $Root "bin\kaiusage.exe")) -and
           (Test-Path (Join-Path $Root "scripts\live_snapshot.py"))
}

function Get-HostLabel {
    $arch = if ([Environment]::Is64BitOperatingSystem) {
        if ($env:PROCESSOR_ARCHITECTURE -match "ARM64") { "arm64" } else { "x86_64" }
    } else { "x86_64" }
    return "windows-$arch"
}

function Bootstrap-FromRelease {
    if (-not (Get-Command curl.exe -ErrorAction SilentlyContinue) -and
        -not (Get-Command curl -ErrorAction SilentlyContinue)) {
        Die "curl.exe is required for the one-line install (or download the release ZIP and run .\install.ps1)"
    }
    $label = Get-HostLabel
    $ver = $Version.TrimStart("v")
    $asset = "kaiusage-$ver-$label.zip"
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("kaiusage-bootstrap-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null
    try {
        $candidates = @("https://www.ebbwater.net/tools/kaiusage/$asset")
        if ($Version -eq "latest") {
            try {
                $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/releases/latest" -TimeoutSec 20
                $hit = $rel.assets | Where-Object { $_.name -eq $asset } | Select-Object -First 1
                if ($hit) { $candidates += $hit.browser_download_url }
            } catch { }
        } else {
            $candidates += "https://github.com/$Repo/releases/download/$Version/$asset"
        }
        $pkg = Join-Path $tmp "pkg.zip"
        $url = $null
        foreach ($c in $candidates) {
            try {
                Invoke-WebRequest -Uri $c -OutFile $pkg -TimeoutSec 60
                $url = $c; break
            } catch { }
        }
        if (-not $url) { Die "could not download $asset (tried: $($candidates -join ', '))" }

        # Verify SHA-256 when the sidecar is available.
        try {
            $sumText = (Invoke-WebRequest -Uri "$url.sha256" -TimeoutSec 30).Content
            $want = ($sumText -split '\s+')[0].Trim()
            if ($want) {
                $got = (Get-FileHash -Algorithm SHA256 -Path $pkg).Hash.ToLowerInvariant()
                if ($got -ne $want.ToLowerInvariant()) { Die "checksum mismatch for $asset" }
                Write-Host "install: checksum ok"
            }
        } catch { }

        $src = Join-Path $tmp "src"
        New-Item -ItemType Directory -Force -Path $src | Out-Null
        Expand-Archive -Path $pkg -DestinationPath $src -Force
        $dir = Get-ChildItem -Path $src -Directory | Where-Object { $_.Name -like "kaiusage-*" } | Select-Object -First 1
        if (-not $dir -or -not (Test-Path (Join-Path $dir.FullName "install.ps1"))) {
            Die "unexpected archive layout in $asset"
        }
        $extra = @()
        if ($env:KAIUSAGE_INSTALL_ARGS) {
            $extra = $env:KAIUSAGE_INSTALL_ARGS -split '\s+'
        }
        & pwsh -NoProfile -File (Join-Path $dir.FullName "install.ps1") @extra
        exit $LASTEXITCODE
    } finally {
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# Remote bootstrap: piped/downloaded without a surrounding checkout.
if (-not $env:KAIUSAGE_BOOTSTRAPPED -and -not (Test-ReleaseTree $scriptRoot)) {
    Bootstrap-FromRelease
}

if ($Uninstall) {
    $link = Join-Path $BinDir "kaiusage.cmd"
    if (Test-Path $link) { Remove-Item $link -Force; Write-Host "removed: $link" }
    if (Test-Path $Prefix) { Remove-Item $Prefix -Recurse -Force; Write-Host "removed: $Prefix" }
    if ($PurgeConfig -and (Test-Path $Config)) { Remove-Item $Config -Force; Write-Host "removed: $Config" }
    return
}

$binExe = Join-Path $scriptRoot "bin\kaiusage.exe"
if (-not (Test-Path $binExe)) {
    Die "built binary missing at $binExe (run .\install.ps1 --rebuild or use a release ZIP)"
}
if (-not (Test-Path (Join-Path $scriptRoot "scripts\live_snapshot.py"))) {
    Die "runtime helper missing at $scriptRoot\scripts\live_snapshot.py"
}

New-Item -ItemType Directory -Force -Path `
    (Join-Path $Prefix "bin"), (Join-Path $Prefix "scripts"),
    (Join-Path $Prefix "integrations\herdr"), (Join-Path $Prefix "config"),
    (Join-Path $Prefix "data"), (Split-Path $Config -Parent) | Out-Null

Copy-Item (Join-Path $scriptRoot "bin\kaiusage.exe") (Join-Path $Prefix "bin\kaiusage.exe") -Force
foreach ($f in @("kaiusage.cmd", "install.ps1")) {
    $s = Join-Path $scriptRoot $f
    if (Test-Path $s) { Copy-Item $s (Join-Path $Prefix $f) -Force }
}
foreach ($f in @("live_snapshot.py", "local_aiusage.py", "fit_prices.py", "portable.py")) {
    Copy-Item (Join-Path $scriptRoot "scripts\$f") (Join-Path $Prefix "scripts\$f") -Force
}
foreach ($f in @("kaiusage-source", "install-source-host.sh")) {
    $s = Join-Path $scriptRoot "scripts\$f"
    if (Test-Path $s) { Copy-Item $s (Join-Path $Prefix "scripts\$f") -Force }
}
Copy-Item (Join-Path $scriptRoot "config\kaiusage.env.example") (Join-Path $Prefix "config\kaiusage.env.example") -Force
Get-ChildItem (Join-Path $scriptRoot "data\*.json") | Copy-Item -Destination (Join-Path $Prefix "data") -Force
foreach ($f in @("ensure_pane.py", "ensure_hc_pane.py", "herdr-plugin.toml", "run-kaiusage.sh")) {
    $s = Join-Path $scriptRoot "integrations\herdr\$f"
    if (Test-Path $s) { Copy-Item $s (Join-Path $Prefix "integrations\herdr\$f") -Force }
}
if (Test-Path (Join-Path $scriptRoot "docs\CONNECTING.md")) {
    Copy-Item (Join-Path $scriptRoot "docs\CONNECTING.md") (Join-Path $Prefix "CONNECTING.md") -Force
}
if (Test-Path (Join-Path $scriptRoot "README.md")) {
    Copy-Item (Join-Path $scriptRoot "README.md") (Join-Path $Prefix "README.md") -Force
}

if ((Test-Path $Config) -and -not $env:KAIUSAGE_FORCE_CONFIG) {
    Write-Host "profile kept: $Config"
} else {
    $lines = @(
        "# KAIUSAGE connection profile (written by install.ps1)",
        "KAIUSAGE_MODE='$Mode'",
        "KAIUSAGE_SOURCE_LABEL='$Label'"
    )
    if ($Mode -eq "ssh") {
        $lines += "KAIUSAGE_SSH_TARGET='$Host'"
        $lines += "KAIUSAGE_REMOTE_BIN='$RemoteBin'"
    } elseif ($Mode -eq "local") {
        $localBin = if ($LocalBin) { $LocalBin } else { Join-Path $Prefix "scripts\local_aiusage.py" }
        $lines += "KAIUSAGE_LOCAL_BIN='$localBin'"
    } elseif ($Mode -eq "fixture") {
        $lines += "KAIUSAGE_FIXTURE_DIR='$(Join-Path $Prefix "data")'"
    }
    $lines | Set-Content -Path $Config -Encoding utf8
    Write-Host "profile written: $Config"
}

if (-not $NoPathUpdate) {
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @()
    if ($userPath) { $parts = $userPath -split ";" | Where-Object { $_ } }
    if ($parts -notcontains $BinDir) {
        $newPath = (@($parts) + @($BinDir)) -join ";"
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
        Write-Host "added to user PATH: $BinDir (open a new terminal to use it)"
    }
}

Write-Host "installed: $Prefix"
Write-Host "run:       $(Join-Path $BinDir 'kaiusage.cmd')"

if (-not $NoDoctor) {
    $env:KAIUSAGE_CONFIG = $Config
    & (Join-Path $Prefix "bin\kaiusage.exe") doctor
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "install: doctor failed — files are installed; fix $Config and rerun: kaiusage doctor"
        exit 1
    }
}
