param([Parameter(ValueFromRemainingArguments=$true)][string[]]$Arguments)
$script = Join-Path $PSScriptRoot 'alyx_release.py'
& python $script @Arguments
exit $LASTEXITCODE
