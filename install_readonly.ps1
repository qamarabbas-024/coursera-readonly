<#
.SYNOPSIS
    One-command Windows installer and updater for Coursera Auto-Complete Only (Readonly Mode).
    Installs to C:\Coursera (overwriting app code if present, preserving local user DB/account),
    keeps ONLY start_autocomplete_only.bat as the launcher, runs setup for a fresh system,
    and creates/overwrites the Desktop shortcut.

.EXAMPLE
    irm https://github.com/qamarabbas-024/coursera-readonly/raw/main/install_readonly.ps1 | iex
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
    $preserveFilePatterns = @("*.db", "*.db-wal", "*.db-shm", "*.bak", "*.log", "license.lic", ".locked_client")

    # Exclude dev/full-download files so only Readonly (Auto-Complete Only) remains
    $excludeTopDirs = @(".git", ".github", "tests", "start readonly", "backups", "network_fix", "__pycache__")
    $excludeTopFiles = @(
        "start.bat",
        "start_manual.bat",
        "manage_clients.bat",
        "PROJECT_MEMORY.md",
        "download_google_it_support.bat",
        "download_google_it_support.py",
        "install.ps1",
        "pyproject.toml",
        ".gitignore"
    )

    # Validate extracted source BEFORE touching existing target app/
    if (-not (Test-Path (Join-Path $SourceDir "main.py")) -or -not (Test-Path (Join-Path $SourceDir "app"))) {
        throw "Downloaded archive is missing required files (main.py / app/). Aborting without modifying '$TargetDir'."
    }

    # Clean old app/ and license_kit/ before copying fresh code so deleted modules never linger
    # and PowerShell Copy-Item never nests license_kit\license_kit on upgrades
    $destApp = Join-Path $TargetDir "app"
    foreach ($cleanDir in @("app", "license_kit")) {
        $destClean = Join-Path $TargetDir $cleanDir
        if (Test-Path $destClean) {
            Remove-Item -Path $destClean -Recurse -Force
        }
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

    # Remove any __pycache__ inside app/ and never ship admin scripts to clients
    if (Test-Path $destApp) {
        Get-ChildItem -Path $destApp -Recurse -Directory -Force -Filter "__pycache__" -ErrorAction SilentlyContinue |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
    foreach ($adminScript in @("license_kit\keygen.py", "license_kit\manage_licenses.py", "license_kit\admin_dashboard.py")) {
        $adminPath = Join-Path $TargetDir $adminScript
        if (Test-Path $adminPath) {
            Remove-Item -Path $adminPath -Force -ErrorAction SilentlyContinue
        }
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
        [string]$InstallDir = $(
            if ($env:CSM_INSTALL_DIR) { $env:CSM_INSTALL_DIR }
            elseif ($env:CSM_LOCKED_CLIENT -eq "1") { Join-Path $env:LOCALAPPDATA ".csm" }
            else { "C:\Coursera" }
        ),
        [string]$RepoOwner = $(if ($env:CSM_REPO_OWNER) { $env:CSM_REPO_OWNER } else { "qamarabbas-024" }),
        [string]$RepoName = $(if ($env:CSM_REPO_NAME) { $env:CSM_REPO_NAME } else { "coursera-readonly" }),
        [string]$Branch = $(if ($env:CSM_BRANCH) { $env:CSM_BRANCH } else { "main" }),
        [string]$GitHubToken = $env:CSM_GITHUB_TOKEN,
        [switch]$LockedClient,
        [string]$ClientName = $(if ($env:CSM_CLIENT_NAME) { $env:CSM_CLIENT_NAME } else { "Authorized Client" }),
        [string]$LicenseKey = $env:CSM_KEY,
        [switch]$SkipSetup
    )

    if (-not $SkipSetup -and $env:CSM_SKIP_SETUP -eq "1") {
        $SkipSetup = $true
    }
    if (-not $LockedClient -and $env:CSM_LOCKED_CLIENT -eq "1") {
        $LockedClient = $true
    }

    # Optional remote GitHub Gist key gate when CSM_KEY is supplied
    $keyExpires = $null
    if ($LockedClient -and $LicenseKey) {
        $normKey = $LicenseKey.Trim().ToUpper()
        $regUrl = "https://gist.githubusercontent.com/qamarabbas-024/b065cf46fe17ef00d41f0e8246f53804/raw/csm_licenses.json"
        $regFile = Join-Path ([System.IO.Path]::GetTempPath()) ("csm-reg-" + [Guid]::NewGuid().ToString("N") + ".json")
        try {
            $curlCmd = Get-Command curl.exe -ErrorAction SilentlyContinue
            if ($curlCmd) {
                & $curlCmd.Source -fsSL --retry 3 $regUrl -o $regFile
            } else {
                Invoke-WebRequest -Uri $regUrl -OutFile $regFile -UseBasicParsing
            }
            $regData = Get-Content -Path $regFile -Raw | ConvertFrom-Json
        } finally {
            Remove-Item -Path $regFile -Force -ErrorAction SilentlyContinue
        }
        $keyProp = $regData.keys.PSObject.Properties[$normKey]
        if (-not $keyProp) {
            throw "Invalid license key '$normKey'. Contact support."
        }
        $keyEntry = $keyProp.Value
        if (-not $keyEntry.active) {
            throw "License key '$normKey' has been deactivated."
        }
        $alreadyInstalled = Test-Path (Join-Path $InstallDir "license.lic")
        if ((-not $keyEntry.install_open) -and (-not $alreadyInstalled)) {
            throw "License key '$normKey' has already been used on another PC. Contact support."
        }
        if ($keyEntry.client) { $ClientName = [string]$keyEntry.client }
        if ($keyEntry.expires_at) { $keyExpires = [string]$keyEntry.expires_at }
        $LicenseKey = $normKey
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

    # Stop any running python/pythonw/node or .csm debug browser processes locking files inside $InstallDir
    # (never touches the user's personal Chrome tabs or AnyDesk — matches ONLY CommandLine/ExecutablePath inside $InstallDir)
    try {
        $normInstall = [System.IO.Path]::GetFullPath($InstallDir).ToLowerInvariant()
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
            Where-Object {
                ($_.ExecutablePath -and $_.ExecutablePath.ToLowerInvariant().Contains($normInstall)) -or
                ($_.CommandLine -and $_.CommandLine.ToLowerInvariant().Contains($normInstall))
            } |
            ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Milliseconds 700
    } catch {
    }

    # Clean-slate reinstall when CSM_FRESH=1: wipe old install folder, legacy readonly folder, and old session/account anchor
    if ($env:CSM_FRESH -eq "1") {
        if (Test-Path "HKCU:\Software\CSMClientLock") {
            Remove-Item -Path "HKCU:\Software\CSMClientLock" -Recurse -Force -ErrorAction SilentlyContinue
        }
        $wipeTargets = @($InstallDir)
        if ($InstallDir -ne "C:\Coursera" -and (Test-Path "C:\Coursera") -and (-not (Test-Path "C:\Coursera\.git")) -and (-not (Test-Path "C:\Coursera\start.bat"))) {
            $wipeTargets += "C:\Coursera"
        }
        foreach ($wt in $wipeTargets) {
            if (Test-Path $wt) {
                Write-Host "[0/4] Clean reinstall (CSM_FRESH=1): removing old version & session at $wt..." -ForegroundColor Yellow
                try {
                    $oldItem = Get-Item -Path $wt -Force
                    $oldItem.Attributes = $oldItem.Attributes -band (-bnot [System.IO.FileAttributes]::Hidden)
                } catch {
                }
                Remove-Item -Path $wt -Recurse -Force -ErrorAction SilentlyContinue
                if (Test-Path $wt) {
                    Start-Sleep -Seconds 1
                    cmd.exe /d /c "rmdir /s /q `"$wt`"" >$null 2>$null
                }
            }
        }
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
        $curlExe = Get-Command curl.exe -ErrorAction SilentlyContinue
        $downloaded = $false
        if ($curlExe) {
            $curlArgs = @("-fSL", "--retry", "3", "--retry-delay", "2", "-A", "CourseraReadonly-Installer", "-o", $zipFile)
            if ($GitHubToken) {
                $curlArgs += @("-H", "Authorization: Bearer $GitHubToken", "-H", "Accept: application/vnd.github+json")
            }
            $curlArgs += $uri
            & $curlExe.Source @curlArgs
            if ($LASTEXITCODE -eq 0 -and (Test-Path $zipFile) -and ((Get-Item $zipFile).Length -gt 1024)) {
                $downloaded = $true
            }
        }
        if (-not $downloaded) {
            Invoke-WebRequest -Uri $uri -Headers $headers -OutFile $zipFile -UseBasicParsing
        }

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
                & cmd.exe /d /c "`"$setupBat`" --no-pause --skip-ffmpeg"
                if ($LASTEXITCODE -ne 0) {
                    throw "setup.bat exited with code $LASTEXITCODE."
                }
            } finally {
                Pop-Location
            }
        }

        if ($LockedClient) {
            Write-Host ""
            Write-Host "[Lock] Binding hardware license to this PC and hiding install folder..." -ForegroundColor Yellow
            $markerPath = Join-Path $InstallDir ".locked_client"
            [System.IO.File]::WriteAllText($markerPath, "1", [System.Text.UTF8Encoding]::new($false))
            $venvPy = Join-Path $InstallDir ".venv\Scripts\python.exe"
            $licPath = Join-Path $InstallDir "license.lic"
            if ((Test-Path $venvPy) -and ((-not (Test-Path $licPath)) -or $LicenseKey)) {
                $expPy = if ($keyExpires) { "r'$keyExpires'" } else { "None" }
                $keyPy = if ($LicenseKey) { "r'$LicenseKey'" } else { "None" }
                $bindCode = "import sys; sys.path.insert(0, r'$InstallDir\license_kit'); from license_guard import bind_license_to_this_pc; bind_license_to_this_pc(r'$licPath', r'$ClientName', expires_at=$expPy, license_key=$keyPy)"
                & $venvPy -c $bindCode
                if ($LASTEXITCODE -ne 0) {
                    throw "Failed to bind hardware license to this machine."
                }
            }
            # Hide ONLY the top-level directory (never recursive /S and never +S, so SQLite & Chrome work 100%)
            try {
                $dirItem = Get-Item -Path $InstallDir -Force
                $dirItem.Attributes = $dirItem.Attributes -bor [System.IO.FileAttributes]::Hidden
            } catch {
            }
        }

        Write-Host ""
        Write-Host "[4/4] Creating/overwriting Desktop shortcut and running built-in self-test..." -ForegroundColor Yellow
        $lnk = New-OverwrittenDesktopShortcut `
            -ShortcutName "Coursera Auto-Complete" `
            -TargetPath $autoBat `
            -WorkingDirectory $InstallDir `
            -Description "Launch Coursera Auto-Complete Only (Readonly Mode)"
        Write-Host "Desktop shortcut ready: $lnk" -ForegroundColor Green

        $selfPy = Join-Path $InstallDir ".venv\Scripts\python.exe"
        if (Test-Path $selfPy) {
            $selfCheck = "import sys, tkinter; from pathlib import Path; base = Path(r'$InstallDir'); sys.path.insert(0, str(base)); sys.path.insert(0, str(base / 'license_kit')); import main; from app.browser.session_manager import find_installed_chrome; from app.browser.coursera_agent import CourseraAutonomousAgent; from app.browser.course_discovery import discover_enrolled_courses, discover_course_modules; from app.database import Database; tkinter.Tcl().eval('info patchlevel'); b = find_installed_chrome(); db = Database(base / 'coursera_manager.db'); db.close(); print('[OK] Browser Detected:', b or 'Playwright Chromium'); print('[OK] Core Automation (Videos/Readings/RolePlay/Ungraded/AutoEnroll): READY (1-Tab Read-Only)'); print('[OK] SQLite DB & Tkinter GUI: READY')"
            & $selfPy -c $selfCheck
            if ($LASTEXITCODE -ne 0) {
                throw "Built-in self-test failed (exit=$LASTEXITCODE)."
            }
            if ($LockedClient) {
                $licCheck = "import sys; from pathlib import Path; sys.path.insert(0, r'$InstallDir\license_kit'); from license_guard import verify_license_file; ok, msg = verify_license_file(Path(r'$InstallDir\license.lic'), check_remote=True); assert ok, msg; print('[OK] Hardware Lock & Gist Key:', msg)"
                & $selfPy -c $licCheck
                if ($LASTEXITCODE -ne 0) {
                    throw "License self-test failed (exit=$LASTEXITCODE)."
                }
            }
        }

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
