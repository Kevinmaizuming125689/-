using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Nota 安装向导")]
[assembly: AssemblyDescription("Nota · 五线谱转简谱工作站安装包")]
[assembly: AssemblyCompany("小面包有限公司")]
[assembly: AssemblyProduct("Nota")]
[assembly: AssemblyCopyright("Copyright © 小面包有限公司 · Made by 小面包")]
[assembly: AssemblyVersion("2.1.0.0")]
[assembly: AssemblyFileVersion("2.1.0.0")]

sealed class SubStream : Stream
{
    private readonly Stream _base;
    private readonly long _offset;
    private readonly long _length;
    private long _pos;

    public SubStream(Stream baseStream, long offset, long length)
    {
        _base = baseStream;
        _offset = offset;
        _length = length;
        _pos = 0;
        _base.Seek(_offset, SeekOrigin.Begin);
    }

    public override bool CanRead { get { return true; } }
    public override bool CanSeek { get { return true; } }
    public override bool CanWrite { get { return false; } }
    public override long Length { get { return _length; } }
    public override long Position
    {
        get { return _pos; }
        set { Seek(value, SeekOrigin.Begin); }
    }

    public override int Read(byte[] buffer, int offset, int count)
    {
        long rem = _length - _pos;
        if (rem <= 0) return 0;
        if (count > rem) count = (int)rem;
        _base.Seek(_offset + _pos, SeekOrigin.Begin);
        int n = _base.Read(buffer, offset, count);
        _pos += n;
        return n;
    }

    public override long Seek(long offset, SeekOrigin origin)
    {
        long next = origin == SeekOrigin.Begin ? offset
                  : origin == SeekOrigin.Current ? _pos + offset
                  : _length + offset;
        if (next < 0) next = 0;
        if (next > _length) next = _length;
        _pos = next;
        _base.Seek(_offset + _pos, SeekOrigin.Begin);
        return _pos;
    }

    public override void Flush() { }
    public override void SetLength(long value) { throw new NotSupportedException(); }
    public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
    protected override void Dispose(bool disposing)
    {
        if (disposing) _base.Dispose();
        base.Dispose(disposing);
    }
}

static class Program
{
    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new NotaSetupForm());
    }
}

class NotaSetupForm : Form
{
    int step = 0;
    bool hasPython = false;
    bool hasAllDeps = false;
    string pythonExe = "";
    string pythonVer = "";

    Panel contentPanel;
    Label lblTitle, lblSub, lblCheckResult, lblStatus;
    TextBox txtPath, txtLog;
    CheckBox chkDesktop, chkStartMenu, chkLaunch;
    ProgressBar progress;
    Button btnBack, btnNext, btnCancel, btnBrowse;

    public NotaSetupForm()
    {
        Text = "Nota 安装向导";
        Size = new Size(580, 440);
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(245, 245, 247);
        Font = new Font("Microsoft YaHei UI", 9.5f);
        try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

        var header = new Panel { Dock = DockStyle.Top, Height = 78, BackColor = Color.White };
        lblTitle = new Label { Left = 26, Top = 16, Width = 520, Height = 26, Font = new Font("Microsoft YaHei UI", 13.5f, FontStyle.Bold), ForeColor = Color.FromArgb(17, 17, 17) };
        lblSub = new Label { Left = 26, Top = 46, Width = 520, Height = 20, Font = new Font("Microsoft YaHei UI", 9f), ForeColor = Color.FromArgb(110, 110, 115) };
        header.Controls.Add(lblTitle);
        header.Controls.Add(lblSub);
        header.Paint += (s, e) => e.Graphics.DrawLine(new Pen(Color.FromArgb(230, 230, 234)), 0, header.Height - 1, header.Width, header.Height - 1);

        var footer = new Panel { Dock = DockStyle.Bottom, Height = 62, BackColor = Color.White };
        footer.Paint += (s, e) => e.Graphics.DrawLine(new Pen(Color.FromArgb(230, 230, 234)), 0, 0, footer.Width, 0);
        btnBack = MakeBtn("上一步", 272, 14, 84, false);
        btnNext = MakeBtn("下一步", 364, 14, 96, true);
        btnCancel = MakeBtn("取消", 468, 14, 80, false);
        btnBack.Click += (s, e) => { if (step > 0 && step < 3) ShowStep(step - 1); };
        btnNext.Click += async (s, e) => await OnNext();
        btnCancel.Click += (s, e) => Close();
        footer.Controls.AddRange(new Control[] { btnBack, btnNext, btnCancel });

        contentPanel = new Panel { Dock = DockStyle.Fill, Padding = new Padding(26, 20, 26, 16) };
        Controls.Add(contentPanel);
        Controls.Add(header);
        Controls.Add(footer);

        txtPath = new TextBox { Left = 26, Top = 56, Width = 418, Text = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Nota") };
        chkDesktop = new CheckBox { Left = 26, Top = 104, Width = 300, Text = "创建桌面快捷方式", Checked = true };
        chkStartMenu = new CheckBox { Left = 26, Top = 132, Width = 300, Text = "添加到开始菜单", Checked = true };
        chkLaunch = new CheckBox { Left = 26, Top = 160, Width = 300, Text = "安装完成后立即启动 Nota", Checked = true };

        ShowStep(0);
    }

    Button MakeBtn(string text, int x, int y, int w, bool primary)
    {
        var b = new Button { Text = text, Left = x, Top = y, Width = w, Height = 34, FlatStyle = FlatStyle.Flat, Cursor = Cursors.Hand };
        b.FlatAppearance.BorderSize = 1;
        if (primary)
        {
            b.BackColor = Color.FromArgb(17, 17, 17);
            b.ForeColor = Color.White;
            b.FlatAppearance.BorderColor = Color.FromArgb(17, 17, 17);
        }
        else
        {
            b.BackColor = Color.White;
            b.ForeColor = Color.FromArgb(17, 17, 17);
            b.FlatAppearance.BorderColor = Color.FromArgb(210, 210, 215);
        }
        return b;
    }

    void ShowStep(int s)
    {
        step = s;
        contentPanel.Controls.Clear();
        btnBack.Enabled = (s == 1 || s == 2);
        btnCancel.Enabled = (s < 3);

        if (s == 0)
        {
            lblTitle.Text = "欢迎安装 Nota";
            lblSub.Text = "五线谱转简谱桌面工作站 · 自研 AI 识谱引擎";
            var info = new Label
            {
                Left = 26, Top = 18, Width = 510, Height = 210,
                ForeColor = Color.FromArgb(40, 40, 44),
                Text = "本安装包已内置完整的 Nota 桌面主程序与全部自研 AI 识别模型。\n\n" +
                       "安装提示：\n" +
                       "• Nota 基于 Python 运行环境与内置 AI 引擎驱动。\n" +
                       "• 下一步将自动检测您的电脑是否已安装 Python 环境：\n" +
                       "   - 若已安装：直接跳过环境下载，数秒内即可完成安装；\n" +
                       "   - 若未安装：向导将自动为您静默配置 Python 3.12 与所需依赖。\n" +
                       "• 您可以自定义安装路径并创建桌面快捷方式。"
            };
            contentPanel.Controls.Add(info);
            btnNext.Text = "开始检测";
            btnNext.Enabled = true;
        }
        else if (s == 1)
        {
            lblTitle.Text = "正在检测本机 Python 环境";
            lblSub.Text = "若本机已有完整环境，将跳过安装直接写入 Nota 程序";
            lblCheckResult = new Label { Left = 26, Top = 22, Width = 510, Height = 190, ForeColor = Color.FromArgb(40, 40, 44), Text = "正在扫描本机 Python 与依赖库，请稍候..." };
            contentPanel.Controls.Add(lblCheckResult);
            btnNext.Text = "下一步";
            btnNext.Enabled = false;
            var _tCheck = RunPreCheckAsync();
        }
        else if (s == 2)
        {
            lblTitle.Text = "选择安装位置与快捷方式";
            lblSub.Text = hasPython && hasAllDeps ? "已检测到完整 Python 环境，将直接写入 Nota 程序文件" : "将自动配置 Python 运行环境并写入 Nota 程序文件";
            var l1 = new Label { Left = 26, Top = 26, Width = 200, Text = "目标安装目录：" };
            btnBrowse = MakeBtn("浏览...", 452, 52, 78, false);
            btnBrowse.Height = 28;
            btnBrowse.Click += (o, e) =>
            {
                using (var fbd = new FolderBrowserDialog { SelectedPath = txtPath.Text })
                    if (fbd.ShowDialog() == DialogResult.OK) txtPath.Text = Path.Combine(fbd.SelectedPath, "Nota");
            };
            contentPanel.Controls.AddRange(new Control[] { l1, txtPath, btnBrowse, chkDesktop, chkStartMenu, chkLaunch });
            btnNext.Text = "立即安装";
            btnNext.Enabled = true;
        }
        else if (s == 3)
        {
            lblTitle.Text = "正在安装 Nota";
            lblSub.Text = "请勿关闭窗口，正在释放程序与模型文件...";
            lblStatus = new Label { Left = 26, Top = 18, Width = 510, Height = 22, Text = "准备安装..." };
            progress = new ProgressBar { Left = 26, Top = 46, Width = 510, Height = 16, Style = ProgressBarStyle.Continuous, Minimum = 0, Maximum = 100 };
            txtLog = new TextBox { Left = 26, Top = 74, Width = 510, Height = 165, Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, BackColor = Color.White, Font = new Font("Consolas", 8.5f) };
            contentPanel.Controls.AddRange(new Control[] { lblStatus, progress, txtLog });
            btnNext.Enabled = false;
            btnBack.Enabled = false;
            btnCancel.Enabled = false;
            var _tInst = RunInstallAsync();
        }
        else if (s == 4)
        {
            lblTitle.Text = "Nota 安装完成";
            lblSub.Text = "全部程序与自研 AI 模型已成功安装";
            var done = new Label
            {
                Left = 26, Top = 26, Width = 510, Height = 160,
                Text = "安装目录：\n" + txtPath.Text + "\n\n点击“完成”退出安装向导" + (chkLaunch.Checked ? "并立即启动 Nota。" : "。")
            };
            contentPanel.Controls.Add(done);
            btnBack.Enabled = false;
            btnCancel.Enabled = false;
            btnNext.Text = "完成";
            btnNext.Enabled = true;
        }
    }

    async Task OnNext()
    {
        if (step == 0) ShowStep(1);
        else if (step == 1) ShowStep(2);
        else if (step == 2) ShowStep(3);
        else if (step == 4)
        {
            if (chkLaunch.Checked)
            {
                string exe = Path.Combine(txtPath.Text.Trim(), "Nota.exe");
                if (File.Exists(exe))
                    Process.Start(new ProcessStartInfo { FileName = exe, WorkingDirectory = txtPath.Text.Trim(), UseShellExecute = true });
            }
            Close();
        }
        await Task.CompletedTask;
    }

    void CleanEnv(ProcessStartInfo psi)
    {
        string[] strip = new string[] { "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONUSERBASE", "CONDA_PREFIX", "VIRTUAL_ENV" };
        foreach (var k in strip)
            if (psi.EnvironmentVariables.ContainsKey(k)) psi.EnvironmentVariables.Remove(k);
        psi.EnvironmentVariables["PYTHONUTF8"] = "1";
    }

    bool IsCompatiblePython(string pyExe)
    {
        var r = RunCmd(pyExe, "-c \"import sys, struct; assert (3,10)<=sys.version_info[:2]<=(3,12) and struct.calcsize('P')==8\"", 10000);
        return r.Item1 == 0;
    }

    string FindPythonExe()
    {
        var cands = new List<string>();
        string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string[] fixedCands = new string[] {
            Path.Combine(localApp, @"Programs\Python\Python312\python.exe"),
            Path.Combine(localApp, @"Programs\Python\Python311\python.exe"),
            Path.Combine(localApp, @"Programs\Python\Python310\python.exe"),
            @"C:\Python312\python.exe", @"C:\Python311\python.exe", @"C:\Python310\python.exe",
            @"C:\Program Files\Python312\python.exe", @"C:\Program Files\Python311\python.exe", @"C:\Program Files\Python310\python.exe"
        };
        foreach (var c in fixedCands) if (File.Exists(c) && !cands.Contains(c)) cands.Add(c);
        string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (var d in pathEnv.Split(';'))
        {
            if (string.IsNullOrWhiteSpace(d)) continue;
            try
            {
                string p = Path.Combine(d.Trim(), "python.exe");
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

        string firstCompat = "";
        foreach (var c in cands)
        {
            if (!IsCompatiblePython(c)) continue;
            if (string.IsNullOrEmpty(firstCompat)) firstCompat = c;
            var dep = RunCmd(c, "-c \"import webview, cv2, torch, fitz, homr, rapidocr_onnxruntime\"", 15000);
            if (dep.Item1 == 0) return c;
        }
        return firstCompat;
    }

    Tuple<int, string> RunCmd(string file, string args, int timeoutMs = 600000, bool streamLog = false)
    {
        try
        {
            var psi = new ProcessStartInfo { FileName = file, Arguments = args, UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true, CreateNoWindow = true };
            CleanEnv(psi);
            var sb = new System.Text.StringBuilder();
            using (var p = new Process { StartInfo = psi })
            {
                Action<string> onLine = (line) =>
                {
                    if (string.IsNullOrWhiteSpace(line)) return;
                    lock (sb) sb.AppendLine(line);
                    if (streamLog && (line.StartsWith("Collecting ") || line.StartsWith("Downloading ") || line.StartsWith("Installing ") || line.StartsWith("Successfully ") || line.IndexOf("ERROR", StringComparison.OrdinalIgnoreCase) >= 0))
                    {
                        Log("  " + (line.Length > 92 ? line.Substring(0, 92) + "..." : line), -1);
                    }
                };
                p.OutputDataReceived += (s, e) => { if (e.Data != null) onLine(e.Data); };
                p.ErrorDataReceived += (s, e) => { if (e.Data != null) onLine(e.Data); };
                p.Start();
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                if (!p.WaitForExit(timeoutMs))
                {
                    try { p.Kill(); } catch { }
                    return Tuple.Create(-2, "命令执行超时");
                }
                p.WaitForExit();
                return Tuple.Create(p.ExitCode, sb.ToString().Trim());
            }
        }
        catch (Exception ex) { return Tuple.Create(-1, ex.Message); }
    }

    static Stream OpenOfflineZipStream()
    {
        string selfPath = Assembly.GetExecutingAssembly().Location;
        byte[] magic = System.Text.Encoding.ASCII.GetBytes("NOTA_OFFLINE_ZIP");
        FileStream fs = new FileStream(selfPath, FileMode.Open, FileAccess.Read, FileShare.Read);
        try
        {
            // Scan the first 2 MB of NotaSetup.exe for our 16-byte magic header + 8-byte Int64 zip length
            int scanMax = (int)Math.Min(fs.Length, 2 * 1024 * 1024);
            byte[] buf = new byte[scanMax];
            int got = fs.Read(buf, 0, scanMax);
            for (int i = 0; i <= got - magic.Length - 8; i++)
            {
                bool match = true;
                for (int j = 0; j < magic.Length; j++)
                {
                    if (buf[i + j] != magic[j]) { match = false; break; }
                }
                if (match)
                {
                    long zipLen = BitConverter.ToInt64(buf, i + magic.Length);
                    long zipStart = i + magic.Length + 8;
                    if (zipLen > 0 && zipStart + zipLen <= fs.Length)
                        return new SubStream(fs, zipStart, zipLen);
                }
            }
            fs.Dispose();
            return null;
        }
        catch
        {
            fs.Dispose();
            return null;
        }
    }

    async Task RunPreCheckAsync()
    {
        bool hasOfflineBundle = false;
        await Task.Run(() =>
        {
            using (var s = OpenOfflineZipStream())
                hasOfflineBundle = (s != null);
        });

        if (hasOfflineBundle)
        {
            lblCheckResult.Text = "✓ 全离线整合版安装包（v2.1.0）\n" +
                                  "✓ 已内置独立 Python 3.12、全部 AI 识谱依赖库与 ONNX 权重！\n\n" +
                                  "安装全程无需联网，也不会改动您电脑上的任何系统环境。\n" +
                                  "点击“下一步”将直接解压全部文件到目标文件夹（约 15–30 秒完成，开箱即用）。";
            btnNext.Enabled = true;
            return;
        }

        await Task.Run(() =>
        {
            pythonExe = FindPythonExe();
            if (!string.IsNullOrEmpty(pythonExe))
            {
                var v = RunCmd(pythonExe, "--version");
                if (v.Item1 == 0)
                {
                    hasPython = true;
                    pythonVer = v.Item2;
                    var dep = RunCmd(pythonExe, "-c \"import webview, cv2, torch, fitz, homr, rapidocr_onnxruntime\"");
                    hasAllDeps = (dep.Item1 == 0);
                }
            }
        });

        if (hasPython && hasAllDeps)
        {
            lblCheckResult.Text = "✓ 已检测到本机 Python 环境：" + pythonVer + "\n" +
                                  "✓ 已检测到全部 AI 识谱与界面依赖库！\n\n" +
                                  "无需重复安装 Python，点击“下一步”将直接释放 Nota 主程序与模型文件到目标文件夹（约 2 秒完成）。";
        }
        else if (hasPython)
        {
            lblCheckResult.Text = "✓ 已检测到本机 Python 环境：" + pythonVer + "\n" +
                                  "• 检测到部分运行依赖尚未安装（pywebview / torch / opencv 等）。\n\n" +
                                  "安装时将跳过 Python 安装，仅自动补齐缺失依赖并释放 Nota 程序文件。";
        }
        else
        {
            lblCheckResult.Text = "• 当前电脑尚未安装 Python 3 运行环境。\n\n" +
                                  "点击“下一步”后，安装程序将直接从内置离线包本地安装 Python 3.12（无需联网下载 Python），随后补齐运行依赖并释放 Nota 主程序与 AI 模型。";
        }
        btnNext.Enabled = true;
    }

    void Log(string msg, int pct)
    {
        if (InvokeRequired) { Invoke(new Action(() => Log(msg, pct))); return; }
        lblStatus.Text = msg;
        if (pct >= 0 && pct <= 100) progress.Value = pct;
        txtLog.AppendText(msg + Environment.NewLine);
    }

    async Task RunInstallAsync()
    {
        string targetDir = txtPath.Text.Trim();
        try
        {
            await Task.Run(() =>
            {
                Directory.CreateDirectory(targetDir);
                // Close any existing Nota instance cleanly before overwriting files so SingleInstance mutex & files are never locked
                try
                {
                    foreach (var proc in Process.GetProcessesByName("Nota"))
                    {
                        try { proc.Kill(); proc.WaitForExit(2000); } catch { }
                    }
                    RunCmd("powershell.exe", "-NoProfile -WindowStyle Hidden -Command \"Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*nota_desktop.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }\"", 5000);
                    System.Threading.Thread.Sleep(250);
                }
                catch { }
                var asm = Assembly.GetExecutingAssembly();
                string runtimePython = "";
                using (var offlineStream = OpenOfflineZipStream())
                {
                    if (offlineStream != null)
                    {
                        Log("1/2 正在本地解压 Nota 主程序、独立 Python 3.12 与全部 AI 模型（无需联网）...", 8);
                        using (var zip = new ZipArchive(offlineStream, ZipArchiveMode.Read))
                        {
                            int total = Math.Max(1, zip.Entries.Count);
                            int done = 0;
                            foreach (var entry in zip.Entries)
                            {
                                done++;
                                if (!string.IsNullOrEmpty(entry.Name))
                                {
                                    string dest = Path.Combine(targetDir, entry.FullName.Replace('/', '\\'));
                                    string dir = Path.GetDirectoryName(dest);
                                    if (!Directory.Exists(dir)) Directory.CreateDirectory(dir);
                                    entry.ExtractToFile(dest, true);
                                }
                                if (done % 180 == 0 || done == total)
                                {
                                    int pct = 8 + (int)(84.0 * done / total);
                                    if (InvokeRequired)
                                        Invoke(new Action(() => { lblStatus.Text = "1/2 正在本地解压离线运行环境 (" + done + "/" + total + ")..."; progress.Value = Math.Min(92, pct); }));
                                }
                            }
                        }
                        runtimePython = Path.Combine(targetDir, @"runtime\python.exe");
                        if (!File.Exists(runtimePython))
                            throw new Exception("离线运行环境释放不完整，未找到 runtime\\python.exe");
                        Log("✓ 已完成全部离线文件与 AI 模型释放：" + targetDir, 93);
                        try { File.WriteAllText(Path.Combine(targetDir, "python_path.txt"), runtimePython, System.Text.Encoding.UTF8); } catch { }
                    }
                }

                if (string.IsNullOrEmpty(runtimePython))
                {
                Log("1/3 正在从安装包释放 Nota 主程序与自研 AI 模型...", 20);
                using (var stream = asm.GetManifestResourceStream("nota_payload.zip"))
                {
                    if (stream == null) throw new Exception("安装包内部资源 nota_payload.zip 缺失！");
                    using (var zip = new ZipArchive(stream, ZipArchiveMode.Read))
                    {
                        foreach (var entry in zip.Entries)
                        {
                            if (string.IsNullOrEmpty(entry.Name)) continue;
                            string dest = Path.Combine(targetDir, entry.FullName.Replace('/', '\\'));
                            Directory.CreateDirectory(Path.GetDirectoryName(dest));
                            entry.ExtractToFile(dest, true);
                        }
                    }
                }
                Log("✓ 已释放全部程序文件与 3 个自研模型到：" + targetDir, 45);

                if (!hasPython)
                {
                    string pySetup = Path.Combine(Path.GetTempPath(), "python-3.12.7-amd64.exe");
                    bool ready = false;
                    using (var pyStream = asm.GetManifestResourceStream("python-3.12.7-amd64.exe"))
                    {
                        if (pyStream != null)
                        {
                            Log("2/3 正在释放内置 Python 3.12 离线安装包（本地安装，无需下载）...", 52);
                            using (var fs = File.Create(pySetup)) pyStream.CopyTo(fs);
                            ready = File.Exists(pySetup) && new FileInfo(pySetup).Length > 10 * 1024 * 1024;
                        }
                    }
                    if (!ready)
                    {
                        Log("2/3 正在从国内高速镜像下载 Python 3.12（约 25 MB）...", 50);
                        ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12 | (SecurityProtocolType)3072;
                        string[] pyUrls = new string[] {
                            "https://mirrors.huaweicloud.com/python/3.12.7/python-3.12.7-amd64.exe",
                            "https://registry.npmmirror.com/-/binary/python/3.12.7/python-3.12.7-amd64.exe",
                            "https://www.python.org/ftp/python/3.12.7/python-3.12.7-amd64.exe"
                        };
                        string lastDlErr = "";
                        foreach (var u in pyUrls)
                        {
                            try
                            {
                                if (File.Exists(pySetup)) File.Delete(pySetup);
                                using (var wc = new WebClient())
                                {
                                    wc.Headers.Add("User-Agent", "NotaSetup/2.0");
                                    wc.DownloadFile(u, pySetup);
                                }
                                if (File.Exists(pySetup) && new FileInfo(pySetup).Length > 10 * 1024 * 1024)
                                {
                                    ready = true;
                                    break;
                                }
                            }
                            catch (Exception dlEx) { lastDlErr = dlEx.Message; }
                        }
                        if (!ready) throw new Exception("Python 3.12 下载失败，请检查网络连接：" + lastDlErr);
                    }
                    Log("2/3 正在本地静默安装 Python 3.12（约 15-30 秒）...", 60);
                    var r = RunCmd(pySetup, "/quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_doc=0 Include_tcltk=0 Include_launcher=0", 300000);
                    try { if (File.Exists(pySetup)) File.Delete(pySetup); } catch { }
                    if (r.Item1 != 0) throw new Exception("Python 安装失败: " + r.Item2);
                    pythonExe = FindPythonExe();
                    if (string.IsNullOrEmpty(pythonExe))
                    {
                        string defPy = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"Programs\Python\Python312\python.exe");
                        if (File.Exists(defPy)) pythonExe = defPy;
                    }
                    if (string.IsNullOrEmpty(pythonExe)) throw new Exception("未找到刚安装的 python.exe");
                    Log("✓ Python 3.12 本地安装完成", 68);
                }

                runtimePython = pythonExe;
                if (!hasAllDeps)
                {
                    // Create an isolated virtual environment so Nota NEVER conflicts with other IDEs / Conda / global packages!
                    string venvDir = Path.Combine(targetDir, ".venv");
                    string venvPy = Path.Combine(venvDir, @"Scripts\python.exe");
                    if (!File.Exists(venvPy))
                    {
                        Log("2/3 正在创建 Nota 独立运行环境...", 71);
                        var vr = RunCmd(pythonExe, "-m venv \"" + venvDir + "\"", 120000);
                        if (vr.Item1 == 0 && File.Exists(venvPy)) runtimePython = venvPy;
                    }
                    else
                    {
                        runtimePython = venvPy;
                    }

                    // Step 2a: Install lightweight CPU-only PyTorch (~180 MB instead of 3.0 GB CUDA!) -> 15x faster!
                    Log("2/3 正在安装轻量 CPU 版推理引擎（约 180 MB，告别 3GB 慢下载）...", 75);
                    string[] torchIndexes = new string[] {
                        "https://mirrors.aliyun.com/pytorch-wheels/cpu",
                        "https://mirror.nju.edu.cn/pytorch/whl/cpu",
                        "https://download.pytorch.org/whl/cpu"
                    };
                    Tuple<int, string> rTorch = Tuple.Create(-1, "");
                    var hasTorch = RunCmd(runtimePython, "-c \"import torch\"", 15000);
                    if (hasTorch.Item1 != 0)
                    {
                        foreach (var idxUrl in torchIndexes)
                        {
                            rTorch = RunCmd(runtimePython, "-m pip install --no-cache-dir --prefer-binary --no-warn-script-location --timeout 60 --retries 3 torch --index-url " + idxUrl, 360000, true);
                            if (rTorch.Item1 == 0) break;
                        }
                    }

                    // Step 2b: Install lightweight core UI & OMR packages (no torchvision, no CUDA!) with multi-mirror fallback
                    Log("2/3 正在安装识谱与界面核心组件（约 90 MB）...", 84);
                    string pkgs = "pywebview opencv-python-headless pillow pymupdf onnxruntime homr rapidocr-onnxruntime numpy";
                    string[] pipMirrors = new string[] {
                        "-i https://pypi.tuna.tsinghua.edu.cn/simple",
                        "-i https://mirrors.aliyun.com/pypi/simple",
                        ""
                    };
                    Tuple<int, string> r = Tuple.Create(-1, "");
                    foreach (var mir in pipMirrors)
                    {
                        r = RunCmd(runtimePython, "-m pip install --no-cache-dir --prefer-binary --no-warn-script-location --timeout 60 --retries 3 " + mir + " " + pkgs, 360000, true);
                        if (r.Item1 == 0) break;
                    }
                    var chk = RunCmd(runtimePython, "-c \"import webview, cv2, torch, fitz, homr, rapidocr_onnxruntime\"", 20000);
                    if (chk.Item1 != 0)
                    {
                        string rawOut = (rTorch.Item2 + "\n" + r.Item2).Trim();
                        string errTail = rawOut.Length > 450 ? rawOut.Substring(rawOut.Length - 450) : rawOut;
                        throw new Exception("运行依赖安装验证失败：\n" + chk.Item2 + "\n\npip 输出：\n" + errTail);
                    }
                    Log("✓ 运行依赖安装并验证完成", 92);
                }
                else
                {
                    Log("2/3 本机 Python 与依赖已就绪，跳过环境安装", 85);
                }

                // Pin the EXACT verified python.exe path so Nota.exe ALWAYS launches the right interpreter!
                try { File.WriteAllText(Path.Combine(targetDir, "python_path.txt"), runtimePython, System.Text.Encoding.UTF8); } catch { }

                // Pre-download homr ONNX weights via fast China GitHub mirrors so first recognition never stalls/times out!
                Log("2/3 正在检查并预置 AI 识谱引擎权重（国内镜像加速）...", 93);
                string trainDirEsc = Path.Combine(targetDir, "train").Replace("\\", "\\\\");
                RunCmd(runtimePython, "-c \"import sys; sys.path.insert(0, '" + trainDirEsc + "'); from hybrid_omr import ensure_homr_weights; ensure_homr_weights(False)\"", 300000, true);
                } // end online fallback

                Log("2/2 正在创建快捷方式并注册控制面板卸载信息...", 95);
                string exePath = Path.Combine(targetDir, "Nota.exe");
                string icoPath = Path.Combine(targetDir, "nota.ico");
                string uninstPath = Path.Combine(targetDir, "Uninstall.exe");
                if (chkDesktop.Checked)
                    CreateShortcut(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Nota.lnk"), exePath, targetDir, icoPath);
                if (chkStartMenu.Checked)
                    CreateShortcut(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Nota.lnk"), exePath, targetDir, icoPath);
                RegisterUninstallEntry(targetDir, icoPath, uninstPath);
                try { File.WriteAllText(Path.Combine(targetDir, ".first_run"), "1"); } catch { }
                // Force fresh login after every installation (clears old sessions without touching saved scores or accounts)
                try
                {
                    string ud = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "Nota", "userdata");
                    Directory.CreateDirectory(ud);
                    File.WriteAllText(Path.Combine(ud, ".force_relogin"), "1");
                }
                catch { }
                Log("✓ 全部安装步骤已完成！（已注册到 Windows 控制面板 / 应用列表）", 100);
            });
            ShowStep(4);
        }
        catch (Exception ex)
        {
            MessageBox.Show("安装过程出现错误：\n" + ex.Message, "Nota 安装向导", MessageBoxButtons.OK, MessageBoxIcon.Error);
            btnCancel.Enabled = true;
        }
    }

    void RegisterUninstallEntry(string installDir, string icoPath, string uninstPath)
    {
        try
        {
            using (var key = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\Nota"))
            {
                if (key == null) return;
                key.SetValue("DisplayName", "Nota");
                key.SetValue("DisplayVersion", "2.0.0");
                key.SetValue("Publisher", "小面包有限公司");
                key.SetValue("DisplayIcon", icoPath);
                key.SetValue("InstallLocation", installDir);
                key.SetValue("UninstallString", "\"" + uninstPath + "\"");
                key.SetValue("QuietUninstallString", "\"" + uninstPath + "\"");
                key.SetValue("EstimatedSize", 10240, RegistryValueKind.DWord);
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            }
        }
        catch { }
    }

    void CreateShortcut(string lnkPath, string targetExe, string workDir, string icoPath)
    {
        try
        {
            Type t = Type.GetTypeFromProgID("WScript.Shell");
            dynamic shell = Activator.CreateInstance(t);
            dynamic sc = shell.CreateShortcut(lnkPath);
            sc.TargetPath = targetExe;
            sc.WorkingDirectory = workDir;
            sc.Description = "Nota · 五线谱转简谱工作站";
            if (File.Exists(icoPath)) sc.IconLocation = icoPath + ",0";
            sc.Save();
        }
        catch { }
    }
}
