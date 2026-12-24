# jevdive-stt: Windows release build of the JevDive STT sidecar (Handy fork).
#
#   powershell -ExecutionPolicy Bypass -File F:\aaaaaVIBECODING\JevDive\stt\build.ps1
#
# Builds only the headless `jevdive-stt` binary (cargo build --release --locked
# --bin jevdive-stt), then copies target\release\jevdive-stt.exe to
# stt\bin\jevdive-stt.exe and prints its size.
#
# cmake (used by transcribe-cpp-sys to build ggml) comes from the JevDive venv
# at <repo>\.venv\Scripts; ggml's CMakeLists asks for a policy minimum newer
# CMake no longer accepts by default, so CMAKE_POLICY_VERSION_MINIMUM=3.5 is
# exported for the build.

$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path       # ...\JevDive\stt
$repo = Split-Path -Parent $here                              # ...\JevDive
$venvScripts = Join-Path $repo ".venv\Scripts"
$cmake = Join-Path $venvScripts "cmake.exe"

if (Test-Path -LiteralPath $cmake) {
    $env:PATH = "$venvScripts;$env:PATH"
} elseif (-not (Get-Command cmake -ErrorAction SilentlyContinue)) {
    throw "cmake not found at $cmake or on PATH - create the JevDive venv first (see docs/ARCHITECTURE.md)"
}
$env:CMAKE_POLICY_VERSION_MINIMUM = "3.5"
# ggml tunes to the build host by default (GGML_NATIVE=ON): a binary built on a CI
# runner with AVX-512 SIGILLs (0xc000001d) on CPUs without it. Pin the portable floor
# so the sidecar runs on any x86-64 machine.
if (-not $env:TRANSCRIBE_CMAKE_ARGS) {
    $env:TRANSCRIBE_CMAKE_ARGS = "-DGGML_NATIVE=OFF"
}

# cargo lives in %USERPROFILE%\.cargo\bin; make sure it is reachable even when
# this script is run from a shell that did not add it.
if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    $cargoBin = Join-Path $env:USERPROFILE ".cargo\bin"
    if (Test-Path -LiteralPath (Join-Path $cargoBin "cargo.exe")) {
        $env:PATH = "$cargoBin;$env:PATH"
    } else {
        throw "cargo not found on PATH or in $cargoBin"
    }
}

Write-Host "cmake: $(& cmake --version | Select-Object -First 1)"
Write-Host "cargo: $(& cargo --version)"

Push-Location -LiteralPath $here
try {
    & cargo build --release --locked --bin jevdive-stt
    if ($LASTEXITCODE -ne 0) {
        throw "cargo build --release --locked --bin jevdive-stt failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

$built = Join-Path $here "target\release\jevdive-stt.exe"
if (-not (Test-Path -LiteralPath $built)) {
    throw "build finished but $built is missing"
}

$outDir = Join-Path $here "bin"
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$out = Join-Path $outDir "jevdive-stt.exe"
Copy-Item -Force -LiteralPath $built -Destination $out

$size = (Get-Item -LiteralPath $out).Length
Write-Host ("jevdive-stt.exe: {0:N0} bytes ({1:N1} MB) -> {2}" -f $size, ($size / 1MB), $out)
