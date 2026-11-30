using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;

internal static class Launcher
{
    [STAThread]
    private static void Main()
    {
        try
        {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string runtimeRoot = Environment.GetEnvironmentVariable("IMAGE_MANAGER_RUNTIME")
                ?? Path.Combine(local, "ImageManager", "runtime");
            Directory.CreateDirectory(runtimeRoot);
            string version = Assembly.GetExecutingAssembly().GetName().Version.ToString();
            string runtime = Path.Combine(runtimeRoot, version);
            string complete = Path.Combine(runtime, "ready");
            using (var mutex = new Mutex(false, "Local\\ImageManagerRuntime-" + version))
            {
                try { mutex.WaitOne(); }
                catch (AbandonedMutexException) { }
                try
                {
                    if (!File.Exists(complete))
                        Unpack(runtime, complete);
                }
                finally { mutex.ReleaseMutex(); }
            }

            var start = new ProcessStartInfo
            {
                FileName = Path.Combine(runtime, "pythonw.exe"),
                Arguments = "-B -s \"" + Path.Combine(runtime, "app.py") + "\"",
                WorkingDirectory = runtime,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            start.EnvironmentVariables.Remove("PYTHONPATH");
            start.EnvironmentVariables["PYTHONHOME"] = runtime;
            start.EnvironmentVariables["TCL_LIBRARY"] = "./tcl/tcl8.6";
            start.EnvironmentVariables["TK_LIBRARY"] = "./tcl/tk8.6";
            using (var process = Process.Start(start))
            {
                if (process == null)
                    throw new InvalidOperationException("无法启动图集。");
                process.WaitForExit();
            }
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "图集无法启动", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    private static void Unpack(string runtime, string complete)
    {
        Directory.CreateDirectory(runtime);
        string prefix = Path.GetFullPath(runtime) + Path.DirectorySeparatorChar;
        using (Stream data = Assembly.GetExecutingAssembly().GetManifestResourceStream("bundle"))
        using (var archive = new ZipArchive(data, ZipArchiveMode.Read))
        {
            foreach (ZipArchiveEntry entry in archive.Entries)
            {
                string path = Path.GetFullPath(Path.Combine(runtime, entry.FullName));
                if (!path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("启动资源路径无效。");
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                using (Stream reader = entry.Open())
                using (var file = File.Create(path))
                    reader.CopyTo(file);
            }
        }
        File.WriteAllText(complete, "ready");
    }
}
