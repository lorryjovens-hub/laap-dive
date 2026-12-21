param(
    [ValidateSet('up', 'down')][string]$Direction = 'down',
    [ValidateRange(1, 60)][int]$Notches = 15
)

$src = @'
using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

public static class DeepDiveWheel
{
    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left, Top, Right, Bottom; }

    [StructLayout(LayoutKind.Sequential)]
    public struct POINT { public int X, Y; }

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);

    [DllImport("user32.dll")]
    private static extern bool GetCursorPos(out POINT point);

    [DllImport("user32.dll")]
    private static extern bool SetCursorPos(int x, int y);

    [DllImport("user32.dll")]
    private static extern void mouse_event(uint flags, uint dx, uint dy, int data, UIntPtr extraInfo);

    [DllImport("user32.dll")]
    private static extern bool EnumWindows(EnumWindowsProc callback, IntPtr param);
    [DllImport("user32.dll")]
    private static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")]
    private static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")]
    private static extern bool BringWindowToTop(IntPtr hWnd);
    [DllImport("user32.dll")]
    private static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool attach);
    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int maxCount);
    [DllImport("user32.dll")]
    private static extern int GetWindowTextLength(IntPtr hWnd);

    private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr param);

    private static string Title(IntPtr hWnd)
    {
        int length = GetWindowTextLength(hWnd);
        if (length <= 0) return "";
        var text = new StringBuilder(length + 1);
        GetWindowText(hWnd, text, text.Capacity);
        return text.ToString();
    }

    private static bool IsOwnWindow(IntPtr hWnd)
    {
        string title = Title(hWnd);
        if (title.StartsWith("DeepDive", StringComparison.OrdinalIgnoreCase)) return true;
        try
        {
            uint pid;
            GetWindowThreadProcessId(hWnd, out pid);
            string path = Process.GetProcessById((int)pid).MainModule.FileName;
            string floatingExe = Environment.GetEnvironmentVariable("DEEPDIVE_FLOATING_EXE");
            return !String.IsNullOrEmpty(floatingExe) &&
                   String.Equals(path, floatingExe, StringComparison.OrdinalIgnoreCase);
        }
        catch { return false; }
    }

    private static bool IsIgnoredOverlay(string title)
    {
        return title.StartsWith("Cua.AgentCursorOverlay", StringComparison.OrdinalIgnoreCase) ||
               title.StartsWith("DSH window", StringComparison.OrdinalIgnoreCase) ||
               title == "NVIDIA GeForce Overlay" || title == "Windows \u8f93\u5165\u4f53\u9a8c" || title == "Program Manager";
    }

    private static IntPtr ResolveTargetWindow()
    {
        IntPtr foreground = GetForegroundWindow();
        if (foreground != IntPtr.Zero && !IsOwnWindow(foreground)) return foreground;
        IntPtr found = IntPtr.Zero;
        EnumWindows(delegate(IntPtr hWnd, IntPtr param)
        {
            if (!IsWindowVisible(hWnd) || IsIconic(hWnd)) return true;
            string title = Title(hWnd);
            if (string.IsNullOrWhiteSpace(title) || IsOwnWindow(hWnd) || IsIgnoredOverlay(title)) return true;
            found = hWnd;
            return false;
        }, IntPtr.Zero);
        return found;
    }

    private static void ForceForeground(IntPtr hWnd)
    {
        if (hWnd == GetForegroundWindow()) return;
        uint foregroundPid;
        uint foregroundThread = GetWindowThreadProcessId(GetForegroundWindow(), out foregroundPid);
        uint currentThread = GetCurrentThreadId();
        bool attached = AttachThreadInput(currentThread, foregroundThread, true);
        try
        {
            BringWindowToTop(hWnd);
            SetForegroundWindow(hWnd);
            Thread.Sleep(90);
        }
        finally
        {
            if (attached) AttachThreadInput(currentThread, foregroundThread, false);
        }
    }

    public static void Scroll(int direction, int notches)
    {
        IntPtr hwnd = ResolveTargetWindow();
        if (hwnd == IntPtr.Zero) throw new InvalidOperationException("No foreground window");
        ForceForeground(hwnd);
        if (GetForegroundWindow() != hwnd) throw new InvalidOperationException("Target lost foreground");
        RECT rect;
        if (!GetWindowRect(hwnd, out rect)) throw new InvalidOperationException("Cannot read foreground window rect");
        POINT old;
        bool haveOld = GetCursorPos(out old);
        int x = rect.Left + (rect.Right - rect.Left) / 2;
        int y = rect.Top + (rect.Bottom - rect.Top) / 2;
        SetCursorPos(x, y);
        Thread.Sleep(15);
        try
        {
            for (int i = 0; i < notches; i++)
            {
                mouse_event(0x0800, 0, 0, direction * 120, UIntPtr.Zero);
                Thread.Sleep(12);
            }
            Thread.Sleep(40);
        }
        finally
        {
            POINT now;
            if (haveOld && GetCursorPos(out now) && now.X == x && now.Y == y) SetCursorPos(old.X, old.Y);
        }
    }
}
'@

if (-not ('DeepDiveWheel' -as [type])) { Add-Type -TypeDefinition $src }
$wheelDirection = if ($Direction -eq 'up') { 1 } else { -1 }
[DeepDiveWheel]::Scroll($wheelDirection, $Notches)
