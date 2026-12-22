# -*- coding: utf-8 -*-
"""Windows 默认录音设备：查 + 改（IPolicyConfig COM）。

为什么要这个：2026-12-22 Windows 默认输入被换成 «CABLE Output (VB-Audio Virtual Cable)»（天生静音），
悬浮球「全双工」界面照常，但发出去全是 0 → 上游永远听不到。改回真麦（ME6S）就好了。

    python scripts/win_default_mic.py list
    python scripts/win_default_mic.py set {cde6d837-a9cf-4bc7-b39f-a3964bb7af7e}   # 三个角色(console/multimedia/comms)都设
"""
from __future__ import annotations

import argparse
import subprocess
import sys

PS_LIST = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$base = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture'
Get-ChildItem $base | ForEach-Object {
    $g = $_.PSChildName
    $state = (Get-ItemProperty -Path $_.PSPath -ErrorAction SilentlyContinue).DeviceState
    $p = Get-ItemProperty -Path (Join-Path $_.PSPath 'Properties') -ErrorAction SilentlyContinue
    if ($p -and $state -eq 1) {
        $name = $p.'{a45c254e-df1c-4efd-8020-67d146a850e0},2'
        $desc = $p.'{b3f8fa53-0004-438e-9003-51a46e139bfc},6'
        Write-Output ("{0} | {1} | {2}" -f $g, $name, $desc)
    }
}
"""


def cmd_list() -> int:
    r = subprocess.run(["pwsh", "-NoProfile", "-Command", PS_LIST], capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(r.stdout.strip() or r.stderr.strip())
    return 0


def cmd_set(guid: str) -> int:
    import comtypes  # noqa: PLC0415
    from comtypes import GUID, COMMETHOD, HRESULT  # noqa: PLC0415
    from ctypes import c_wchar_p, c_int, c_void_p, POINTER  # noqa: PLC0415

    class IPolicyConfig(comtypes.IUnknown):
        _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetMixFormat", (["in"], c_wchar_p, "psz"), (["out"], POINTER(c_void_p), "fmt")),
            COMMETHOD([], HRESULT, "GetDeviceFormat", (["in"], c_wchar_p, "psz"), (["in"], c_int, "b"), (["out"], POINTER(c_void_p), "fmt")),
            COMMETHOD([], HRESULT, "ResetDeviceFormat", (["in"], c_wchar_p, "psz")),
            COMMETHOD([], HRESULT, "SetDeviceFormat", (["in"], c_wchar_p, "psz"), (["in"], c_void_p, "a"), (["in"], c_void_p, "b")),
            COMMETHOD([], HRESULT, "GetProcessingPeriod", (["in"], c_wchar_p, "psz"), (["in"], c_int, "b"), (["out"], POINTER(c_void_p), "a"), (["out"], POINTER(c_void_p), "b")),
            COMMETHOD([], HRESULT, "SetProcessingPeriod", (["in"], c_wchar_p, "psz"), (["in"], POINTER(c_void_p), "p")),
            COMMETHOD([], HRESULT, "GetShareMode", (["in"], c_wchar_p, "psz"), (["out"], POINTER(c_void_p), "m")),
            COMMETHOD([], HRESULT, "SetShareMode", (["in"], c_wchar_p, "psz"), (["in"], c_void_p, "m")),
            COMMETHOD([], HRESULT, "GetPropertyValue", (["in"], c_wchar_p, "psz"), (["in"], c_int, "b"), (["in"], c_void_p, "k"), (["out"], POINTER(c_void_p), "pv")),
            COMMETHOD([], HRESULT, "SetPropertyValue", (["in"], c_wchar_p, "psz"), (["in"], c_int, "b"), (["in"], c_void_p, "k"), (["in"], c_void_p, "v")),
            COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], c_wchar_p, "psz"), (["in"], c_int, "role")),
            COMMETHOD([], HRESULT, "SetEndpointVisibility", (["in"], c_wchar_p, "psz"), (["in"], c_int, "b")),
        ]

    g = guid.strip()
    if not g.startswith("{"):
        g = "{" + g + "}"
    dev = "{0.0.1.00000000}." + g
    comtypes.CoInitialize()
    client = comtypes.CoCreateInstance(GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}"), IPolicyConfig, comtypes.CLSCTX_ALL)
    for role in (0, 1, 2):
        client.SetDefaultEndpoint(dev, role)
        print("SetDefaultEndpoint role", role, "ok", dev)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    s = sub.add_parser("set")
    s.add_argument("guid")
    a = ap.parse_args()
    return cmd_list() if a.cmd == "list" else cmd_set(a.guid)


if __name__ == "__main__":
    sys.exit(main())
