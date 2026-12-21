param(
    [Parameter(Mandatory = $true)][string]$Query
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class DeepDiveUiaNative {
    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();
}
'@

try {
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $rb = $root.Current.BoundingRectangle
    $screen = @{ width = [int][math]::Round($rb.Width); height = [int][math]::Round($rb.Height) }
    $q = $Query.Trim().ToLowerInvariant()
    $candidates = @()
    if ($q) {
        $foregroundHandle = [DeepDiveUiaNative]::GetForegroundWindow()
        $foreground = $null
        if ($foregroundHandle -ne [IntPtr]::Zero) {
            try { $foreground = [System.Windows.Automation.AutomationElement]::FromHandle($foregroundHandle) } catch { }
        }
        $windows = if ($foreground) { @($foreground) } else {
            $root.FindAll(
                [System.Windows.Automation.TreeScope]::Children,
                [System.Windows.Automation.Condition]::TrueCondition
            )
        }
        foreach ($window in $windows) {
            try {
                if ($window.Current.IsOffscreen) { continue }
                $all = $window.FindAll(
                    [System.Windows.Automation.TreeScope]::Descendants,
                    [System.Windows.Automation.Condition]::TrueCondition
                )
            } catch { continue }
            for ($i = 0; $i -lt $all.Count; $i++) {
                try {
                    $element = $all.Item($i)
                    if ($element.Current.IsOffscreen) { continue }
                    $name = ([string]$element.Current.Name).Trim()
                    $help = ([string]$element.Current.HelpText).Trim()
                    $nl = $name.ToLowerInvariant()
                    $hl = $help.ToLowerInvariant()
                    if (-not ($nl.Contains($q) -or $hl.Contains($q))) { continue }
                    $rect = $element.Current.BoundingRectangle
                    if ($rect.IsEmpty -or [double]::IsNaN($rect.Width) -or [double]::IsNaN($rect.Height)) { continue }
                    if ($rect.Width -lt 4 -or $rect.Height -lt 4) { continue }
                    if ($rect.Width -gt $rb.Width * 0.8 -and $rect.Height -gt $rb.Height * 0.8) { continue }
                    $label = if ($hl.Contains($q) -and ($help.Length -le $name.Length -or -not $nl.Contains($q))) { $help } else { $name }
                    if (-not $label -or $label.Length -gt 160) { continue }
                    $label = $label.Replace("`r", ' ').Replace("`n", ' ')
                    $patterns = @($element.GetSupportedPatterns() | ForEach-Object { [string]$_.ProgrammaticName })
                    $actionable = $false
                    foreach ($patternName in $patterns) {
                        if ($patternName -match 'Invoke|Toggle|SelectionItem|ExpandCollapse') { $actionable = $true; break }
                    }
                    if (-not $actionable) { continue }
                    $type = [string]$element.Current.ControlType.ProgrammaticName
                    $typeScore = 7
                    if ($type -eq 'ControlType.Button') { $typeScore = 0 }
                    elseif ($type -eq 'ControlType.Hyperlink') { $typeScore = 1 }
                    elseif ($type -eq 'ControlType.MenuItem') { $typeScore = 2 }
                    elseif ($type -eq 'ControlType.ListItem') { $typeScore = 3 }
                    elseif ($type -eq 'ControlType.TabItem') { $typeScore = 4 }
                    elseif ($type -eq 'ControlType.Group') { $typeScore = 5 }
                    elseif ($type -eq 'ControlType.Edit') { $typeScore = 6 }
                    $ll = $label.ToLowerInvariant()
                    $matchScore = if ($ll -eq $q) { 0 } elseif ($ll.StartsWith($q)) { 1 } else { 2 }
                    $score = 100 - $typeScore * 10 - $matchScore * 2 - [math]::Min(10, [int]($ll.Length / 5))
                    $x = [math]::Round($rect.X, 1)
                    $y = [math]::Round($rect.Y, 1)
                    $w = [math]::Round($rect.Width, 1)
                    $h = [math]::Round($rect.Height, 1)
                    $candidates += [pscustomobject]@{
                        text = $label
                        score = $score
                        box = @(@($x, $y), @(($x + $w), $y), @(($x + $w), ($y + $h)), @($x, ($y + $h)))
                        center = @([math]::Round($x + $w / 2, 1), [math]::Round($y + $h / 2, 1))
                    }
                } catch { }
            }
        }
    }
    $items = @($candidates |
        Sort-Object -Property @{ Expression = { $_.score }; Descending = $true }, @{ Expression = { $_.text.Length }; Ascending = $true } |
        Select-Object -First 1)
    [pscustomobject]@{ ok = $true; query = $Query; screen = $screen; items = $items } |
        ConvertTo-Json -Depth 8 -Compress
} catch {
    [pscustomobject]@{ ok = $false; error = [string]$_.Exception.Message; screen = $null; items = @() } |
        ConvertTo-Json -Depth 5 -Compress
}
