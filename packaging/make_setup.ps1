# Build the one-file installer: stub.exe + payload zip appended.
#
# Run after `npm run make` in desktop\ (the forge postMake hook calls this on Windows, and a
# release can call it by hand): it wraps the Squirrel payload Squirrel itself produced -
# Update.exe (the package's lib/net45/squirrel.exe, the real updater), the -full.nupkg,
# RELEASES and the setup icon - in packaging/setup/Program.cs compiled as a 64-bit exe, and replaces the
# JevDiveSetup.exe that Squirrel made. Squirrel's own Setup.exe embeds its payload with
# WriteZipToSetup.exe, a 32-bit helper that fails silently above about a gigabyte.
param(
  [string]$Engine = '',
  [switch]$KeepStaging
)
$ErrorActionPreference = 'Stop'

$repo = Split-Path -Parent $PSScriptRoot                       # packaging\ -> repo root
$squirrel = Join-Path $repo 'desktop\out\make\squirrel.windows\x64'
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'

$nupkg = @(Get-ChildItem $squirrel -Filter '*-full.nupkg' -ErrorAction SilentlyContinue)
if ($nupkg.Count -ne 1) { throw "expected one -full.nupkg in $squirrel, found $($nupkg.Count)" }
if (-not (Test-Path (Join-Path $squirrel 'RELEASES'))) { throw "no RELEASES in $squirrel" }
if (-not (Test-Path $csc)) { throw "no 64-bit C# compiler at $csc" }

$staging = Join-Path $env:TEMP ('jevsetup-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $staging | Out-Null
try {
  # What Squirrel's embedded zip used to hold. Update.exe is the real updater Squirrel's own
  # Setup carries (lib/net45/squirrel.exe in the package); electron-winstaller's vendor
  # Squirrel.exe is only the relocator and does nothing with --install.
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  Copy-Item $nupkg[0].FullName (Join-Path $staging $nupkg[0].Name)
  $package = [System.IO.Compression.ZipFile]::OpenRead($nupkg[0].FullName)
  try {
    $updater = $package.GetEntry('lib/net45/squirrel.exe')
    if (-not $updater) { throw "$($nupkg[0].Name) has no lib/net45/squirrel.exe" }
    [System.IO.Compression.ZipFileExtensions]::ExtractToFile($updater, (Join-Path $staging 'Update.exe'), $true)
  } finally { $package.Dispose() }
  Copy-Item (Join-Path $squirrel 'RELEASES') (Join-Path $staging 'RELEASES')
  Copy-Item (Join-Path $repo 'packaging\jevdive.ico') (Join-Path $staging 'setupIcon.ico')

  Write-Host "Compiling the 64-bit setup stub"
  $stub = Join-Path $env:TEMP ('jevstub-' + [guid]::NewGuid().ToString('N') + '.exe')
  $source = Join-Path $repo 'packaging\setup\Program.cs'
  $icon = Join-Path $repo 'packaging\jevdive.ico'
  & $csc /nologo /target:winexe /platform:x64 /optimize+ "/win32icon:$icon" `
    /r:System.Windows.Forms.dll /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll `
    "/out:$stub" $source
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path $stub)) { throw "csc failed ($LASTEXITCODE)" }

  Write-Host "Packing the payload ($([math]::Round($nupkg[0].Length / 1MB)) MB nupkg, stored not compressed)"
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  $zip = Join-Path $env:TEMP ('jevpayload-' + [guid]::NewGuid().ToString('N') + '.zip')
  [System.IO.Compression.ZipFile]::CreateFromDirectory($staging, $zip, [System.IO.Compression.CompressionLevel]::NoCompression, $false)
  try {
    $setup = Join-Path $squirrel 'JevDiveSetup.exe'
    $out = [System.IO.File]::Create($setup)
    try {
      $stubBytes = [System.IO.File]::ReadAllBytes($stub)
      $out.Write($stubBytes, 0, $stubBytes.Length)
      $input = [System.IO.File]::OpenRead($zip)
      try {
        $buffer = New-Object byte[] (8MB)
        while (($n = $input.Read($buffer, 0, $buffer.Length)) -gt 0) { $out.Write($buffer, 0, $n) }
      } finally { $input.Dispose() }
    } finally { $out.Dispose() }
    Write-Host ("JevDiveSetup.exe: {0} MB (stub {1} KB + payload {2} MB)" -f `
      [math]::Round((Get-Item $setup).Length / 1MB), [math]::Round($stubBytes.Length / 1KB), [math]::Round((Get-Item $zip).Length / 1MB))
  } finally {
    Remove-Item $zip -Force -ErrorAction SilentlyContinue
  }
} finally {
  if (-not $KeepStaging) { Remove-Item $staging -Recurse -Force -ErrorAction SilentlyContinue }
}
