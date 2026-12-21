param([string]$Root = $PSScriptRoot)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

$wheel = Join-Path $Root 'wheel.ps1'
$quick = Join-Path $Root 'quick-actions.ps1'

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $id = $null
    try {
        $req = $line | ConvertFrom-Json
        $id = $req.id
        if ($req.kind -eq 'wheel') {
            & $wheel -Direction ([string]$req.direction) -Notches ([int]$req.notches)
        } else {
            $target = 'auto'
            if ($req.PSObject.Properties.Name -contains 'target') { $target = [string]$req.target }
            & $quick -Action ([string]$req.action) -Count ([int]$req.count) -Target $target
        }
        $response = @{ id = $id; ok = $true } | ConvertTo-Json -Compress
    } catch {
        $response = @{ id = $id; ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
    }
    [Console]::Out.WriteLine($response)
    [Console]::Out.Flush()
}
