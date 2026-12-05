# Runs this branch's API beside the live stack, on port 8020, with the DJ on.
# Tuning in on it spends on the Claude and ElevenLabs keys. Ctrl+C stops it.
# It shares the live database (no new migrations here) and has its own var/stream folder.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:LIQUIDSOAP_PATH = 'D:/liquidsoap/liquidsoap-spike.exe'
$env:STREAM_ENABLED = 'true'
$env:SERVER_PORT = '8020'
# No reserved cores: the live app keeps those for its own listeners.
$env:STREAM_RESERVED_CORES = '0'
$env:DJ_VOICE_TRACKS = 'true'
$env:DJ_PREP = 'true'
# The station liners, copied once so the DJ has something to step in front of.
$liners = 'D:/PythonStuff/RetroStation/var/stream/liners'
if ((Test-Path $liners) -and -not (Test-Path 'var/stream/liners')) {
    New-Item -ItemType Directory -Force 'var/stream' | Out-Null
    Copy-Item -Recurse $liners 'var/stream/liners'
}
uv run python -m backend.run_server
