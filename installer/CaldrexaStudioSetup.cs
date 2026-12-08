using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Caldrexa Studio Setup")]
[assembly: AssemblyProduct("Caldrexa Studio")]
[assembly: AssemblyCompany("Caldrexa")]
[assembly: AssemblyVersion("1.0.0.0")]

namespace CaldrexaSetup
{
    public class SetupForm : Form
    {
        private const string DownloadUrl = "https://github.com/sutharprin098/Caldrexa-Releases/releases/download/v1.0.0/CaldrexaStudio-win64.zip";
        private readonly string _installDir = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "CaldrexaStudio"
        );

        private ProgressBar _progress;
        private Label _statusLbl;
        private CheckBox _chkDesktop;
        private CheckBox _chkStartMenu;
        private CheckBox _chkLaunch;
        private Button _btnInstall;
        private Button _btnCancel;
        private WebClient _wc;
        private bool _isInstalling = false;
        private readonly bool _silent;

        public SetupForm(bool silent = false)
        {
            _silent = silent;
            Text = "Caldrexa Studio Setup";
            AutoScaleMode = AutoScaleMode.Dpi;
            ClientSize = new Size(520, 340);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(247, 248, 245);
            Font = new Font("Segoe UI", 9.5f);

            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            var header = new Panel
            {
                Dock = DockStyle.Top,
                Height = 82,
                BackColor = Color.FromArgb(19, 42, 28),
                Padding = new Padding(20, 14, 20, 12)
            };

            var title = new Label
            {
                Text = "Caldrexa Studio",
                ForeColor = Color.White,
                Font = new Font("Segoe UI", 16f, FontStyle.Bold),
                AutoSize = true,
                Location = new Point(22, 14)
            };
            var sub = new Label
            {
                Text = "Fast Desktop GIS & Geospatial AI Studio  •  v1.0.0",
                UseMnemonic = false,
                ForeColor = Color.FromArgb(168, 219, 145),
                Font = new Font("Segoe UI", 9f),
                AutoSize = true,
                Location = new Point(24, 48)
            };
            header.Controls.Add(title);
            header.Controls.Add(sub);
            Controls.Add(header);

            var pathLbl = new Label
            {
                Text = "Install folder: " + _installDir,
                UseMnemonic = false,
                AutoEllipsis = true,
                ForeColor = Color.FromArgb(90, 95, 88),
                Font = new Font("Segoe UI", 8.5f),
                AutoSize = false,
                Size = new Size(472, 20),
                Location = new Point(24, 98)
            };
            Controls.Add(pathLbl);

            _chkDesktop = new CheckBox
            {
                Text = "Create Desktop Shortcut (with Caldrexa Icon)",
                Checked = true,
                AutoSize = true,
                Location = new Point(24, 126)
            };
            _chkStartMenu = new CheckBox
            {
                Text = "Create Start Menu Shortcut",
                Checked = true,
                AutoSize = true,
                Location = new Point(24, 152)
            };
            _chkLaunch = new CheckBox
            {
                Text = "Launch Caldrexa Studio when setup finishes",
                Checked = true,
                AutoSize = true,
                Location = new Point(24, 178)
            };
            Controls.Add(_chkDesktop);
            Controls.Add(_chkStartMenu);
            Controls.Add(_chkLaunch);

            _statusLbl = new Label
            {
                Text = "Click Install Now to download & set up Caldrexa Studio (~220 MB).",
                UseMnemonic = false,
                AutoEllipsis = true,
                ForeColor = Color.FromArgb(38, 35, 35),
                AutoSize = false,
                Size = new Size(472, 22),
                Location = new Point(24, 214)
            };
            Controls.Add(_statusLbl);

            _progress = new ProgressBar
            {
                Location = new Point(24, 242),
                Size = new Size(472, 22),
                Minimum = 0,
                Maximum = 100,
                Style = ProgressBarStyle.Continuous
            };
            Controls.Add(_progress);

            _btnInstall = new Button
            {
                Text = "Install Now",
                Size = new Size(135, 36),
                Location = new Point(250, 282),
                BackColor = Color.FromArgb(19, 42, 28),
                ForeColor = Color.White,
                FlatStyle = FlatStyle.Flat,
                Font = new Font("Segoe UI", 9.5f, FontStyle.Bold),
                Cursor = Cursors.Hand
            };
            _btnInstall.FlatAppearance.BorderSize = 0;
            _btnInstall.Click += OnInstallClick;

            _btnCancel = new Button
            {
                Text = "Cancel",
                Size = new Size(100, 36),
                Location = new Point(396, 282),
                BackColor = Color.FromArgb(228, 230, 225),
                ForeColor = Color.FromArgb(38, 35, 35),
                FlatStyle = FlatStyle.Flat,
                Cursor = Cursors.Hand
            };
            _btnCancel.FlatAppearance.BorderSize = 0;
            _btnCancel.Click += (s, e) =>
            {
                if (_wc != null && _wc.IsBusy) _wc.CancelAsync();
                Close();
            };

            Controls.Add(_btnInstall);
            Controls.Add(_btnCancel);

            if (_silent)
            {
                Shown += (s, e) => OnInstallClick(this, EventArgs.Empty);
            }
        }

        private async void OnInstallClick(object sender, EventArgs e)
        {
            if (_isInstalling) return;
            _isInstalling = true;
            _btnInstall.Enabled = false;
            _chkDesktop.Enabled = false;
            _chkStartMenu.Enabled = false;

            string zipPath = Path.Combine(Path.GetTempPath(), "CaldrexaStudio-win64.zip");
            try
            {
                ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12 | (SecurityProtocolType)3072;
                _statusLbl.Text = "Connecting to Caldrexa release server...";

                using (_wc = new WebClient())
                {
                    _wc.Headers.Add("User-Agent", "CaldrexaStudioSetup/1.0");
                    _wc.DownloadProgressChanged += (s, ev) =>
                    {
                        double mbDone = ev.BytesReceived / (1024.0 * 1024.0);
                        double mbTotal = ev.TotalBytesToReceive > 0 ? ev.TotalBytesToReceive / (1024.0 * 1024.0) : 0;
                        _progress.Value = Math.Min(85, (int)(ev.ProgressPercentage * 0.85));
                        _statusLbl.Text = mbTotal > 0
                            ? string.Format("Downloading Caldrexa Studio... {0:F1} MB / {1:F1} MB ({2}%)", mbDone, mbTotal, ev.ProgressPercentage)
                            : string.Format("Downloading Caldrexa Studio... {0:F1} MB", mbDone);
                    };
                    await _wc.DownloadFileTaskAsync(new Uri(DownloadUrl), zipPath);
                }

                _statusLbl.Text = "Preparing fast installation folder...";
                _progress.Value = 88;

                await Task.Run(() =>
                {
                    foreach (var proc in Process.GetProcessesByName("CaldrexaStudio"))
                    {
                        try { proc.Kill(); proc.WaitForExit(3000); } catch { }
                    }

                    if (Directory.Exists(_installDir))
                    {
                        try { Directory.Delete(_installDir, true); } catch { }
                    }
                    Directory.CreateDirectory(_installDir);
                    ZipFile.ExtractToDirectory(zipPath, _installDir);
                });

                _progress.Value = 96;
                _statusLbl.Text = "Adding Desktop & Start Menu icons...";

                string exePath = Path.Combine(_installDir, "CaldrexaStudio.exe");
                if (!File.Exists(exePath))
                {
                    throw new FileNotFoundException("CaldrexaStudio.exe not found after extraction.", exePath);
                }

                if (_chkDesktop.Checked)
                {
                    string deskLink = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Caldrexa Studio.lnk");
                    CreateShortcut(deskLink, exePath, _installDir, "Caldrexa Studio — Geospatial AI & GIS");
                }
                if (_chkStartMenu.Checked)
                {
                    string smDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Caldrexa Studio");
                    Directory.CreateDirectory(smDir);
                    CreateShortcut(Path.Combine(smDir, "Caldrexa Studio.lnk"), exePath, _installDir, "Caldrexa Studio — Geospatial AI & GIS");
                }

                RegisterUninstaller(exePath);
                try { File.Delete(zipPath); } catch { }

                _progress.Value = 100;
                _statusLbl.Text = "Installation complete! Launching Caldrexa Studio...";

                if (_silent)
                {
                    File.WriteAllText(Path.Combine(Path.GetTempPath(), "CaldrexaSetup.log"), "OK: Installed to " + _installDir);
                }
                else if (_chkLaunch.Checked)
                {
                    Process.Start(new ProcessStartInfo(exePath) { WorkingDirectory = _installDir, UseShellExecute = true });
                }
                else
                {
                    MessageBox.Show("Caldrexa Studio installed successfully!", "Caldrexa Studio Setup", MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
                Close();
            }
            catch (Exception ex)
            {
                try { File.WriteAllText(Path.Combine(Path.GetTempPath(), "CaldrexaSetup.log"), "ERR: " + ex.ToString()); } catch { }
                _isInstalling = false;
                _btnInstall.Enabled = true;
                _chkDesktop.Enabled = true;
                _chkStartMenu.Enabled = true;
                _statusLbl.Text = "Setup failed: " + ex.Message;
                if (_silent)
                {
                    Environment.ExitCode = 1;
                    Close();
                }
                else
                {
                    MessageBox.Show("Installation error:\n" + ex.Message, "Caldrexa Studio Setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
            }
        }

        private static void CreateShortcut(string shortcutPath, string targetPath, string workDir, string desc)
        {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            object shell = Activator.CreateInstance(shellType);
            object shortcut = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { shortcutPath });
            Type scType = shortcut.GetType();
            scType.InvokeMember("TargetPath", BindingFlags.SetProperty, null, shortcut, new object[] { targetPath });
            scType.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, shortcut, new object[] { workDir });
            scType.InvokeMember("IconLocation", BindingFlags.SetProperty, null, shortcut, new object[] { targetPath + ",0" });
            scType.InvokeMember("Description", BindingFlags.SetProperty, null, shortcut, new object[] { desc });
            scType.InvokeMember("Save", BindingFlags.InvokeMethod, null, shortcut, null);
            Marshal.FinalReleaseComObject(shortcut);
            Marshal.FinalReleaseComObject(shell);
        }

        private void RegisterUninstaller(string exePath)
        {
            string uninstCmd = Path.Combine(_installDir, "uninstall.cmd");
            string deskLink = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Caldrexa Studio.lnk");
            string smDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Caldrexa Studio");
            File.WriteAllText(uninstCmd, string.Join("\r\n", new[]
            {
                "@echo off",
                "taskkill /F /IM CaldrexaStudio.exe >nul 2>&1",
                "del /F /Q \"" + deskLink + "\" >nul 2>&1",
                "rmdir /S /Q \"" + smDir + "\" >nul 2>&1",
                "reg delete \"HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\CaldrexaStudio\" /f >nul 2>&1",
                "start \"\" cmd /c \"timeout /t 2 >nul & rmdir /S /Q \\\"" + _installDir + "\\\"\""
            }));

            using (var key = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\CaldrexaStudio"))
            {
                key.SetValue("DisplayName", "Caldrexa Studio");
                key.SetValue("DisplayVersion", "1.0.0");
                key.SetValue("Publisher", "Caldrexa");
                key.SetValue("DisplayIcon", exePath + ",0");
                key.SetValue("InstallLocation", _installDir);
                key.SetValue("UninstallString", "\"" + uninstCmd + "\"");
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            }
        }

        [STAThread]
        public static void Main(string[] args)
        {
            bool silent = false;
            if (args != null)
            {
                foreach (var a in args)
                {
                    if (string.Equals(a, "/silent", StringComparison.OrdinalIgnoreCase) ||
                        string.Equals(a, "--silent", StringComparison.OrdinalIgnoreCase))
                        silent = true;
                }
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new SetupForm(silent));
        }
    }
}
