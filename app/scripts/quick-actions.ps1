param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('volumeup', 'volumedown', 'mute', 'muteon', 'muteoff', 'minimize', 'maximize', 'restore', 'nexttab', 'previoustab', 'newtab', 'refresh', 'back', 'forward', 'zoomin', 'zoomout', 'zoomreset', 'fullscreen', 'mediaplay', 'mediapause', 'prewarm')]
    [string]$Action,
    [ValidateRange(1, 20)][int]$Count = 1,
    [ValidateSet('auto', 'video', 'music')][string]$Target = 'auto'
)

$src = @'
using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
internal class MMDeviceEnumerator { }

[ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
internal interface IMMDeviceEnumerator
{
    [PreserveSig] int EnumAudioEndpoints(int dataFlow, int stateMask, out IntPtr devices);
    [PreserveSig] int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice device);
    [PreserveSig] int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string id, out IMMDevice device);
    [PreserveSig] int RegisterEndpointNotificationCallback(IntPtr client);
    [PreserveSig] int UnregisterEndpointNotificationCallback(IntPtr client);
}

[ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
internal interface IMMDevice
{
    [PreserveSig] int Activate(ref Guid iid, uint clsCtx, IntPtr activationParams, [MarshalAs(UnmanagedType.IUnknown)] out object instance);
    [PreserveSig] int OpenPropertyStore(int access, out IntPtr properties);
    [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
    [PreserveSig] int GetState(out uint state);
}

[ComImport, Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
internal interface IAudioEndpointVolume
{
    [PreserveSig] int RegisterControlChangeNotify(IntPtr notify);
    [PreserveSig] int UnregisterControlChangeNotify(IntPtr notify);
    [PreserveSig] int GetChannelCount(out uint count);
    [PreserveSig] int SetMasterVolumeLevel(float level, ref Guid context);
    [PreserveSig] int SetMasterVolumeLevelScalar(float level, ref Guid context);
    [PreserveSig] int GetMasterVolumeLevel(out float level);
    [PreserveSig] int GetMasterVolumeLevelScalar(out float level);
    [PreserveSig] int SetChannelVolumeLevel(uint channel, float level, ref Guid context);
    [PreserveSig] int SetChannelVolumeLevelScalar(uint channel, float level, ref Guid context);
    [PreserveSig] int GetChannelVolumeLevel(uint channel, out float level);
    [PreserveSig] int GetChannelVolumeLevelScalar(uint channel, out float level);
    [PreserveSig] int SetMute([MarshalAs(UnmanagedType.Bool)] bool mute, ref Guid context);
    [PreserveSig] int GetMute([MarshalAs(UnmanagedType.Bool)] out bool mute);
    [PreserveSig] int GetVolumeStepInfo(out uint step, out uint stepCount);
    [PreserveSig] int VolumeStepUp(ref Guid context);
    [PreserveSig] int VolumeStepDown(ref Guid context);
    [PreserveSig] int QueryHardwareSupport(out uint mask);
    [PreserveSig] int GetVolumeRange(out float min, out float max, out float increment);
}

public static class DeepDiveQuickAction
{
    [DllImport("user32.dll")]
    private static extern void keybd_event(byte virtualKey, byte scanCode, uint flags, UIntPtr extraInfo);
    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")]
    private static extern bool ShowWindow(IntPtr hWnd, int command);
    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")]
    private static extern bool BringWindowToTop(IntPtr hWnd);
    [DllImport("user32.dll")]
    private static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool attach);
    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")]
    private static extern bool EnumWindows(EnumWindowsProc callback, IntPtr param);
    [DllImport("user32.dll")]
    private static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")]
    private static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int maxCount);
    [DllImport("user32.dll")]
    private static extern int GetWindowTextLength(IntPtr hWnd);

    private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr param);

    private static string TitleOf(IntPtr hWnd)
    {
        int length = GetWindowTextLength(hWnd);
        if (length <= 0) return "";
        var text = new StringBuilder(length + 1);
        GetWindowText(hWnd, text, text.Capacity);
        return text.ToString();
    }

    private static bool IsOwnWindow(IntPtr hWnd)
    {
        string title = TitleOf(hWnd);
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
            string title = TitleOf(hWnd);
            if (string.IsNullOrWhiteSpace(title) || IsOwnWindow(hWnd) || IsIgnoredOverlay(title)) return true;
            found = hWnd;
            return false;
        }, IntPtr.Zero);
        return found;
    }

    private static bool ForceForeground(IntPtr hWnd)
    {
        if (hWnd == IntPtr.Zero) return false;
        if (hWnd == GetForegroundWindow()) return true;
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
        return GetForegroundWindow() == hWnd;
    }

    public static bool ActivateTarget()
    {
        return ForceForeground(ResolveTargetWindow());
    }

    private static void Key(byte vk)
    {
        keybd_event(vk, 0, 0, UIntPtr.Zero);
        Thread.Sleep(22);
        keybd_event(vk, 0, 2, UIntPtr.Zero);
        Thread.Sleep(32);
    }

    private static void Combo(byte modifier, byte key)
    {
        keybd_event(modifier, 0, 0, UIntPtr.Zero);
        Thread.Sleep(18);
        Key(key);
        keybd_event(modifier, 0, 2, UIntPtr.Zero);
        Thread.Sleep(25);
    }

    private static void Combo2(byte first, byte second, byte key)
    {
        keybd_event(first, 0, 0, UIntPtr.Zero);
        keybd_event(second, 0, 0, UIntPtr.Zero);
        Thread.Sleep(18);
        Key(key);
        keybd_event(second, 0, 2, UIntPtr.Zero);
        keybd_event(first, 0, 2, UIntPtr.Zero);
        Thread.Sleep(25);
    }

    public static void Volume(int direction, int count)
    {
        byte key = (byte)(direction > 0 ? 0xAF : 0xAE);
        for (int i = 0; i < count; i++) Key(key);
    }

    public static void Mute() { Key(0xAD); }

    private static IAudioEndpointVolume CurrentPlaybackVolume()
    {
        var enumerator = (IMMDeviceEnumerator)(new MMDeviceEnumerator());
        IMMDevice device;
        int hr = enumerator.GetDefaultAudioEndpoint(0, 1, out device);
        if (hr != 0) throw new COMException("GetDefaultAudioEndpoint failed", hr);
        Guid iid = typeof(IAudioEndpointVolume).GUID;
        object instance;
        hr = device.Activate(ref iid, 23, IntPtr.Zero, out instance);
        if (hr != 0) throw new COMException("Activate audio endpoint failed", hr);
        return (IAudioEndpointVolume)instance;
    }

    public static bool IsAudioMuted()
    {
        IAudioEndpointVolume volume = CurrentPlaybackVolume();
        bool muted;
        int hr = volume.GetMute(out muted);
        if (hr != 0) throw new COMException("GetMute failed", hr);
        return muted;
    }

    public static void SetAudioMuted(bool desired)
    {
        IAudioEndpointVolume volume = CurrentPlaybackVolume();
        bool current;
        int hr = volume.GetMute(out current);
        if (hr != 0) throw new COMException("GetMute failed", hr);
        if (current == desired) return;
        Guid context = Guid.Empty;
        hr = volume.SetMute(desired, ref context);
        if (hr != 0) throw new COMException("SetMute failed", hr);
        Thread.Sleep(80);
        bool verified;
        hr = volume.GetMute(out verified);
        if (hr != 0 || verified != desired) throw new InvalidOperationException("Mute state did not change");
    }

    public static bool Window(int command)
    {
        IntPtr hwnd = ResolveTargetWindow();
        return hwnd != IntPtr.Zero && ShowWindow(hwnd, command);
    }

    public static void NextTab() { Combo(0x11, 0x09); }
    public static void PreviousTab() { Combo2(0x11, 0x10, 0x09); }
    public static void NewTab() { Combo(0x11, 0x54); }
    public static void Refresh() { Key(0x74); }
    public static void Back() { Combo(0x12, 0x25); }
    public static void Forward() { Combo(0x12, 0x27); }
    public static void ZoomIn() { Combo(0x11, 0xBB); }
    public static void ZoomOut() { Combo(0x11, 0xBD); }
    public static void ZoomReset() { Combo(0x11, 0x30); }
    public static void FullScreen() { Key(0x7A); }
}
'@

if (-not ('DeepDiveQuickAction' -as [type])) { Add-Type -TypeDefinition $src }
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
$deepDiveMediaAsTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-DeepDiveWinRt($Operation, $ResultType) {
    $task = $deepDiveMediaAsTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    $task.Wait(-1) | Out-Null
    return $task.Result
}
function Invoke-DeepDiveMedia([string]$Mode, [string]$Target = 'auto') {
    $managerType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]
    $manager = Wait-DeepDiveWinRt ($managerType::RequestAsync()) $managerType
    $sessions = @($manager.GetSessions())
    $wantsPlaying = $Mode -eq 'mediaplay'
    $browsers = @($sessions | Where-Object { $_.SourceAppUserModelId -match '^(?i:chrome|msedge|firefox|brave|opera)$' })
    $music = @($sessions | Where-Object { $_.SourceAppUserModelId -match '^(?i:qqmusic|cloudmusic|spotify|kugou|kuwo|foobar|music)' })
    $pool = $browsers
    if ($Target -eq 'music') { $pool = $music }
    elseif ($Target -ne 'video' -and $browsers.Count -eq 0) { $pool = $sessions }
    if (($Target -eq 'video' -or $Target -eq 'music') -and $pool.Count -eq 0) { throw "No $Target media session" }
    $target = $null
    if ($pool.Count -gt 0) {
        $target = $pool | Where-Object {
            $playing = [string]$_.GetPlaybackInfo().PlaybackStatus -eq 'Playing'
            if ($wantsPlaying) { -not $playing } else { $playing }
        } | Select-Object -First 1
        if ($null -eq $target) {
            if ($Target -eq 'auto' -and $browsers.Count -eq 0) { throw 'No controllable media session' }
            return
        }
    } else {
        throw 'No controllable media session'
    }
    if ($wantsPlaying) { $ok = Wait-DeepDiveWinRt ($target.TryPlayAsync()) ([bool]) }
    else { $ok = Wait-DeepDiveWinRt ($target.TryPauseAsync()) ([bool]) }
    if (-not $ok) { throw "Media session rejected $Mode" }
    $expected = if ($wantsPlaying) { 'Playing' } else { 'Paused' }
    $verified = $false
    for ($i = 0; $i -lt 15; $i++) {
        if ([string]$target.GetPlaybackInfo().PlaybackStatus -eq $expected) { $verified = $true; break }
        Start-Sleep -Milliseconds 100
    }
    if (-not $verified) { throw "Media session did not reach $expected" }
}
if ($Action -in @('nexttab', 'previoustab', 'newtab', 'refresh', 'back', 'forward', 'zoomin', 'zoomout', 'zoomreset', 'fullscreen')) {
    if (-not [DeepDiveQuickAction]::ActivateTarget()) { throw 'Could not activate the current user window' }
}
switch ($Action) {
    'prewarm' { $null = $Action }
    'volumeup' { [DeepDiveQuickAction]::Volume(1, $Count) }
    'volumedown' { [DeepDiveQuickAction]::Volume(-1, $Count) }
    'mute' { [DeepDiveQuickAction]::Mute() }
    'muteon' { [DeepDiveQuickAction]::SetAudioMuted($true) }
    'muteoff' { [DeepDiveQuickAction]::SetAudioMuted($false) }
    'minimize' { if (-not [DeepDiveQuickAction]::Window(6)) { throw 'No foreground window to minimize' } }
    'maximize' { if (-not [DeepDiveQuickAction]::Window(3)) { throw 'No foreground window to maximize' } }
    'restore' { if (-not [DeepDiveQuickAction]::Window(9)) { throw 'No foreground window to restore' } }
    'nexttab' { [DeepDiveQuickAction]::NextTab() }
    'previoustab' { [DeepDiveQuickAction]::PreviousTab() }
    'newtab' { [DeepDiveQuickAction]::NewTab() }
    'refresh' { [DeepDiveQuickAction]::Refresh() }
    'back' { [DeepDiveQuickAction]::Back() }
    'forward' { [DeepDiveQuickAction]::Forward() }
    'zoomin' { [DeepDiveQuickAction]::ZoomIn() }
    'zoomout' { [DeepDiveQuickAction]::ZoomOut() }
    'zoomreset' { [DeepDiveQuickAction]::ZoomReset() }
    'fullscreen' { [DeepDiveQuickAction]::FullScreen() }
    'mediaplay' { Invoke-DeepDiveMedia 'mediaplay' $Target }
    'mediapause' { Invoke-DeepDiveMedia 'mediapause' $Target }
}
