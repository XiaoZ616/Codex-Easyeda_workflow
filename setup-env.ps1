#Requires -Version 5.1
<#
.SYNOPSIS
    Install or check the editable source environment for Windows.
.EXAMPLE
    .\setup-env.ps1 -Python 'D:\Python311\python.exe'
.EXAMPLE
    .\setup-env.ps1 -CheckOnly
#>
[CmdletBinding()]
param(
    [string]$Python = 'python.exe',
    [switch]$CheckOnly
)

$ErrorActionPreference = 'Stop'
$venv = Join-Path $PSScriptRoot '.venv'
$interpreter = Join-Path $venv 'Scripts\python.exe'
$repair = 'Move the old .venv aside and run setup-env.ps1 with -Python pointing to Python 3.11 or newer.'

if (-not (Test-Path -LiteralPath $venv)) {
    if ($CheckOnly) {
        throw 'Missing .venv. Run setup-env.ps1 to install the source environment.'
    }
    $launcher = Get-Command -Name $Python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $launcher) {
        throw 'Python was not found. Specify -Python with the full path to python.exe.'
    }
    & $launcher.Source -I -B -c 'import sys; sys.exit(sys.version_info < (3, 11))'
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 or newer is required.' }
    & $launcher.Source -I -B -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "Virtual environment creation failed. $repair" }
}

$venvConfig = Join-Path $venv 'pyvenv.cfg'
if (-not (Test-Path -LiteralPath $venvConfig -PathType Leaf) -or
    -not (Test-Path -LiteralPath $interpreter -PathType Leaf)) {
    throw "Incomplete virtual environment. $repair"
}

# Windows console entry points contain absolute paths to their original interpreter.
$creation = Get-Content -LiteralPath $venvConfig -Encoding UTF8 | Where-Object { $_ -match '^command\s*=' }
if ($creation -and -not $creation.TrimEnd('"', "'").EndsWith($venv, [StringComparison]::OrdinalIgnoreCase)) {
    throw "The virtual environment was created at another location. $repair"
}
& $interpreter -I -B -c @'
import sys
from pathlib import Path
if sys.version_info < (3, 11) or sys.prefix == sys.base_prefix or not Path(sys.prefix).samefile(sys.argv[1]):
    sys.exit(1)
'@ $venv
if ($LASTEXITCODE -ne 0) { throw "Unusable virtual environment. $repair" }

if (-not $CheckOnly) {
    # setuptools treats braces in some Windows sandbox temp paths as variables.
    $previousTemp = $env:TMPDIR
    try {
        $env:TMPDIR = $venv
        & $interpreter -I -B -m pip --disable-pip-version-check --no-input install -q -e $PSScriptRoot
        if ($LASTEXITCODE -ne 0) { throw 'Editable installation failed. Check package index access and retry.' }
    } finally {
        $env:TMPDIR = $previousTemp
    }
}
& $interpreter -I -B -m pip --disable-pip-version-check check
if ($LASTEXITCODE -ne 0) { throw 'Dependency verification failed. Run setup-env.ps1 to repair the environment.' }

& $interpreter -I -B -c @'
import importlib.metadata as metadata
import re
import sys
from pathlib import Path
import tomllib

import eda_workflow.mcp_server as server
import eda_workflow.excel_report

root = Path(sys.argv[1])
package = root / 'src' / 'eda_workflow'
if not Path(server.__file__).parent.samefile(package):
    sys.exit('The imported workflow does not belong to this project.')
for name in ('collect_page.js', 'read_probe.js'):
    if not (package / name).is_file() or not (package / name).stat().st_size:
        sys.exit('Missing EDA resource: ' + name)
project = tomllib.loads((root / 'pyproject.toml').read_text(encoding='utf-8'))['project']
installed = metadata.distribution(project['name'])
dependencies = {re.split(r'[<>=!~; ]', item)[0] for item in installed.requires or []}
for requirement in project['dependencies']:
    name = re.split(r'[<>=!~; ]', requirement)[0]
    if name not in dependencies:
        sys.exit('Stale package metadata for ' + name)
    print(name, metadata.version(name))
commands = {entry.name: entry.value for entry in installed.entry_points if entry.group == 'console_scripts'}
if installed.version != project['version'] or commands != project.get('scripts', {}):
    sys.exit('Stale package version or entry points.')
'@ $PSScriptRoot
if ($LASTEXITCODE -ne 0) { throw 'Source environment verification failed. Run setup-env.ps1 to refresh it.' }
Write-Output "Verified source environment: $interpreter"
