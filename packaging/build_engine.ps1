# Build the engine the desktop app runs: dist\jevdive-engine\jevdive-engine.exe.
#   powershell -ExecutionPolicy Bypass -File packaging\build_engine.ps1
#
# A one-folder build, not --onefile, with no UPX: plain files on disk, with
# version information, are what antivirus scanners expect from a normal program.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

# The engine speaks captions itself (Kokoro through kokoro-onnx), so the speaking extra is bundled:
# without it an installed app reports "the speaking extra is not installed" and TTS stays dead.
# The typesafe extra is bundled for the same reason: without it the frozen engine answers every
# decision with "the TypeSafe SDK is not installed (pip install typesafe_sdk)".
& $python -m pip install -e ".[voice,speak,typesafe]" pyinstaller
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

$version = & $python -c "from jevdive import __version__; print(__version__)"
$parts = ($version -split '\.') + @('0', '0', '0') | Select-Object -First 4
$numbers = $parts -join ', '
New-Item -ItemType Directory -Force "$root\build\engine" | Out-Null
$versionFile = "$root\build\engine\version.txt"
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($numbers), prodvers=($numbers), mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'JevDive contributors'),
      StringStruct('FileDescription', 'JevDive engine'),
      StringStruct('FileVersion', '$version'),
      StringStruct('InternalName', 'jevdive-engine'),
      StringStruct('LegalCopyright', 'JevDive contributors, MIT licence'),
      StringStruct('OriginalFilename', 'jevdive-engine.exe'),
      StringStruct('ProductName', 'JevDive'),
      StringStruct('ProductVersion', '$version')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@ | Set-Content -Encoding utf8 $versionFile

# Generate the UI Automation bindings now, so the build carries them and the app never writes them.
& $python -c "from comtypes.client import GetModule; GetModule('UIAutomationCore.dll')"
& $python -m PyInstaller --noconfirm --clean --console --noupx `
  --name jevdive-engine `
  --distpath "$root\dist" `
  --workpath "$root\build\engine" `
  --specpath "$root\build\engine" `
  --icon "$root\packaging\jevdive.ico" `
  --version-file $versionFile `
  --collect-submodules pynput `
  --collect-submodules keyring `
  --collect-submodules comtypes `
  --collect-submodules jevdive `
  --collect-data jevdive `
  --collect-all typesafe_sdk `
  --collect-all faster_whisper `
  --collect-all onnx_asr `
  --collect-all ctranslate2 `
  --collect-all onnxruntime `
  --collect-all sounddevice `
  --collect-all kokoro_onnx `
  --collect-all phonemizer `
  --collect-all espeakng_loader `
  --collect-data _sounddevice_data `
  --hidden-import pyscreeze --hidden-import pygetwindow --hidden-import pymsgbox --hidden-import pytweening `
  --exclude-module tkinter `
  "$root\packaging\launcher.py"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

# Two files ride beside the engine in resources\jevdive-engine: the STT sidecar, which Setup copies
# into tools\jevdive-stt, and the jevdive wheel this version is built from. JevDive is not on PyPI,
# so the wheel is how an installed copy creates its venv without the network for the engine itself.
$engine = Join-Path $root "dist\jevdive-engine"
$sidecar = Join-Path $root "stt\bin\jevdive-stt.exe"
if (-not (Test-Path -LiteralPath $sidecar)) {
  throw "stt\bin\jevdive-stt.exe is missing - build the sidecar first: stt\build.ps1"
}
Copy-Item -Force -LiteralPath $sidecar -Destination (Join-Path $engine "jevdive-stt.exe")
& $python -m pip wheel --no-deps --wheel-dir $engine $root
if ($LASTEXITCODE -ne 0) { throw "the jevdive wheel failed to build" }

# Everything Setup installs rides beside the engine: the pinned tool archives, the Python interpreter
# archive and the wheelhouse of jevdive[typesafe]. JevDiveSetup.exe is the whole program; only models
# (STT, decision models, Magnitude models) are downloaded later, from inside the app.
& $python "$root\packaging\bundle.py" --engine $engine
if ($LASTEXITCODE -ne 0) { throw "the tools could not be staged beside the engine" }

Write-Host "Engine: dist\jevdive-engine\jevdive-engine.exe"
Write-Host "Sidecar: dist\jevdive-engine\jevdive-stt.exe"
Write-Host "Wheel: dist\jevdive-engine\jevdive-$version-py3-none-any.whl"
Write-Host "Bundle: pinned tool archives, the Python archive and wheels\ beside the engine"
