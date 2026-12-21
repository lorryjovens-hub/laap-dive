param()

$ErrorActionPreference = 'Stop'
$src = @'
using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;

public static class DeepDiveForegroundInfo
{
    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int maxCount);

    [DllImport("user32.dll")]
    private static extern int GetWindowTextLength(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);

    public static string Read()
    {
        try
        {
            IntPtr hwnd = GetForegroundWindow();
            if (hwnd == IntPtr.Zero) return "";
            int length = GetWindowTextLength(hwnd);
            var title = new StringBuilder(length + 1);
            GetWindowText(hwnd, title, title.Capacity);
            uint pid;
            GetWindowThreadProcessId(hwnd, out pid);
            string process = "";
            try { process = Process.GetProcessById((int)pid).ProcessName; } catch { }
            string cleanTitle = title.ToString().Replace("\t", " ").Replace("\r", " ").Replace("\n", " ");
            return pid.ToString() + "\t" + process + "\t" + hwnd.ToInt64().ToString() + "\t" + cleanTitle;
        }
        catch { return ""; }
    }
}
'@

if (-not ('DeepDiveForegroundInfo' -as [type])) {
    Add-Type -TypeDefinition $src
}

try {
    $raw = [string][DeepDiveForegroundInfo]::Read()
    if ([string]::IsNullOrWhiteSpace($raw)) {
        Write-Output '{}'
    } else {
        $parts = $raw -split "`t", 4
        if ($parts.Count -ge 4) {
            @{
                title = $parts[3]
                process = $parts[1]
                pid = [int]$parts[0]
                hwnd = $parts[2]
            } | ConvertTo-Json -Compress
        } else {
            Write-Output '{}'
        }
    }
} catch {
    Write-Output '{}'
}
