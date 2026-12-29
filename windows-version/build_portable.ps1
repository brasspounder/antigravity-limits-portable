# Build portable Windows bundle (PyInstaller --onedir, Option A without relay, no installer)
# Safety guarantees:
# - Never deletes an existing AntigravityLimits-Portable directory containing non-empty data\
# - Always stages into a fresh isolated directory and verifies physical containment + no reparse points
# - Swaps in the new bundle only after PyInstaller completes and output validation passes
param(
    [switch]$KeepBuild
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Assert-NoReparseInAncestors {
    param(
        [Parameter(Mandatory = $true)][string]$Path
    )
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

function Assert-PortableDataSafeToReplace {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$DistDir
    )
    if (-not (Test-Path -LiteralPath $DistDir)) { return }
    Assert-SafeBoundaryDir -Root $Root -Target $DistDir
    $dataPath = Join-Path $DistDir "data"
    if (Test-Path -LiteralPath $dataPath) {
        Assert-SafeBoundaryDir -Root $DistDir -Target $dataPath
        if (-not (Test-Path -LiteralPath $dataPath -PathType Container)) {
            throw "Existing portable data path is not a directory: $dataPath. Aborting without modifying dist."
        }
        $items = @(Get-ChildItem -LiteralPath $dataPath -Force -ErrorAction Stop)
        if ($items.Count -gt 0) {
            throw "Existing distribution '$DistDir' contains $($items.Count) item(s) in data\. Move or back up user data before rebuilding."
        }
    }
}

function Assert-StagedBundleClean {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$BundleDir,
        [Parameter(Mandatory = $true)][string]$ExeName
    )
    Assert-NoReparseInTree -Root $Root -Dir $BundleDir
    $dataPath = Join-Path $BundleDir "data"
    if (-not (Test-Path -LiteralPath $dataPath -PathType Container)) {
        throw "BUNDLE GUARD: Missing required empty data\ directory in '$BundleDir'."
    }
    Assert-PortableDataSafeToReplace -Root $Root -DistDir $BundleDir

    $allowedTop = @($ExeName, "_internal", "data", "README.txt", "README_RU.txt")
    $topEntries = @(Get-ChildItem -LiteralPath $BundleDir -Force -ErrorAction Stop)
    foreach ($entry in $topEntries) {
        if ($allowedTop -notcontains $entry.Name) {
            throw "BUNDLE GUARD: Unexpected top-level entry '$($entry.Name)' in '$BundleDir'."
        }
    }
    foreach ($req in $allowedTop) {
        $reqPath = Join-Path $BundleDir $req
        if (-not (Test-Path -LiteralPath $reqPath)) {
            throw "BUNDLE GUARD: Missing required entry '$req' in '$BundleDir'."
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
    $allEntries = @(Get-ChildItem -LiteralPath $BundleDir -Recurse -Force -ErrorAction Stop)
    foreach ($e in $allEntries) {
        $nameLow = $e.Name.ToLowerInvariant()
        if ($forbiddenExact -contains $nameLow) {
            throw "BUNDLE GUARD: Forbidden runtime/secret file found in bundle: $($e.FullName)"
        }
        if ($nameLow.EndsWith(".dpapi") -or $nameLow.EndsWith(".log") -or ($e.PSIsContainer -and $nameLow -match '^slot-\d+$')) {
            throw "BUNDLE GUARD: Forbidden runtime artifact found in bundle: $($e.FullName)"
        }
    }
}

function Remove-VerifiedTempDir {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$Dir
    )
    if (-not (Test-Path -LiteralPath $Dir)) { return }
    Assert-NoReparseInTree -Root $Root -Dir $Dir
    Remove-Item -LiteralPath $Dir -Recurse -Force
}

$winDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $winDir
$limitsDir = Join-Path $repoRoot "antigravity-limits"

$appName = "AntigravityFullExit"
$portableName = "AntigravityLimits-Portable"
$distRoot = Join-Path $winDir "dist"
$portableDir = Join-Path $distRoot $portableName
$runTag = [Guid]::NewGuid().ToString("N").Substring(0, 12)
$stagingDir = Join-Path $winDir ("build_src_" + $runTag)
$buildDir = Join-Path $winDir ("build_" + $runTag)
$stageDistDir = Join-Path $distRoot ("_stage_" + $runTag)
$backupDir = Join-Path $distRoot ("_prev_" + $runTag)
$iconPath = Join-Path $winDir "antigravity.ico"
$readmeEnSrc = Join-Path $winDir "PORTABLE_README_EN.txt"
$readmeRuSrc = Join-Path $winDir "PORTABLE_README.txt"

Assert-SafeBoundaryDir -Root $winDir -Target $stagingDir
Assert-SafeBoundaryDir -Root $winDir -Target $buildDir
Assert-SafeBoundaryDir -Root $winDir -Target $stageDistDir
Assert-SafeBoundaryDir -Root $winDir -Target $portableDir
Assert-SafeBoundaryDir -Root $winDir -Target $backupDir

$requiredInputs = @(
    (Join-Path $winDir "app_entry.py"),
    (Join-Path $limitsDir "antigravity_limits_core.py"),
    (Join-Path $limitsDir "window_tracker.py"),
    (Join-Path $limitsDir "antigravity_limits.pyw"),
    $iconPath,
    $readmeEnSrc,
    $readmeRuSrc
)
foreach ($p in $requiredInputs) {
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) {
        throw "Required build input missing: $p"
    }
}

# Pre-build safety check: refuse to overwrite an existing distribution holding user data
Assert-PortableDataSafeToReplace -Root $winDir -DistDir $portableDir

$swappedOld = $false
$placedNew = $false
try {
    Write-Host "[1/4] Preparing clean isolated staging sources..." -ForegroundColor Cyan
    New-Item -ItemType Directory -Path $stagingDir -Force | Out-Null
    New-Item -ItemType Directory -Path $stageDistDir -Force | Out-Null

    # Stage .pyw files as .py modules so PyInstaller analyzes imports cleanly without touching live scripts
    Copy-Item -LiteralPath (Join-Path $winDir "app_entry.py") -Destination (Join-Path $stagingDir "app_entry.py")
    Copy-Item -LiteralPath (Join-Path $limitsDir "antigravity_limits_core.py") -Destination (Join-Path $stagingDir "antigravity_limits_core.py")
    Copy-Item -LiteralPath (Join-Path $limitsDir "window_tracker.py") -Destination (Join-Path $stagingDir "window_tracker.py")
    Copy-Item -LiteralPath (Join-Path $limitsDir "antigravity_limits.pyw") -Destination (Join-Path $stagingDir "antigravity_limits_app.py")

    Write-Host "[2/4] Building portable bundle with PyInstaller (--onedir --windowed)..." -ForegroundColor Cyan
    $excludes = @(
        "PySide6.QtNetwork",
        "PySide6.QtSql",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuickWidgets",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebChannel",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        "PySide6.QtSvg",
        "PySide6.QtSvgWidgets",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.QtCharts",
        "PySide6.QtDataVisualization",
        "PySide6.QtOpenGL",
        "PySide6.QtOpenGLWidgets",
        "PySide6.QtTest",
        "PySide6.QtXml",
        "PySide6.QtPrintSupport",
        "PySide6.QtDesigner",
        "PySide6.QtHelp",
        "PySide6.QtPositioning",
        "PySide6.QtLocation",
        "PySide6.QtSensors",
        "PySide6.QtSerialPort",
        "PySide6.QtBluetooth",
        "PySide6.QtNfc",
        "PySide6.QtWebSockets",
        "PySide6.QtDBus",
        "tkinter",
        "unittest",
        "pytest"
    )

    $pyiArgs = @(
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name", $appName,
        "--icon", $iconPath,
        "--paths", $stagingDir,
        "--distpath", $stageDistDir,
        "--workpath", $buildDir,
        "--specpath", $buildDir,
        "--hidden-import", "antigravity_limits_core",
        "--hidden-import", "window_tracker",
        "--hidden-import", "antigravity_limits_app"
    )
    foreach ($mod in $excludes) {
        $pyiArgs += @("--exclude-module", $mod)
    }
    $pyiArgs += (Join-Path $stagingDir "app_entry.py")

    & pyinstaller @pyiArgs
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }

    Write-Host "[3/4] Validating staged bundle and swapping into dist..." -ForegroundColor Cyan
    $rawOutDir = Join-Path $stageDistDir $appName
    $stagedExe = Join-Path $rawOutDir "$appName.exe"
    if (-not (Test-Path -LiteralPath $stagedExe -PathType Leaf)) {
        throw "Expected PyInstaller executable missing: $stagedExe"
    }
    Assert-SafeBoundaryDir -Root $stageDistDir -Target $rawOutDir

    New-Item -ItemType Directory -Path (Join-Path $rawOutDir "data") -Force | Out-Null
    Copy-Item -LiteralPath $readmeEnSrc -Destination (Join-Path $rawOutDir "README.txt")
    Copy-Item -LiteralPath $readmeRuSrc -Destination (Join-Path $rawOutDir "README_RU.txt")

    # Verify the ENTIRE staged bundle (allowlist, no reparse points, empty data\, no forbidden runtime files) BEFORE commit
    Assert-StagedBundleClean -Root $stageDistDir -BundleDir $rawOutDir -ExeName "$appName.exe"

    # Re-validate existing distribution RIGHT BEFORE commit (data\ may have appeared during build!)
    Assert-PortableDataSafeToReplace -Root $winDir -DistDir $portableDir

    if (Test-Path -LiteralPath $portableDir) {
        Move-Item -LiteralPath $portableDir -Destination $backupDir
        $swappedOld = $true
    }
    Move-Item -LiteralPath $rawOutDir -Destination $portableDir
    $placedNew = $true

    if ($swappedOld -and (Test-Path -LiteralPath $backupDir)) {
        try {
            Assert-PortableDataSafeToReplace -Root $distRoot -DistDir $backupDir
            Remove-VerifiedTempDir -Root $distRoot -Dir $backupDir
            $swappedOld = $false
        } catch {
            Write-Warning "Preserved previous distribution at '$backupDir' because cleanup safety check failed: $_"
        }
    }
} catch {
    if ($swappedOld -and (-not $placedNew) -and (Test-Path -LiteralPath $backupDir) -and (-not (Test-Path -LiteralPath $portableDir))) {
        Move-Item -LiteralPath $backupDir -Destination $portableDir
    }
    throw
} finally {
    Write-Host "[4/4] Cleaning temporary build artifacts..." -ForegroundColor Cyan
    if (-not $KeepBuild) {
        foreach ($tmp in @($stagingDir, $buildDir, $stageDistDir)) {
            if (Test-Path -LiteralPath $tmp) {
                try {
                    Remove-VerifiedTempDir -Root $winDir -Dir $tmp
                } catch {
                    Write-Warning "Failed to clean temp dir '$tmp': $_"
                }
            }
        }
    }
}

$files = Get-ChildItem -LiteralPath $portableDir -Recurse -File
$totalBytes = ($files | Measure-Object -Property Length -Sum).Sum
$sizeMb = [Math]::Round($totalBytes / 1MB, 1)
$exePath = Join-Path $portableDir "$appName.exe"

Write-Host "BUILD OK: $exePath" -ForegroundColor Green
Write-Host "Portable folder: $portableDir ($sizeMb MB, $($files.Count) files)" -ForegroundColor Green
