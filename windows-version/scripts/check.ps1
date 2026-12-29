# Verification script for windows-version portable package (Antigravity Limits Option A)
param(
    [switch]$RequireExe
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projDir = Split-Path -Parent $scriptDir
$exePath = Join-Path $projDir "dist\AntigravityLimits-Portable\AntigravityFullExit.exe"
$portableDir = Join-Path $projDir "dist\AntigravityLimits-Portable"

Write-Host "[1/4] Syntax check (py_compile)..." -ForegroundColor Cyan
python -m py_compile "$projDir\app_entry.py" "$projDir\tests\test_portable.py"
if ($LASTEXITCODE -ne 0) { throw "py_compile failed with exit code $LASTEXITCODE" }

Write-Host "[2/4] Isolated unit & negative tests..." -ForegroundColor Cyan
python -m unittest discover -s "$projDir\tests" -p "test_*.py" -v
if ($LASTEXITCODE -ne 0) { throw "unittest failed with exit code $LASTEXITCODE" }

Write-Host "[3/4] Offscreen smoke test via source entrypoint..." -ForegroundColor Cyan
$env:QT_QPA_PLATFORM = "offscreen"
$srcSmoke = & python "$projDir\app_entry.py" --overlay --smoke-test
if ($LASTEXITCODE -ne 0 -or ($srcSmoke -notmatch "SMOKE_OK")) {
    throw "Source overlay smoke test failed (exit=$LASTEXITCODE, out=$srcSmoke)"
}
Write-Host "Source smoke: $srcSmoke" -ForegroundColor Green

Write-Host "[4/4] Built portable executable verification..." -ForegroundColor Cyan
if (-not (Test-Path -LiteralPath $exePath)) {
    if ($RequireExe) {
        throw "Required built executable missing: $exePath"
    }
    Write-Host "SKIP: $exePath not built yet (run build_portable.ps1 first)." -ForegroundColor Yellow
    exit 0
}

function Assert-NoReparseInAncestors {
    param([Parameter(Mandatory = $true)][string]$Path)
    $cur = [System.IO.Path]::GetFullPath($Path).TrimEnd('\')
    if (-not $cur) { throw "Empty path passed to Assert-NoReparseInAncestors." }
    while ($true) {
        if (Test-Path -LiteralPath $cur) {
            $attrs = [System.IO.File]::GetAttributes($cur)
            if ($attrs -band [System.IO.FileAttributes]::ReparsePoint) {
                throw "REPARSE BLOCK: Ancestor or path '$cur' is a symlink/junction."
            }
        }
        $parent = [System.IO.Path]::GetDirectoryName($cur)
        if (-not $parent -or $parent.Equals($cur, [System.StringComparison]::OrdinalIgnoreCase)) {
            break
        }
        $cur = $parent.TrimEnd('\')
    }
}

function Assert-SafeBoundaryDir {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$Target
    )
    $rootFull = [System.IO.Path]::GetFullPath($Root).TrimEnd('\')
    $targetFull = [System.IO.Path]::GetFullPath($Target).TrimEnd('\')
    if (-not $targetFull.StartsWith($rootFull + '\', [System.StringComparison]::OrdinalIgnoreCase) -and
        -not $targetFull.Equals($rootFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "BOUNDARY BLOCK: Path '$targetFull' escapes root '$rootFull'."
    }
    Assert-NoReparseInAncestors -Path $rootFull
    $rel = $targetFull.Substring($rootFull.Length).TrimStart('\')
    $cur = $rootFull
    if ($rel) {
        foreach ($part in ($rel -split '\\')) {
            $cur = Join-Path $cur $part
            if (Test-Path -LiteralPath $cur) {
                $attrs = [System.IO.File]::GetAttributes($cur)
                if ($attrs -band [System.IO.FileAttributes]::ReparsePoint) {
                    throw "REPARSE BLOCK: Path component '$cur' is a symlink/junction."
                }
            }
        }
    }
}

function Assert-NoReparseInTree {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$Dir
    )
    Assert-SafeBoundaryDir -Root $Root -Target $Dir
    if (-not (Test-Path -LiteralPath $Dir)) { return }
    $stack = New-Object System.Collections.Generic.Stack[string]
    $stack.Push([System.IO.Path]::GetFullPath($Dir))
    while ($stack.Count -gt 0) {
        $current = $stack.Pop()
        $di = New-Object System.IO.DirectoryInfo($current)
        if ($di.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            throw "REPARSE BLOCK: Directory inside tree is a symlink/junction: $current"
        }
        foreach ($entry in $di.EnumerateFileSystemInfos()) {
            Assert-SafeBoundaryDir -Root $Root -Target $entry.FullName
            if ($entry.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                throw "REPARSE BLOCK: Entry inside tree is a symlink/junction: $($entry.FullName)"
            }
            if ($entry -is [System.IO.DirectoryInfo]) {
                $stack.Push($entry.FullName)
            }
        }
    }
}

# Verify complete published bundle hygiene (physical boundary + no reparse points + allowlist + empty data\ + no leaked runtime/secret files)
function Assert-CleanPublishedBundle {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$BundleDir
    )
    Assert-NoReparseInTree -Root $Root -Dir $BundleDir
    $dataDir = Join-Path $BundleDir "data"
    Assert-SafeBoundaryDir -Root $BundleDir -Target $dataDir
    if (-not (Test-Path -LiteralPath $dataDir -PathType Container)) {
        throw "Portable data\\ directory missing: $dataDir"
    }
    $dataItems = @(Get-ChildItem -LiteralPath $dataDir -Force -ErrorAction Stop)
    if ($dataItems.Count -ne 0) {
        throw "Portable data\\ directory must be empty in clean build, found $($dataItems.Count) items"
    }
    $allowedTop = @("AntigravityFullExit.exe", "_internal", "data", "README.txt", "README_RU.txt")
    foreach ($entry in @(Get-ChildItem -LiteralPath $BundleDir -Force -ErrorAction Stop)) {
        if ($allowedTop -notcontains $entry.Name) {
            throw "Unexpected top-level entry in published bundle: $($entry.Name)"
        }
    }
    foreach ($req in $allowedTop) {
        if (-not (Test-Path -LiteralPath (Join-Path $BundleDir $req))) {
            throw "Missing required entry in published bundle: $req"
        }
    }
    $forbiddenExact = @(
        "credential.dpapi",
        "oauth_client.json",
        "oauth_client_unified.json",
        "slots.json",
        "last_active_backup.dpapi",
        "pending_tx.json",
        "shortcut_state.json",
        "switch.lock",
        "overlay.shutdown"
    )
    $stack = New-Object System.Collections.Generic.Stack[string]
    $stack.Push([System.IO.Path]::GetFullPath($BundleDir))
    while ($stack.Count -gt 0) {
        $current = $stack.Pop()
        $di = New-Object System.IO.DirectoryInfo($current)
        if ($di.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            throw "REPARSE BLOCK: Directory inside published bundle is a symlink/junction: $current"
        }
        foreach ($e in $di.EnumerateFileSystemInfos()) {
            Assert-SafeBoundaryDir -Root $BundleDir -Target $e.FullName
            if ($e.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                throw "REPARSE BLOCK: Entry inside published bundle is a symlink/junction: $($e.FullName)"
            }
            $nameLow = $e.Name.ToLowerInvariant()
            if ($forbiddenExact -contains $nameLow -or $nameLow.EndsWith(".dpapi") -or $nameLow.EndsWith(".log") -or (($e -is [System.IO.DirectoryInfo]) -and $nameLow -match '^slot-\d+$')) {
                throw "Forbidden runtime/secret artifact in published bundle: $($e.FullName)"
            }
            if ($e -is [System.IO.DirectoryInfo]) {
                $stack.Push($e.FullName)
            }
        }
    }
}

$dataDir = Join-Path $portableDir "data"
Assert-CleanPublishedBundle -Root $projDir -BundleDir $portableDir

function Invoke-GuiExe {
    param(
        [string]$FilePath,
        [string[]]$Arguments = @(),
        [int]$TimeoutSec = 30
    )
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $FilePath
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    if ($Arguments.Count -gt 0) {
        $quoted = foreach ($a in $Arguments) {
            if ($a -match '[\s"]') {
                '"' + ($a -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
            } else {
                $a
            }
        }
        $psi.Arguments = $quoted -join ' '
    }
    $proc = [System.Diagnostics.Process]::Start($psi)
    if ($null -eq $proc) {
        throw "Failed to start process: $FilePath"
    }
    try {
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()
        $timeoutMs = [Math]::Max(1, $TimeoutSec) * 1000
        if (-not $proc.WaitForExit($timeoutMs)) {
            try { $proc.Kill() } catch {}
            [void]$proc.WaitForExit(3000)
            throw "TIMEOUT after ${TimeoutSec}s waiting for: $FilePath $($psi.Arguments)"
        }
        [System.Threading.Tasks.Task[]]$readTasks = @($outTask, $errTask)
        [void][System.Threading.Tasks.Task]::WaitAll($readTasks, 3000)
        return [pscustomobject]@{
            ExitCode = $proc.ExitCode
            StdOut   = if ($outTask.IsCompleted) { $outTask.Result.Trim() } else { "" }
            StdErr   = if ($errTask.IsCompleted) { $errTask.Result.Trim() } else { "" }
        }
    } finally {
        $proc.Dispose()
    }
}

$pathsRes = Invoke-GuiExe -FilePath $exePath -Arguments @("--print-paths")
if ($pathsRes.ExitCode -ne 0) { throw "Exe --print-paths failed (exit=$($pathsRes.ExitCode), err=$($pathsRes.StdErr))" }
$paths = $pathsRes.StdOut | ConvertFrom-Json
if (-not $paths.frozen) { throw "Expected frozen=true from built exe" }
if (-not $paths.is_portable) { throw "Expected is_portable=true from built exe with data\\" }
if ($paths.data_dir -ne $dataDir) { throw "Unexpected data_dir: $($paths.data_dir)" }
if ($paths.limits_log -ne (Join-Path $dataDir "limits.log")) { throw "Unexpected limits_log: $($paths.limits_log)" }

$env:QT_QPA_PLATFORM = "offscreen"
$smokeRes = Invoke-GuiExe -FilePath $exePath -Arguments @("--smoke-test")
if ($smokeRes.ExitCode -ne 0 -or ($smokeRes.StdOut -notmatch "SMOKE_OK")) {
    throw "Built exe --smoke-test failed (exit=$($smokeRes.ExitCode), out=$($smokeRes.StdOut), err=$($smokeRes.StdErr))"
}
Write-Host "Exe smoke: $($smokeRes.StdOut)" -ForegroundColor Green

$tmpRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("antigravity-portable-test-" + [Guid]::NewGuid().ToString("N"))
$tmpDesktop = Join-Path $tmpRoot "Desktop"
try {
    New-Item -ItemType Directory -Path $tmpDesktop -Force | Out-Null
    $scRes = Invoke-GuiExe -FilePath $exePath -Arguments @("--create-shortcut", "--desktop-dir", $tmpDesktop)
    if ($scRes.ExitCode -ne 0 -or ($scRes.StdOut -notmatch "SHORTCUT_OK")) {
        throw "Exe --create-shortcut failed (exit=$($scRes.ExitCode), out=$($scRes.StdOut), err=$($scRes.StdErr))"
    }
    $lnkPath = Join-Path $tmpDesktop "Antigravity (Full Exit).lnk"
    if (-not (Test-Path -LiteralPath $lnkPath)) {
        throw "Shortcut file was not created: $lnkPath"
    }
    $scFailRes = Invoke-GuiExe -FilePath $exePath -Arguments @("--create-shortcut", "--desktop-dir", (Join-Path $tmpRoot "MissingDesktop"))
    if ($scFailRes.ExitCode -eq 0) {
        throw "Expected non-zero exit when --desktop-dir does not exist"
    }
} finally {
    $stateFile = Join-Path $dataDir "shortcut_state.json"
    if (Test-Path -LiteralPath $stateFile) { Remove-Item -LiteralPath $stateFile -Force }
    if (Test-Path -LiteralPath $tmpRoot) { Remove-Item -LiteralPath $tmpRoot -Recurse -Force }
}

Assert-CleanPublishedBundle -Root $projDir -BundleDir $portableDir

Write-Host "ALL PORTABLE CHECKS PASSED" -ForegroundColor Green
