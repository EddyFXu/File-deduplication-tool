Param(
    [string]$PythonPath
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot

function Resolve-Python {
    param(
        [string]$Requested
    )
    if (-not $Requested) {
        try {
            $cmd = Get-Command python -ErrorAction Stop
            return $cmd.Path
        } catch {
            return $null
        }
    }
    if ($Requested -notlike "*\*" -and $Requested -notlike "*:*") {
        try {
            $cmd = Get-Command $Requested -ErrorAction Stop
            return $cmd.Path
        } catch {
            return $null
        }
    }
    return $Requested
}

if ($PythonPath) {
    $Python = Resolve-Python -Requested $PythonPath
    if (-not $Python) {
        Write-Error "无法解析指定的 Python: $PythonPath，请填写完整的 python.exe 路径，例如 C:\Users\...\Python312\python.exe"
        exit 1
    }
    if ($Python -like "*WindowsApps*") {
        Write-Error "当前指定的 Python 来自 WindowsApps：$PythonPath`n请改用真实的 python.exe 路径，例如 C:\Users\...\Python312\python.exe"
        exit 1
    }
    Write-Host "Using Python from -PythonPath: $Python"
} else {
    try {
        $Python = Resolve-Python -Requested "python"
        if (-not $Python) {
            throw "未能自动找到可用的 python.exe"
        }
        if ($Python -like "*WindowsApps*") {
            throw "检测到的 python 来自 WindowsApps"
        }
        Write-Host "Auto-detected Python: $Python"
    } catch {
        Write-Error "请通过 -PythonPath 指定真实 python.exe（不要是 WindowsApps 别名），例如 C:\Users\hlxf\AppData\Local\Programs\Python\Python312\python.exe"
        exit 1
    }
}

Write-Host "Using Python: $Python"

# Check and install dependencies
Write-Host "Checking build dependencies (PyInstaller, Pillow, imageio)..."
$required = @(
    @{ Import = "PyInstaller"; Pip = "pyinstaller" },
    @{ Import = "PIL";         Pip = "pillow"     },
    @{ Import = "imageio";     Pip = "imageio"    }
)
$missing = @()
try {
    foreach ($m in $required) {
        $name = $m.Import
        try {
            & $Python -c "import importlib; importlib.import_module('$name')" | Out-Null
        } catch {
            $missing += $m
        }
    }
    if ($missing.Count -gt 0) {
        $pipNames = $missing | ForEach-Object { $_.Pip }
        Write-Host "Missing packages: $($pipNames -join ", "), installing via pip..."
        & $Python -m pip install @pipNames
    } else {
        Write-Host "All required packages are already installed."
    }
} catch {
    Write-Warning "依赖检查或自动安装时出错：$_"
}

$appPath = Join-Path $Root "app.py"
if (Test-Path $appPath) {
    try {
        $content = Get-Content -Path $appPath -Raw
        if ($content -match 'APP_VERSION\s*=\s*\"v(\d+)\.(\d+)\.(\d+)\"') {
            $major = [int]$matches[1]
            $minor = [int]$matches[2]
            $patch = [int]$matches[3] + 1
            $newVersion = "v$major.$minor.$patch"
            Write-Host "Bumping APP_VERSION to $newVersion"
            $content = [regex]::Replace($content, 'APP_VERSION\s*=\s*\"v\d+\.\d+\.\d+\"', "APP_VERSION = `"$newVersion`"", 1)
            Set-Content -Path $appPath -Value $content -Encoding UTF8
        }
    } catch {
        Write-Warning "更新 APP_VERSION 失败：$_"
    }
}

# Prepare build/dist with backup
Write-Host "Preparing build/dist (with backup)..."
$distDir = Join-Path $Root "dist"
$distBackup = Join-Path $Root "dist_backup"
if (Test-Path $distBackup) {
    Remove-Item -Recurse -Force $distBackup -ErrorAction SilentlyContinue
}
if (Test-Path $distDir) {
    try {
        Write-Host "Backing up existing dist to $distBackup"
        Rename-Item -Path $distDir -NewName $distBackup
    } catch {
        Write-Warning "无法备份 dist 目录：$_"
    }
}
Write-Host "Cleaning build directory..."
Remove-Item -Recurse -Force "$Root\build" -ErrorAction SilentlyContinue

# Build assets
Write-Host "Building assets..."
& $Python "$Root\_build_assets.py"

# Build EXE with detailed log
Write-Host "Building EXE with PyInstaller..."
$logPath = Join-Path $Root "build_log.txt"
try {
    "==== Build $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ====" | Out-File -FilePath $logPath -Encoding UTF8
    & $Python -m PyInstaller `
        --noconfirm `
        --clean `
        --onefile `
        --windowed `
        --icon "$Root\assets\logo.ico" `
        --add-data "$Root\assets;assets" `
        --name "FileDedupTool" `
        --distpath "$Root\dist" `
        --workpath "$Root\build" `
        "$Root\app.py"
} catch {
    Write-Warning "调用 PyInstaller 时发生异常：$_，详细信息见 $logPath"
}

# Verify output
$distDir = Join-Path $Root "dist"
$src = Join-Path $distDir "FileDedupTool.exe"

if (-not (Test-Path $src)) {
    Write-Error "打包失败：未找到生成的 $src，请检查 PyInstaller 输出日志"
    if (Test-Path $distBackup) {
        Write-Warning "恢复上一次构建的 dist 目录"
        Remove-Item -Recurse -Force $distDir -ErrorAction SilentlyContinue
        Rename-Item -Path $distBackup -NewName $distDir
    }
    exit 1
}

if (Test-Path $distBackup) {
    Remove-Item -Recurse -Force $distBackup -ErrorAction SilentlyContinue
}

Write-Host "生成新的可执行文件: $src"
Write-Host "Done."
