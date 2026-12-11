// Access the fader or read the peak meter of sessions owned by QQMusic.exe.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;

public static class QQSessionVolume
{
    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    class DeviceEnumerator {}

    // Only the prefix of each interface up to the last method we use is needed.
    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IDevices { void EnumAudioEndpoints(int flow, uint mask, out IDeviceList list); }
    [ComImport, Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IDeviceList { void GetCount(out uint count); void Item(uint index, out IDevice device); }
    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IDevice { void Activate(ref Guid iid, uint context, IntPtr options, [MarshalAs(UnmanagedType.IUnknown)] out object manager); }
    [ComImport, Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface ISessionManager {
        void GetAudioSessionControl(ref Guid group, uint flags, out IntPtr control);
        void GetSimpleAudioVolume(ref Guid group, uint flags, out IntPtr volume);
        void GetSessionEnumerator(out ISessions sessions);
    }
    [ComImport, Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface ISessions {
        void GetCount(out int count);
        void GetSession(int index, [MarshalAs(UnmanagedType.IUnknown)] out object control);
    }
    [ComImport, Guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IControl {
        void GetState(out int state);
        void GetDisplayName(out IntPtr name);
        void SetDisplayName(IntPtr name, IntPtr context);
        void GetIconPath(out IntPtr path);
        void SetIconPath(IntPtr path, IntPtr context);
        void GetGroupingParam(out Guid group);
        void SetGroupingParam(ref Guid group, IntPtr context);
        void RegisterAudioSessionNotification(IntPtr callback);
        void UnregisterAudioSessionNotification(IntPtr callback);
        void GetSessionIdentifier(out IntPtr id);
        void GetSessionInstanceIdentifier(out IntPtr id);
        [PreserveSig] int GetProcessId(out uint pid);
    }
    [ComImport, Guid("87CE5498-68D6-44E5-9215-6DA47EF883D8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IFader {
        void SetMasterVolume(float level, IntPtr context);
        void GetMasterVolume(out float level);
        void SetMute([MarshalAs(UnmanagedType.Bool)] bool mute, IntPtr context);
        void GetMute([MarshalAs(UnmanagedType.Bool)] out bool mute);
    }

    [ComImport, Guid("C02216F6-8C67-4B5B-9D00-D008E73E0064"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAudioMeterInformation { void GetPeakValue(out float peak); }

    static void Release(object item) { if (item != null) Marshal.ReleaseComObject(item); }

    static void Find(IDevice device, HashSet<uint> pids, List<object> active, List<object> idle)
    {
        Guid iid = typeof(ISessionManager).GUID;
        object manager = null;
        ISessions sessions = null;
        try {
            device.Activate(ref iid, 23, IntPtr.Zero, out manager);
            ((ISessionManager)manager).GetSessionEnumerator(out sessions);
            int count;
            sessions.GetCount(out count);
            for (int i = 0; i < count; i++) {
                object entry = null;
                try {
                    sessions.GetSession(i, out entry);
                    IControl control = (IControl)entry;
                    uint pid;
                    int state;
                    // S_FALSE-like success codes may identify a multi-process
                    // session. Never change a fader shared with another app.
                    if (control.GetProcessId(out pid) != 0 || !pids.Contains(pid)) continue;
                    control.GetState(out state);
                    if (state != 0 && state != 1) continue; // expired
                    (state == 1 ? active : idle).Add(entry);
                    entry = null; // caller releases the retained reference
                } catch (COMException) { /* Session disappeared during enumeration. */ }
                finally { Release(entry); }
            }
        } finally { Release(sessions); Release(manager); }
    }

    // The caller owns the returned COM references. Prefer active sessions;
    // an idle QQ session can still supply its fader and an exact zero level.
    static List<object> SelectSessions()
    {
        HashSet<uint> pids = new HashSet<uint>();
        int userSession;
        using (var current = Process.GetCurrentProcess()) { userSession = current.SessionId; }
        foreach (var process in Process.GetProcessesByName("QQMusic")) {
            using (process) {
                try { if (process.SessionId == userSession) pids.Add((uint)process.Id); }
                catch (InvalidOperationException) { /* Player exited. */ }
            }
        }
        if (pids.Count == 0) return new List<object>();
        IDevices devices = (IDevices)new DeviceEnumerator();
        IDeviceList list = null;
        var active = new List<object>();
        var idle = new List<object>();
        try {
            devices.EnumAudioEndpoints(0, 1, out list); // all active render endpoints
            uint count;
            list.GetCount(out count);
            for (uint i = 0; i < count; i++) {
                IDevice device = null;
                try { list.Item(i, out device); Find(device, pids, active, idle); }
                catch (COMException) { /* Endpoint was removed. */ }
                finally { Release(device); }
            }
            var matches = active.Count != 0 ? active : idle;
            var retained = new List<object>(matches);
            matches.Clear();
            return retained;
        } finally {
            foreach (object entry in active) Release(entry);
            foreach (object entry in idle) Release(entry);
            Release(list); Release(devices);
        }
    }

    // -1 reads. Return -1 if there is no unambiguous QQ audio session.
    public static int Access(int requested)
    {
        if (requested < -1 || requested > 100) throw new ArgumentOutOfRangeException("requested");
        var matches = SelectSessions();
        try {
            if (matches.Count != 1) return -1;
            IFader fader = (IFader)matches[0];
            if (requested >= 0) fader.SetMasterVolume(requested / 100f, IntPtr.Zero);
            float value;
            fader.GetMasterVolume(out value);
            return (int)Math.Round(value * 100, MidpointRounding.AwayFromZero);
        } finally {
            foreach (object entry in matches) Release(entry);
        }
    }

    public sealed class PeakSampler : IDisposable
    {
        List<object> sessions = new List<object>();
        readonly Stopwatch clock = Stopwatch.StartNew();
        long nextScan;

        // One number per sample, normalized 0..1. No audio buffers, loopback
        // streams or input devices are opened. Never activate a device meter:
        // that would also respond to unrelated applications on the endpoint.
        public float Read()
        {
            long now = clock.ElapsedMilliseconds;
            if (now >= nextScan) {
                Dispose();
                nextScan = now + 1800;
                sessions = SelectSessions();
            }
            float highest = -1f;
            foreach (object session in sessions) {
                try {
                    int state;
                    ((IControl)session).GetState(out state);
                    if (state == 2) continue; // expired
                    bool muted;
                    float volume, peak = 0f;
                    IFader fader = (IFader)session;
                    fader.GetMute(out muted);
                    fader.GetMasterVolume(out volume);
                    ((IAudioMeterInformation)session).GetPeakValue(out peak);
                    if (state != 1 || muted || volume <= 0f) peak = 0f;
                    if (peak >= 0f && peak <= 1f) highest = Math.Max(highest, peak);
                } catch (COMException) { /* Endpoint or session went away. */ }
                catch (InvalidCastException) { /* A provider may lack a session meter. */ }
            }
            return highest;
        }

        public void Dispose()
        {
            foreach (object session in sessions) Release(session);
            sessions.Clear();
            nextScan = 0;
        }
    }
}
