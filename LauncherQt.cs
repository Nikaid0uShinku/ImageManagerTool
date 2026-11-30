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
    private static void Main(string[] args)
    {
        try
        {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string runtimeRoot = Environment.GetEnvironmentVariable("IMAGE_MANAGER_RUNTIME")
                ?? Path.Combine(local, "ImageManagerStudio", "runtime");
            Directory.CreateDirectory(runtimeRoot);
            string runtimeKey = StudioBuild.RuntimeKey;
            string runtime = Path.Combine(runtimeRoot, runtimeKey);
            string complete = Path.Combine(runtime, "ready");
            using (var mutex = new Mutex(false, "Local\\ImageManagerStudioRuntime-" + runtimeKey))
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

            string extraArgs = "";
            if (args != null && args.Length > 0)
            {
                for (int i = 0; i < args.Length; i++)
                {
                    string escaped = args[i].Replace("\"", "\\\"");
                    extraArgs += " \"" + escaped + "\"";
                }
            }

            var start = new ProcessStartInfo
            {
                FileName = Path.Combine(runtime, "pythonw.exe"),
                Arguments = "-B -s \"" + Path.Combine(runtime, "qt_app.py") + "\"" + extraArgs,
                WorkingDirectory = runtime,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            start.EnvironmentVariables.Remove("PYTHONPATH");
            start.EnvironmentVariables["PYTHONHOME"] = runtime;
            start.EnvironmentVariables["QT_PLUGIN_PATH"] = Path.Combine(runtime, "Lib", "site-packages", "PySide6", "plugins");
            using (var process = Process.Start(start))
            {
                if (process == null)
                    throw new InvalidOperationException("无法启动 Image Manager Studio。");
                process.WaitForExit();
                if (process.ExitCode != 0)
                    throw new InvalidOperationException("程序异常退出（退出码 " + process.ExitCode + "）。");
            }
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "Image Manager Studio 无法启动", MessageBoxButtons.OK, MessageBoxIcon.Error);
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
