# Run with a Windows Python environment containing Tk, requirements.txt and PyInstaller 6.
# Example: .\build_release.ps1 -BuildRoot C:\build\b142 -OutputDir C:\release
[CmdletBinding()]
param(
    [string]$BuildRoot = (Join-Path ([IO.Path]::GetTempPath()) 'KPOWER_B142_V09_build'),
    [string]$OutputDir = (Join-Path $PSScriptRoot 'dist'),
    [string]$PythonExe = 'python'
)
$ErrorActionPreference = 'Stop'
$name = 'KPOWER_B142_V09'
$python = (Get-Command -Name $PythonExe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$BuildRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($BuildRoot)
$OutputDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDir)
$temp = Join-Path $BuildRoot 'tmp'
$cache = Join-Path $BuildRoot 'cache'
$work = Join-Path $BuildRoot 'build'
$spec = Join-Path $BuildRoot 'spec'
$icon = Join-Path $BuildRoot 'KPOWER_B142_V09.ico'
$exe = Join-Path $OutputDir "$name.exe"
foreach ($dir in @($temp, $cache, $work, $spec, $OutputDir)) {
    [void][IO.Directory]::CreateDirectory($dir)
}
foreach ($file in @('app.py', 'core.py', 'listening.py', 'report.py', 'port_status.py', 'kpcd_core_library.py', 'thresholds.json', 'kpower_logo.png')) {
    if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $file) -PathType Leaf)) {
        throw "Missing project file: $file"
    }
}

# Keep build products out of the source tree and restore the caller's environment.
$envChanges = @{
    PYINSTALLER_CONFIG_DIR = $cache
    PYTHONDONTWRITEBYTECODE = '1'
    TEMP = $temp
    TMP = $temp
    TMPDIR = $temp
}
$previous = @{}
Push-Location -LiteralPath $BuildRoot
try {
    foreach ($key in $envChanges.Keys) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, $envChanges[$key], 'Process')
    }
    # Draw a simple K mark at multiple icon sizes without modifying the logo.
    $prepare = @'
import sys
import tkinter, serial, openpyxl, PyInstaller
from PIL import Image, ImageDraw, ImageTk
if sys.platform != 'win32' or int(PyInstaller.__version__.split('.')[0]) < 6:
    raise SystemExit('Use PyInstaller 6 or newer on Windows.')
icon = Image.new('RGBA', (256, 256))
draw = ImageDraw.Draw(icon)
draw.rounded_rectangle((0, 0, 255, 255), radius=48, fill='#FF7900')
draw.polygon([(54,46),(96,46),(96,114),(157,46),(208,46),(139,122),
              (211,210),(158,210),(110,150),(96,166),(96,210),(54,210)], fill='white')
icon.save(sys.argv[1], sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
'@
    & $python -B -c $prepare $icon
    if ($LASTEXITCODE -ne 0) {
        throw 'Check Python/Tk, install the packages in requirements.txt and install PyInstaller 6.'
    }
    $options = @(
        '--onefile', '--windowed', '--noupx', '--noconfirm',
        '--name', $name, '--icon', $icon,
        '--workpath', $work, '--specpath', $spec, '--distpath', $OutputDir,
        '--paths', $PSScriptRoot,
        '--add-data', "$(Join-Path $PSScriptRoot 'thresholds.json');.",
        '--add-data', "$(Join-Path $PSScriptRoot 'kpower_logo.png');.",
        '--hidden-import', 'serial.tools.list_ports_windows',
        '--hidden-import', 'PIL._imagingtk'
    )
    # Only the two explicit resources above belong in the release.
    foreach ($module in @('numpy', 'scipy', 'pandas', 'matplotlib', 'IPython', 'pytest',
                          'test', 'PIL.ImageQt', 'PyQt5', 'PyQt6', 'PySide2', 'PySide6')) {
        $options += @('--exclude-module', $module)
    }
    $options += (Join-Path $PSScriptRoot 'app.py')
    & $python -B -m PyInstaller @options
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $exe -PathType Leaf)) {
        throw "PyInstaller build failed (exit $LASTEXITCODE)."
    }
    # Inspect the embedded archive without starting the device application.
    $verify = @'
import sys
from pathlib import Path
from PyInstaller.archive.readers import CArchiveReader
archive = CArchiveReader(sys.argv[1])
modules = set(archive.open_embedded_archive('PYZ.pyz').toc)
required = {'core', 'listening', 'report', 'port_status', 'kpcd_core_library', 'tkinter', 'serial',
            'serial.tools.list_ports_windows', 'openpyxl', 'et_xmlfile', 'PIL.ImageTk'}
if required - modules:
    raise SystemExit('Missing modules: ' + str(sorted(required - modules)))
for name in ('thresholds.json', 'kpower_logo.png'):
    if archive.extract(name) != (Path(sys.argv[2]) / name).read_bytes():
        raise SystemExit('Resource differs from source: ' + name)
for name in set(archive.toc) | modules:
    if name.startswith(('test_', 'pytest', 'numpy', 'pandas', 'scipy', 'matplotlib')) or name.lower().endswith(('.xlsx', '.csv', '.log', '.lock', '.tmp')):
        raise SystemExit('Unexpected archive entry: ' + name)
print('Archive verified. Embedded resources match the project files.')
'@
    & $python -B -c $verify $exe $PSScriptRoot
    if ($LASTEXITCODE -ne 0) { throw 'Release archive verification failed.' }
    Get-Item -LiteralPath $exe | Select-Object FullName, Length, LastWriteTime
}
finally {
    foreach ($key in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($key, $previous[$key], 'Process')
    }
    Pop-Location
}
