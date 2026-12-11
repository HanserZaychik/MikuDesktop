param(
    [Parameter(Mandatory=$true)][string]$OutWav,
    [Parameter(Mandatory=$true)][string]$StopFile
)
$ErrorActionPreference = "Stop"

$cs = @"
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;

public static class WasapiLoopbackRecorder
{
    const int CLSCTX_ALL = 23;
    const int eRender = 0;
    const int eConsole = 0;
    const int AUDCLNT_SHAREMODE_SHARED = 0;
    const uint AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000;
    const uint AUDCLNT_BUFFERFLAGS_SILENT = 0x2;

    static readonly Guid CLSID_MMDeviceEnumerator = new Guid("BCDE0395-E52F-467C-8E3D-C4579291692E");
    static readonly Guid IID_IAudioClient = new Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2");
    static readonly Guid IID_IAudioCaptureClient = new Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317");

    [StructLayout(LayoutKind.Sequential)]
    struct WAVEFORMATEX
    {
        public ushort wFormatTag;
        public ushort nChannels;
        public uint nSamplesPerSec;
        public uint nAvgBytesPerSec;
        public ushort nBlockAlign;
        public ushort wBitsPerSample;
        public ushort cbSize;
    }

    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceEnumerator
    {
        int EnumAudioEndpoints(int dataFlow, int stateMask, out IntPtr devices);
        int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice device);
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDevice
    {
        int Activate(ref Guid iid, int dwClsCtx, IntPtr pActivationParams, [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
    }

    [ComImport, Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAudioClient
    {
        int Initialize(int ShareMode, uint StreamFlags, long hnsBufferDuration, long hnsPeriodicity, IntPtr pFormat, IntPtr AudioSessionGuid);
        int GetBufferSize(out uint pNumBufferFrames);
        int GetStreamLatency(out long phnsLatency);
        int GetCurrentPadding(out uint pNumPaddingFrames);
        int IsFormatSupported(int ShareMode, IntPtr pFormat, out IntPtr ppClosestMatch);
        int GetMixFormat(out IntPtr ppDeviceFormat);
        int GetDevicePeriod(out long phnsDefaultDevicePeriod, out long phnsMinimumDevicePeriod);
        int Start();
        int Stop();
        int Reset();
        int SetEventHandle(IntPtr eventHandle);
        int GetService(ref Guid riid, [MarshalAs(UnmanagedType.IUnknown)] out object ppv);
    }

    [ComImport, Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAudioCaptureClient
    {
        int GetBuffer(out IntPtr ppData, out uint pNumFramesToRead, out uint pdwFlags, out ulong pu64DevicePosition, out ulong pu64QPCPosition);
        int ReleaseBuffer(uint NumFramesRead);
        int GetNextPacketSize(out uint pNumFramesInNextPacket);
    }

    public static string Record(string outWav, string stopFile)
    {
        Type enumType = Type.GetTypeFromCLSID(CLSID_MMDeviceEnumerator);
        IMMDeviceEnumerator enumerator = (IMMDeviceEnumerator)Activator.CreateInstance(enumType);
        IMMDevice device;
        Marshal.ThrowExceptionForHR(enumerator.GetDefaultAudioEndpoint(eRender, eConsole, out device));

        Guid iidClient = IID_IAudioClient;
        object clientObj;
        Marshal.ThrowExceptionForHR(device.Activate(ref iidClient, CLSCTX_ALL, IntPtr.Zero, out clientObj));
        IAudioClient client = (IAudioClient)clientObj;

        IntPtr pMix;
        Marshal.ThrowExceptionForHR(client.GetMixFormat(out pMix));
        WAVEFORMATEX fmt = Marshal.PtrToStructure<WAVEFORMATEX>(pMix);
        bool isFloat = (fmt.wFormatTag == 3) || (fmt.wFormatTag == 0xFFFE && fmt.wBitsPerSample == 32);
        int channels = fmt.nChannels;
        int sampleRate = (int)fmt.nSamplesPerSec;

        Marshal.ThrowExceptionForHR(client.Initialize(AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_LOOPBACK, 10000000, 0, pMix, IntPtr.Zero));
        Guid iidCap = IID_IAudioCaptureClient;
        object capObj;
        Marshal.ThrowExceptionForHR(client.GetService(ref iidCap, out capObj));
        IAudioCaptureClient cap = (IAudioCaptureClient)capObj;

        long totalDataBytes = 0;
        double sumSq = 0.0;
        long totalSamples = 0;

        using (FileStream fs = new FileStream(outWav, FileMode.Create, FileAccess.Write))
        using (BinaryWriter bw = new BinaryWriter(fs))
        {
            bw.Write(new byte[44]);
            Marshal.ThrowExceptionForHR(client.Start());
            DateTime lastPacketAt = DateTime.UtcNow;

            while (!File.Exists(stopFile))
            {
                uint packetFrames = 0;
                Marshal.ThrowExceptionForHR(cap.GetNextPacketSize(out packetFrames));
                if (packetFrames == 0)
                {
                    double idleMs = (DateTime.UtcNow - lastPacketAt).TotalMilliseconds;
                    if (idleMs >= 20.0)
                    {
                        int padFrames = (int)Math.Round(sampleRate * 0.020);
                        byte[] zeros = new byte[padFrames * channels * 2];
                        bw.Write(zeros);
                        totalDataBytes += zeros.Length;
                        lastPacketAt = lastPacketAt.AddMilliseconds(20.0);
                    }
                    else
                    {
                        Thread.Sleep(5);
                    }
                    continue;
                }

                while (packetFrames > 0)
                {
                    IntPtr pData;
                    uint numFrames;
                    uint flags;
                    ulong devPos, qpcPos;
                    Marshal.ThrowExceptionForHR(cap.GetBuffer(out pData, out numFrames, out flags, out devPos, out qpcPos));
                    int outBytesCount = (int)numFrames * channels * 2;
                    byte[] pcm = new byte[outBytesCount];
                    if ((flags & AUDCLNT_BUFFERFLAGS_SILENT) == 0 && pData != IntPtr.Zero)
                    {
                        int nSamp = (int)numFrames * channels;
                        if (isFloat)
                        {
                            float[] fbuf = new float[nSamp];
                            Marshal.Copy(pData, fbuf, 0, nSamp);
                            for (int i = 0; i < nSamp; i++)
                            {
                                float v = fbuf[i];
                                if (v > 1.0f) v = 1.0f;
                                else if (v < -1.0f) v = -1.0f;
                                sumSq += v * v;
                                short s = (short)Math.Round(v * 32767.0f);
                                pcm[i * 2] = (byte)(s & 0xFF);
                                pcm[i * 2 + 1] = (byte)((s >> 8) & 0xFF);
                            }
                            totalSamples += nSamp;
                        }
                        else if (fmt.wBitsPerSample == 16)
                        {
                            Marshal.Copy(pData, pcm, 0, outBytesCount);
                        }
                    }
                    bw.Write(pcm);
                    totalDataBytes += outBytesCount;
                    Marshal.ThrowExceptionForHR(cap.ReleaseBuffer(numFrames));
                    lastPacketAt = DateTime.UtcNow;
                    Marshal.ThrowExceptionForHR(cap.GetNextPacketSize(out packetFrames));
                }
            }

            client.Stop();
            Marshal.FreeCoTaskMem(pMix);

            fs.Seek(0, SeekOrigin.Begin);
            bw.Write(System.Text.Encoding.ASCII.GetBytes("RIFF"));
            bw.Write((uint)(36 + totalDataBytes));
            bw.Write(System.Text.Encoding.ASCII.GetBytes("WAVEfmt "));
            bw.Write((uint)16);
            bw.Write((ushort)1);
            bw.Write((ushort)channels);
            bw.Write((uint)sampleRate);
            bw.Write((uint)(sampleRate * channels * 2));
            bw.Write((ushort)(channels * 2));
            bw.Write((ushort)16);
            bw.Write(System.Text.Encoding.ASCII.GetBytes("data"));
            bw.Write((uint)totalDataBytes);
        }

        double rms = totalSamples > 0 ? Math.Sqrt(sumSq / totalSamples) : 0.0;
        double durSec = totalDataBytes / (double)(sampleRate * channels * 2);
        return string.Format("rate={0} ch={1} dur={2:F2}s rms={3:F4}", sampleRate, channels, durSec, rms);
    }
}
"@

Add-Type -TypeDefinition $cs -Language CSharp
if (Test-Path $StopFile) { Remove-Item $StopFile -Force }
$res = [WasapiLoopbackRecorder]::Record($OutWav, $StopFile)
Write-Output $res
