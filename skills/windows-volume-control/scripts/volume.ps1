param([string]$Action = "get", [double]$Value = -1)

Add-Type -Language CSharp @"
using System;
using System.Runtime.InteropServices;

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
public class MMDeviceEnumeratorComObject { }

[ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDeviceEnumerator {
    int NotImpl1();
    [PreserveSig] int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice ppDevice);
}

[ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IMMDevice {
    [PreserveSig] int Activate(ref Guid iid, int dwClsCtx, IntPtr pActivationParams, [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
}

[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IAudioEndpointVolume {
    int NotImpl1();
    int NotImpl2();
    int GetChannelCount(out uint c);
    int SetMasterVolumeLevel(float l, Guid g);
    int SetMasterVolumeLevelScalar(float l, Guid g);
    int GetMasterVolumeLevel(out float l);
    int GetMasterVolumeLevelScalar(out float l);
    int SetChannelVolumeLevel(uint ch, float l, Guid g);
    int SetChannelVolumeLevelScalar(uint ch, float l, Guid g);
    int GetChannelVolumeLevel(uint ch, out float l);
    int GetChannelVolumeLevelScalar(uint ch, out float l);
    int SetMute(bool b, Guid g);
    int GetMute(out bool b);
}

public static class Vol {
    static IAudioEndpointVolume Get() {
        var enumerator = (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());
        IMMDevice dev;
        int hr = enumerator.GetDefaultAudioEndpoint(0, 1, out dev);
        if (hr != 0) throw new COMException("GetDefaultAudioEndpoint hr=0x" + hr.ToString("X8"), hr);
        Guid iid = typeof(IAudioEndpointVolume).GUID;
        object o;
        hr = dev.Activate(ref iid, 1, IntPtr.Zero, out o);
        if (hr != 0) throw new COMException("Activate hr=0x" + hr.ToString("X8"), hr);
        return (IAudioEndpointVolume)o;
    }
    public static double GetVolume() { var v = Get(); float f; v.GetMasterVolumeLevelScalar(out f); return Math.Round(f * 100.0, 0); }
    public static bool GetMute() { var v = Get(); bool b; v.GetMute(out b); return b; }
    public static void SetVolume(double pct) { var v = Get(); v.SetMasterVolumeLevelScalar((float)(pct / 100.0), Guid.Empty); }
    public static void SetMute(bool b) { var v = Get(); v.SetMute(b, Guid.Empty); }
}
"@

try {
    switch ($Action.ToLower()) {
        "get" {
            $vol = [Vol]::GetVolume()
            $muted = [Vol]::GetMute()
            "volume=$vol"
            "muted=$muted"
        }
        "set" {
            if ($Value -lt 0 -or $Value -gt 100) { "ERROR: Value must be 0..100"; exit 1 }
            [Vol]::SetVolume($Value)
            Start-Sleep -Milliseconds 150
            $after = [Vol]::GetVolume()
            "requested=$Value"
            "actual=$after"
        }
        "up" {
            $cur = [Vol]::GetVolume()
            $new = [Math]::Min(100, $cur + 10)
            [Vol]::SetVolume($new)
            Start-Sleep -Milliseconds 150
            "from=$cur to=" + [Vol]::GetVolume()
        }
        "down" {
            $cur = [Vol]::GetVolume()
            $new = [Math]::Max(0, $cur - 10)
            [Vol]::SetVolume($new)
            Start-Sleep -Milliseconds 150
            "from=$cur to=" + [Vol]::GetVolume()
        }
        "mute" {
            [Vol]::SetMute($true)
            Start-Sleep -Milliseconds 150
            "muted=" + [Vol]::GetMute()
        }
        "unmute" {
            [Vol]::SetMute($false)
            Start-Sleep -Milliseconds 150
            "muted=" + [Vol]::GetMute()
        }
        default { "ERROR: unknown action '$Action'"; exit 1 }
    }
} catch {
    "ERROR: " + $_.Exception.Message
    exit 1
}
