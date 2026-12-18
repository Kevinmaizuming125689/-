using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Nota 卸载程序")]
[assembly: AssemblyCompany("小面包有限公司")]
[assembly: AssemblyProduct("Nota")]
[assembly: AssemblyCopyright("Copyright © 小面包有限公司 · Made by 小面包")]
[assembly: AssemblyVersion("2.0.0.0")]
[assembly: AssemblyFileVersion("2.0.0.0")]

static class NotaUninstaller
{
    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        string baseDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        var ans = MessageBox.Show(
            "确定要从电脑上完全卸载 Nota 吗？\n\n将移除以下内容：\n• 安装目录：" + baseDir + "\n• 桌面与开始菜单快捷方式\n• 控制面板卸载记录",
            "卸载 Nota",
            MessageBoxButtons.YesNo,
            MessageBoxIcon.Question
        );
        if (ans != DialogResult.Yes) return;

        try
        {
            // Close running Nota / pythonw if any
            foreach (var p in Process.GetProcessesByName("Nota"))
                try { p.Kill(); } catch { }

            string desk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Nota.lnk");
            string start = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Nota.lnk");
            if (File.Exists(desk)) File.Delete(desk);
            if (File.Exists(start)) File.Delete(start);

            try
            {
                Registry.CurrentUser.DeleteSubKeyTree(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\Nota", false);
            }
            catch { }

            // Delete install folder cleanly after this process exits (hidden, zero CMD popup)
            var psi = new ProcessStartInfo
            {
                FileName = "cmd.exe",
                Arguments = "/c ping 127.0.0.1 -n 2 > nul & rd /s /q \"" + baseDir + "\"",
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden
            };
            Process.Start(psi);

            MessageBox.Show("Nota 已成功卸载。", "卸载 Nota", MessageBoxButtons.OK, MessageBoxIcon.Information);
        }
        catch (Exception ex)
        {
            MessageBox.Show("卸载过程中出现错误：\n" + ex.Message, "卸载 Nota", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
