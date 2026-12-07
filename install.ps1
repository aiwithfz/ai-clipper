# AI Clipper - one-click installer for Windows 10/11.
# Run it with "Install AI Clipper.bat". Everything goes into this folder (no admin rights needed):
#   tools\uv      - uv, a small tool that installs Python and packages
#   tools\python  - a private copy of Python 3.12
#   .venv         - the app's packages
#   bin           - FFmpeg (only if it isn't installed on the PC already)
# Safe to run again: it repairs / updates what is missing.

param([switch]$NoShortcut)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"          # makes downloads much faster in Windows PowerShell
$App = $PSScriptRoot
Set-Location $App
Start-Transcript -Path (Join-Path $App "install.log") -Force | Out-Null

function Step($t) { Write-Host ""; Write-Host "==> $t" -ForegroundColor Cyan }
function Ok($t)   { Write-Host "    $t" -ForegroundColor Green }
function Info($t) { Write-Host "    $t" }
function Warn($t) { Write-Host "    $t" -ForegroundColor Yellow }

function Download($url, $out) {
    for ($i = 1; $i -le 3; $i++) {
        try { Invoke-WebRequest -Uri $url -OutFile $out -UseBasicParsing; return }
        catch { if ($i -eq 3) { throw }; Warn "Download failed, retrying ($i/3)..."; Start-Sleep -Seconds 3 }
    }
}

try {
    Write-Host "AI Clipper installer" -ForegroundColor White
    Write-Host "Folder: $App"
    if ($App -match "[^\x00-\x7F]") { Warn "Tip: a folder path with only English letters avoids problems (e.g. C:\AI-Clipper)." }

    # ---------------------------------------------------------------- 1. uv
    Step "1/5  Getting the installer tool (uv)"
    $uvDir = Join-Path $App "tools\uv"
    $uv = Join-Path $uvDir "uv.exe"
    if (-not (Test-Path $uv)) {
        New-Item -ItemType Directory -Force $uvDir | Out-Null
        $zip = Join-Path $env:TEMP "uv-ai-clipper.zip"
        Download "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip" $zip
        Expand-Archive -Path $zip -DestinationPath $uvDir -Force
        Remove-Item $zip -Force
        $found = Get-ChildItem $uvDir -Recurse -Filter uv.exe | Select-Object -First 1
        if ($found -and $found.FullName -ne $uv) { Move-Item $found.FullName $uv -Force }
    }
    Ok ("uv " + ((& $uv --version) -replace "^uv ", ""))
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $App "tools\python"
    $env:UV_LINK_MODE = "copy"

    # ---------------------------------------------------------------- 2. Python
    Step "2/5  Python 3.12"
    $py = Join-Path $App ".venv\Scripts\python.exe"
    if (-not (Test-Path $py)) {
        & $uv venv --python 3.12 --python-preference only-managed .venv
        if ($LASTEXITCODE -ne 0) { throw "Could not create the Python environment." }
    }
    Ok (& $py --version)

    # ---------------------------------------------------------------- 3. packages
    Step "3/5  App packages (first time: a few minutes)"
    & $uv pip install --python $py -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "Installing packages failed (see the messages above)." }
    $gpu = $null
    try { $gpu = (& nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>$null | Select-Object -First 1) } catch {}
    if ($gpu) {
        Info "NVIDIA GPU found: $gpu"
        Info "Adding GPU speech-to-text libraries (~1 GB)..."
        & $uv pip install --python $py -r requirements-gpu.txt
        if ($LASTEXITCODE -ne 0) { Warn "GPU libraries failed to install - speech-to-text will use the CPU (slower)." }
        else { Ok "GPU acceleration ready" }
    } else {
        Warn "No NVIDIA GPU found - speech-to-text will run on the CPU (works, but slower)."
    }

    # ---------------------------------------------------------------- 4. FFmpeg
    Step "4/5  FFmpeg (video tool)"
    $bin = Join-Path $App "bin"
    if (Get-Command ffmpeg -ErrorAction SilentlyContinue) {
        Ok "Already installed on this PC"
    } elseif (Test-Path (Join-Path $bin "ffmpeg.exe")) {
        Ok "Already in the app folder"
    } else {
        Info "Downloading FFmpeg (~100 MB)..."
        $zip = Join-Path $env:TEMP "ffmpeg-ai-clipper.zip"
        $tmp = Join-Path $env:TEMP "ffmpeg-ai-clipper"
        Download "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" $zip
        if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
        Expand-Archive -Path $zip -DestinationPath $tmp -Force
        New-Item -ItemType Directory -Force $bin | Out-Null
        foreach ($exe in "ffmpeg.exe", "ffprobe.exe") {
            $f = Get-ChildItem $tmp -Recurse -Filter $exe | Select-Object -First 1
            Copy-Item $f.FullName (Join-Path $bin $exe) -Force
        }
        Remove-Item $zip, $tmp -Recurse -Force
        Ok "FFmpeg installed into the app folder"
    }

    # ---------------------------------------------------------------- 5. finish
    Step "5/5  Finishing"
    if (-not (Test-Path (Join-Path $App ".env"))) {
        Copy-Item (Join-Path $App ".env.example") (Join-Path $App ".env")
    }
    & $py -c "import fastapi, faster_whisper, cv2, google.genai, googleapiclient, obsws_python; print('    All packages load OK')"
    if ($LASTEXITCODE -ne 0) { throw "A package failed to load (see above)." }
    if (-not $NoShortcut) { try {
        $desktop = [Environment]::GetFolderPath("Desktop")
        $sh = New-Object -ComObject WScript.Shell
        $lnk = $sh.CreateShortcut((Join-Path $desktop "AI Clipper.lnk"))
        $lnk.TargetPath = Join-Path $App "Start AI Clipper.bat"
        $lnk.WorkingDirectory = $App
        $lnk.IconLocation = "$env:SystemRoot\System32\imageres.dll,18"
        $lnk.Save()
        Ok "Desktop shortcut 'AI Clipper' created"
    } catch { Warn "Couldn't create a desktop shortcut (not a problem)." } }

    Write-Host ""
    Write-Host "DONE! AI Clipper is installed." -ForegroundColor Green
    Write-Host "Start it with the 'AI Clipper' icon on your desktop (or 'Start AI Clipper.bat')."
    Write-Host "The first video you process downloads the speech model once (~1.5-3 GB)."
    $code = 0
} catch {
    Write-Host ""
    Write-Host "INSTALL FAILED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Check your internet connection and run 'Install AI Clipper.bat' again."
    Write-Host "If it keeps failing, share the file install.log when you ask for help."
    $code = 1
} finally {
    Stop-Transcript | Out-Null
}
exit $code
