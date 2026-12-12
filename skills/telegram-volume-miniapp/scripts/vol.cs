using System;
using System.Runtime.InteropServices;

// Собирать так (ОБЯЗАТЕЛЬНО дефисы, не слэши — MSYS ломает):
//   MSYS_NO_PATHCONV=1 /c/Windows/Microsoft.NET/Framework64/v4.0.30319/csc.exe \
//     -nologo -target:exe -out:volctl.exe vol.cs
//
// CLI: volctl.exe get | set <0..100> | mute | unmute
// Вывод: {"volume":N,"muted":true|false}  либо  ERR <сообщение>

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

// Порядок методов = vtable. Сбитый порядок => AccessViolation вместо ошибки.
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
        int hr = enumerator.GetDefaultAudioEndpoint(0, 1, out dev); // eRender, eMultimedia
        if (hr != 0) throw new COMException("GetDefaultAudioEndpoint hr=0x" + hr.ToString("X8"), hr);
        Guid iid = typeof(IAudioEndpointVolume).GUID;
        object o;
        hr = dev.Activate(ref iid, 1, IntPtr.Zero, out o); // CLSCTX_INPROC_SERVER
        if (hr != 0) throw new COMException("Activate hr=0x" + hr.ToString("X8"), hr);
        return (IAudioEndpointVolume)o;
    }
    public static double GetVolume() { var v = Get(); float f; v.GetMasterVolumeLevelScalar(out f); return Math.Round(f * 100.0, 0); }
    public static bool GetMute() { var v = Get(); bool b; v.GetMute(out b); return b; }
    public static void SetVolume(double pct) { var v = Get(); v.SetMasterVolumeLevelScalar((float)(pct / 100.0), Guid.Empty); }
    public static void SetMute(bool b) { var v = Get(); v.SetMute(b, Guid.Empty); }
}

public static class Program {
    public static int Main(string[] args) {
        try {
            string action = (args.Length > 0 ? args[0] : "get").ToLowerInvariant();
            if (action == "set") {
                if (args.Length < 2) { Console.WriteLine("ERR need value"); return 2; }
                double val = double.Parse(args[1], System.Globalization.CultureInfo.InvariantCulture);
                if (val < 0 || val > 100) { Console.WriteLine("ERR range"); return 2; }
                Vol.SetVolume(val);
                System.Threading.Thread.Sleep(60); // дать драйверу применить
                Console.WriteLine("{\"volume\":" + Vol.GetVolume() + ",\"muted\":" + (Vol.GetMute() ? "true" : "false") + "}");
                return 0;
            }
            if (action == "mute") { Vol.SetMute(true); System.Threading.Thread.Sleep(60); }
            if (action == "unmute") { Vol.SetMute(false); System.Threading.Thread.Sleep(60); }
            if (action != "get" && action != "mute" && action != "unmute") { Console.WriteLine("ERR unknown"); return 2; }
            Console.WriteLine("{\"volume\":" + Vol.GetVolume() + ",\"muted\":" + (Vol.GetMute() ? "true" : "false") + "}");
            return 0;
        } catch (Exception e) {
            Console.WriteLine("ERR " + e.Message);
            return 1;
        }
    }
}
