<#
.SYNOPSIS
    One-command Windows installer and updater for Coursera Auto-Complete Only (Readonly Mode).
    Installs to C:\Coursera (overwriting app code if present, preserving local user DB/account),
    keeps ONLY start_autocomplete_only.bat as the launcher, runs setup for a fresh system,
    and creates/overwrites the Desktop shortcut.

.EXAMPLE
    irm https://raw.githubusercontent.com/qamarabbas-024/coursera-readonly/main/install_readonly.ps1 | iex
#>

$ErrorActionPreference = "Stop"
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.SecurityProtocolType]::SecurityProtocol
} catch {
}

function Copy-ReadonlyAppTree {
    param(
        [Parameter(Mandatory = $true)][string]$SourceDir,
        [Parameter(Mandatory = $true)][string]$TargetDir
    )

    if (-not (Test-Path $TargetDir)) {
        New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
    }

    # Preserve local per-PC runtime data & user's own Coursera account DB
    $preserveDirs = @(
        ".venv",
        ".git",
        "Library",
        "staging_downloads",
        "browser_profile",
        "chrome_debug_profile",
        "logs",
        "reports",
        "wheels"
    )
    $preserveFilePatterns = @("*.db", "*.db-wal", "*.db-shm", "*.bak", "*.log")

    # Exclude dev/full-download files so only Readonly (Auto-Complete Only) remains
    $excludeTopDirs = @(".git", ".github", "tests", "start readonly", "__pycache__")
    $excludeTopFiles = @(
        "start.bat",
        "start_manual.bat",
        "download_google_it_support.bat",
        "download_google_it_support.py",
        "install.ps1",
        "pyproject.toml",
        ".gitignore"
    )

    # Clean old app/ directory before copying fresh code so deleted modules never linger
    $destApp = Join-Path $TargetDir "app"
    if (Test-Path $destApp) {
        Remove-Item -Path $destApp -Recurse -Force
    }

    Get-ChildItem -Path $SourceDir -Force | ForEach-Object {
        $item = $_
        $name = $item.Name
        $destPath = Join-Path $TargetDir $name

        if ($item.PSIsContainer) {
            if ($excludeTopDirs -contains $name) { return }
            if (($preserveDirs -contains $name) -and (Test-Path $destPath)) { return }
            Copy-Item -Path $item.FullName -Destination $destPath -Recurse -Force
            return
        }

        if ($excludeTopFiles -contains $name) { return }

        $isProtected = $false
        foreach ($pattern in $preserveFilePatterns) {
            if ($name -like $pattern) {
                $isProtected = $true
                break
            }
        }
        if ($isProtected -and (Test-Path $destPath)) { return }

        Copy-Item -Path $item.FullName -Destination $destPath -Force
    }

    # Actively remove non-readonly launchers/scripts if upgrading an older folder
    foreach ($obsolete in $excludeTopFiles) {
        $obsoletePath = Join-Path $TargetDir $obsolete
        if (Test-Path $obsoletePath) {
            Remove-Item -Path $obsoletePath -Force -ErrorAction SilentlyContinue
        }
    }

    # Remove any __pycache__ inside app/
    if (Test-Path $destApp) {
        Get-ChildItem -Path $destApp -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Resolve-ExtractedRoot {
    param([Parameter(Mandatory = $true)][string]$ExtractDir)
    $rootFiles = @(Get-ChildItem -Path $ExtractDir -File -Force)
    $rootDirs = @(Get-ChildItem -Path $ExtractDir -Directory -Force)
    if ($rootFiles.Count -eq 0 -and $rootDirs.Count -eq 1) {
        $candidate = $rootDirs[0].FullName
        if ((Test-Path (Join-Path $candidate "main.py")) -or (Test-Path (Join-Path $candidate "setup.bat"))) {
            return $candidate
        }
    }
    return $ExtractDir
}

function New-OverwrittenDesktopShortcut {
    param(
        [Parameter(Mandatory = $true)][string]$ShortcutName,
        [Parameter(Mandatory = $true)][string]$TargetPath,
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [Parameter(Mandatory = $true)][string]$Description
    )

    $desktopDir = [Environment]::GetFolderPath("Desktop")
    if (-not $desktopDir) {
        $desktopDir = Join-Path $env:USERPROFILE "Desktop"
    }
    if (-not (Test-Path $desktopDir)) {
        New-Item -ItemType Directory -Path $desktopDir -Force | Out-Null
    }

    $lnkPath = Join-Path $desktopDir "$ShortcutName.lnk"
    if (Test-Path $lnkPath) {
        Remove-Item -Path $lnkPath -Force -ErrorAction SilentlyContinue
    }

    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($lnkPath)
    $sc.TargetPath = $TargetPath
    $sc.WorkingDirectory = $WorkingDirectory
    $sc.Description = $Description
    $sc.IconLocation = "$env:SystemRoot\System32\shell32.dll,137"
    $sc.Save()
    return $lnkPath
}

function Install-CourseraReadonly {
    param(
        [string]$InstallDir = $(if ($env:CSM_INSTALL_DIR) { $env:CSM_INSTALL_DIR } else { "C:\Coursera" }),
        [string]$RepoOwner = $(if ($env:CSM_REPO_OWNER) { $env:CSM_REPO_OWNER } else { "qamarabbas-024" }),
        [string]$RepoName = $(if ($env:CSM_REPO_NAME) { $env:CSM_REPO_NAME } else { "coursera-readonly" }),
        [string]$Branch = $(if ($env:CSM_BRANCH) { $env:CSM_BRANCH } else { "main" }),
        [string]$GitHubToken = $env:CSM_GITHUB_TOKEN,
        [switch]$SkipSetup
    )

    if (-not $SkipSetup -and $env:CSM_SKIP_SETUP -eq "1") {
        $SkipSetup = $true
    }

    Write-Host "==========================================================" -ForegroundColor Cyan
    Write-Host " Coursera Auto-Complete (Readonly) - One-Command Installer" -ForegroundColor Cyan
    Write-Host " Target Folder : $InstallDir" -ForegroundColor Gray
    Write-Host " Mode          : Auto-Complete Only (Fresh Per-PC Account)" -ForegroundColor Gray
    Write-Host "==========================================================" -ForegroundColor Cyan

    $tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("csm-ro-install-" + [Guid]::NewGuid().ToString("N"))

    # Safety guard: never strip a developer Git checkout (would delete start.bat, tests, pyproject, etc.)
    if ((Test-Path (Join-Path $InstallDir ".git")) -and $env:CSM_FORCE_READONLY -ne "1") {
        throw (
            "'$InstallDir' is a Git developer checkout. Readonly installer refuses to overwrite it. " +
            "Use a different folder: `$env:CSM_INSTALL_DIR = 'C:\CourseraReadonly'` (or set `$env:CSM_FORCE_READONLY = '1')."
        )
    }

    New-Item -ItemType Directory -Path $tempRoot -Force | Out-Null

    try {
        Write-Host ""
        Write-Host "[1/4] Downloading latest release from GitHub ($RepoOwner/$RepoName@$Branch)..." -ForegroundColor Yellow
        $zipFile = Join-Path $tempRoot "repo.zip"
        $headers = @{ "User-Agent" = "CourseraReadonly-Installer" }
        if ($GitHubToken) {
            $uri = "https://api.github.com/repos/$RepoOwner/$RepoName/zipball/$Branch"
            $headers["Authorization"] = "Bearer $GitHubToken"
            $headers["Accept"] = "application/vnd.github+json"
        } else {
            $uri = "https://github.com/$RepoOwner/$RepoName/archive/refs/heads/$Branch.zip"
        }
        Invoke-WebRequest -Uri $uri -Headers $headers -OutFile $zipFile -UseBasicParsing

        Write-Host "[2/4] Installing/overwriting Readonly files into $InstallDir..." -ForegroundColor Yellow
        $extractDir = Join-Path $tempRoot "extracted"
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($zipFile, $extractDir)
        $repoRoot = Resolve-ExtractedRoot -ExtractDir $extractDir
        Copy-ReadonlyAppTree -SourceDir $repoRoot -TargetDir $InstallDir

        $autoBat = Join-Path $InstallDir "start_autocomplete_only.bat"
        $setupBat = Join-Path $InstallDir "setup.bat"
        $mainPy = Join-Path $InstallDir "main.py"
        if (-not (Test-Path $mainPy) -or -not (Test-Path $autoBat) -or -not (Test-Path $setupBat)) {
            throw "Required files (main.py / setup.bat / start_autocomplete_only.bat) missing in '$InstallDir'."
        }
        Write-Host "Readonly files installed cleanly (only start_autocomplete_only.bat retained)." -ForegroundColor Green

        Write-Host ""
        Write-Host "[3/4] Running new-system setup (Python, .venv, Playwright, dependencies)..." -ForegroundColor Yellow
        if ($SkipSetup) {
            Write-Host "Skipped setup.bat (SkipSetup requested)." -ForegroundColor DarkGray
        } else {
            Push-Location $InstallDir
            try {
                & cmd.exe /c "setup.bat --no-pause"
                if ($LASTEXITCODE -ne 0) {
                    throw "setup.bat exited with code $LASTEXITCODE."
                }
            } finally {
                Pop-Location
            }
        }

        Write-Host ""
        Write-Host "[4/4] Creating/overwriting Desktop shortcut..." -ForegroundColor Yellow
        $lnk = New-OverwrittenDesktopShortcut `
            -ShortcutName "Coursera Auto-Complete" `
            -TargetPath $autoBat `
            -WorkingDirectory $InstallDir `
            -Description "Launch Coursera Auto-Complete Only (Readonly Mode)"
        Write-Host "Desktop shortcut ready: $lnk" -ForegroundColor Green

        Write-Host ""
        Write-Host "==========================================================" -ForegroundColor Green
        Write-Host " Readonly Setup Complete!" -ForegroundColor Green
        Write-Host " Folder   : $InstallDir" -ForegroundColor White
        Write-Host " Launcher : $autoBat" -ForegroundColor White
        Write-Host " Shortcut : $lnk" -ForegroundColor White
        Write-Host " Database : Fresh per-PC coursera_manager.db (created on first run)" -ForegroundColor White
        Write-Host "==========================================================" -ForegroundColor Green
    } finally {
        if (Test-Path $tempRoot) {
            Remove-Item -Path $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

if ($env:CSM_IMPORT_ONLY -ne "1") {
    Install-CourseraReadonly
}

