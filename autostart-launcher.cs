using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;

internal static class AutostartLauncher
{
    private static int Main(string[] args)
    {
        string directory = AppDomain.CurrentDomain.BaseDirectory;
        string script = Path.Combine(directory, "autostart.ps1");
        string options = args.Length == 1 && args[0] == "--collector-only" ? " -CollectorOnly" : "";
        var start = new ProcessStartInfo
        {
            FileName = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
            Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"" + script + "\"" + options,
            WorkingDirectory = directory,
            UseShellExecute = false,
            CreateNoWindow = true
        };

        try
        {
            using (Process child = Process.Start(start))
            {
                child.WaitForExit();
                return child.ExitCode;
            }
        }
        catch (Win32Exception error)
        {
            return error.NativeErrorCode;
        }
    }
}
