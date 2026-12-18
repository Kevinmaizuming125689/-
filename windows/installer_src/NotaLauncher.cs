using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("Nota")]
[assembly: AssemblyDescription("Nota · 五线谱转简谱工作站")]
[assembly: AssemblyCompany("小面包有限公司")]
[assembly: AssemblyProduct("Nota")]
[assembly: AssemblyCopyright("Copyright © 小面包有限公司 · Made by 小面包")]
[assembly: AssemblyVersion("2.0.0.0")]
[assembly: AssemblyFileVersion("2.0.0.0")]

static class NotaLauncher
{
    static void CleanEnv(ProcessStartInfo psi)
    {
        // Strip environment variables commonly polluted by IDEs, Anaconda, MSYS2, Maya, Blender, etc.
        string[] strip = new string[] { "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONUSERBASE", "CONDA_PREFIX", "VIRTUAL_ENV" };
        foreach (var k in strip)
        {
            if (psi.EnvironmentVariables.ContainsKey(k))
                psi.EnvironmentVariables.Remove(k);
        }
        psi.EnvironmentVariables["PYTHONUTF8"] = "1";
        psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
    }

    static bool HasWebview(string pyExe)
    {
        try
        {
            var psi = new ProcessStartInfo
            {
                FileName = pyExe,
                Arguments = "-c \"import webview\"",
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true
            };
            CleanEnv(psi);
            using (var p = Process.Start(psi))
            {
                p.WaitForExit(5000);
                return p.HasExited && p.ExitCode == 0;
            }
        }
        catch { return false; }
    }

    static string FindBestPython(string baseDir)
    {
        // 1. Pinned python written by NotaSetup.exe (highest priority!)
        string pinFile = Path.Combine(baseDir, "python_path.txt");
        if (File.Exists(pinFile))
        {
            try
            {
                string pinned = File.ReadAllText(pinFile, Encoding.UTF8).Trim();
                if (!string.IsNullOrEmpty(pinned) && File.Exists(pinned))
                    return pinned;
            }
            catch { }
        }

        // 2. Local isolated venv inside Nota install directory
        string venvPy = Path.Combine(baseDir, ".venv", "Scripts", "python.exe");
        if (File.Exists(venvPy)) return venvPy;

        // 3. Collect all candidate python.exe paths (prefer one that actually has pywebview installed!)
        var cands = new List<string>();
        string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string[] fixedCands = new string[] {
            Path.Combine(localApp, @"Programs\Python\Python312\python.exe"),
            Path.Combine(localApp, @"Programs\Python\Python311\python.exe"),
            Path.Combine(localApp, @"Programs\Python\Python310\python.exe"),
            @"C:\Python312\python.exe", @"C:\Python311\python.exe", @"C:\Python310\python.exe",
            @"C:\Program Files\Python312\python.exe", @"C:\Program Files\Python311\python.exe", @"C:\Program Files\Python310\python.exe"
        };
        foreach (var c in fixedCands)
            if (File.Exists(c) && !cands.Contains(c)) cands.Add(c);

        string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (var dir in pathEnv.Split(';'))
        {
            if (string.IsNullOrWhiteSpace(dir)) continue;
            try
            {
                string p = Path.Combine(dir.Trim(), "python.exe");
                if (File.Exists(p) &&
                    p.IndexOf("WindowsApps", StringComparison.OrdinalIgnoreCase) < 0 &&
                    p.IndexOf("msys", StringComparison.OrdinalIgnoreCase) < 0 &&
                    !cands.Contains(p))
                {
                    cands.Add(p);
                }
            }
            catch { }
        }

        // Pick the first candidate that actually has pywebview installed!
        foreach (var c in cands)
        {
            if (HasWebview(c))
            {
                try { File.WriteAllText(pinFile, c, Encoding.UTF8); } catch { }
                return c;
            }
        }
        return cands.Count > 0 ? cands[0] : "python.exe";
    }

    [STAThread]
    static void Main()
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        string script = Path.Combine(baseDir, "nota_desktop.py");
        if (!File.Exists(script))
        {
            MessageBox.Show("未找到主程序脚本 nota_desktop.py，请重新运行 NotaSetup.exe 安装。", "Nota", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }

        string pyExe = FindBestPython(baseDir);
        string logPath = Path.Combine(baseDir, "nota_launch.log");
        var errBuf = new StringBuilder();
        try
        {
            var psi = new ProcessStartInfo
            {
                FileName = pyExe,
                Arguments = "\"" + script + "\"",
                WorkingDirectory = baseDir,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden,
                RedirectStandardError = true,
                RedirectStandardOutput = true
            };
            CleanEnv(psi);

            var proc = new Process { StartInfo = psi };
            proc.ErrorDataReceived += (s, e) => { if (e.Data != null) lock (errBuf) errBuf.AppendLine(e.Data); };
            proc.OutputDataReceived += (s, e) => { if (e.Data != null && errBuf.Length < 4000) lock (errBuf) errBuf.AppendLine(e.Data); };
            proc.Start();
            proc.BeginErrorReadLine();
            proc.BeginOutputReadLine();

            // Wait briefly to catch immediate startup crashes (missing modules, WebView2, env conflict)
            // instead of silently disappearing with "no response"!
            if (proc.WaitForExit(2800))
            {
                if (proc.ExitCode != 0)
                {
                    Thread.Sleep(150);
                    string detail;
                    lock (errBuf) detail = errBuf.ToString().Trim();
                    try { File.WriteAllText(logPath, "Python: " + pyExe + "\r\nExitCode: " + proc.ExitCode + "\r\n" + detail, Encoding.UTF8); } catch { }
                    if (detail.Length > 700) detail = detail.Substring(detail.Length - 700);
                    MessageBox.Show(
                        "Nota 启动失败（退出码 " + proc.ExitCode + "）。\n\n" +
                        "使用的 Python：" + pyExe + "\n\n" +
                        "错误详情：\n" + (string.IsNullOrEmpty(detail) ? "(无输出)" : detail) + "\n\n" +
                        "建议：重新运行最新版 NotaSetup.exe 自动修复独立运行环境。",
                        "Nota 启动诊断",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                }
            }
        }
        catch (Exception ex)
        {
            MessageBox.Show("启动 Nota 失败：\n" + ex.Message + "\n\nPython: " + pyExe + "\n请重新运行 NotaSetup.exe 修复 Python 环境。", "Nota", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
