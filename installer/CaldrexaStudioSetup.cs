// Copyright © 2026 Caldrexa. All rights reserved.
// Proprietary and confidential software.
// Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Caldrexa Studio Setup")]
[assembly: AssemblyDescription("Caldrexa Studio Proprietary Installer")]
[assembly: AssemblyProduct("Caldrexa Studio")]
[assembly: AssemblyCompany("Caldrexa")]
[assembly: AssemblyCopyright("Copyright © 2026 Caldrexa. All rights reserved.")]
[assembly: AssemblyVersion("1.0.0.0")]

namespace CaldrexaSetup
{
    public class RoundedProgressBar : Control
    {
        private int _value = 0;
        public int Value
        {
            get { return _value; }
            set { _value = Math.Max(0, Math.Min(100, value)); Invalidate(); }
        }

        public RoundedProgressBar()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer, true);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            var rect = new Rectangle(0, 0, Width - 1, Height - 1);
            int r = Height - 2;

            using (var bgPath = CreateRoundRect(rect, r))
            using (var bgBrush = new SolidBrush(Color.FromArgb(228, 228, 231)))
            {
                g.FillPath(bgBrush, bgPath);
            }

            if (_value > 0)
            {
                int fillW = Math.Max(Height, (int)((Width - 1) * (_value / 100.0)));
                var fillRect = new Rectangle(0, 0, Math.Min(Width - 1, fillW), Height - 1);
                using (var fillPath = CreateRoundRect(fillRect, r))
                using (var grad = new LinearGradientBrush(fillRect, Color.FromArgb(24, 24, 27), Color.FromArgb(63, 63, 70), LinearGradientMode.Horizontal))
                {
                    g.FillPath(grad, fillPath);
                }
            }
        }

        private static GraphicsPath CreateRoundRect(Rectangle b, int r)
        {
            var p = new GraphicsPath();
            int d = Math.Max(2, r);
            p.AddArc(b.X, b.Y, d, d, 180, 90);
            p.AddArc(b.Right - d, b.Y, d, d, 270, 90);
            p.AddArc(b.Right - d, b.Bottom - d, d, d, 0, 90);
            p.AddArc(b.X, b.Bottom - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }
    }

    public class ModernButton : Button
    {
        private bool _hover = false;
        public Color NormalBack { get; set; }
        public Color HoverBack { get; set; }
        public Color DisabledBack { get; set; }
        public Color DisabledFore { get; set; }
        public Color BorderCol { get; set; }
        public int Radius { get; set; }

        public ModernButton()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer, true);
            FlatStyle = FlatStyle.Flat;
            FlatAppearance.BorderSize = 0;
            Radius = 10;
            NormalBack = Color.FromArgb(24, 24, 27);
            HoverBack = Color.FromArgb(39, 39, 42);
            DisabledBack = Color.FromArgb(228, 228, 231);
            DisabledFore = Color.FromArgb(113, 113, 122);
            BorderCol = Color.Transparent;
            Cursor = Cursors.Hand;
        }

        protected override void OnMouseEnter(EventArgs e) { _hover = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { _hover = false; Invalidate(); base.OnMouseLeave(e); }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.Clear(Parent != null ? Parent.BackColor : Color.White);

            var rect = new Rectangle(0, 0, Width - 1, Height - 1);
            Color bg = !Enabled ? DisabledBack : (_hover ? HoverBack : NormalBack);
            Color fg = !Enabled ? DisabledFore : ForeColor;

            using (var path = new GraphicsPath())
            {
                int d = Radius * 2;
                path.AddArc(rect.X, rect.Y, d, d, 180, 90);
                path.AddArc(rect.Right - d, rect.Y, d, d, 270, 90);
                path.AddArc(rect.Right - d, rect.Bottom - d, d, d, 0, 90);
                path.AddArc(rect.X, rect.Bottom - d, d, d, 90, 90);
                path.CloseFigure();

                using (var br = new SolidBrush(bg)) g.FillPath(br, path);
                if (BorderCol != Color.Transparent)
                {
                    using (var pen = new Pen(BorderCol, 1f)) g.DrawPath(pen, path);
                }
            }

            TextRenderer.DrawText(g, Text, Font, rect, fg, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
        }
    }

    public class SetupForm : Form
    {
        private const string PayloadResourceName = "CaldrexaStudioPayload.zip";
        private string _installDir = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "CaldrexaStudio"
        );

        private RoundedProgressBar _progress;
        private Label _statusLbl;
        private Label _pctLbl;
        private Label _pathValLbl;
        private CheckBox _chkDesktop;
        private CheckBox _chkStartMenu;
        private CheckBox _chkLaunch;
        private ModernButton _btnInstall;
        private ModernButton _btnCancel;
        private ModernButton _btnBrowse;
        private bool _isInstalling = false;
        private readonly bool _silent;
        private Point _dragStart;
        private bool _dragging = false;

        public SetupForm(bool silent = false, string installDir = null)
        {
            _silent = silent;
            if (!string.IsNullOrWhiteSpace(installDir))
                _installDir = Path.GetFullPath(installDir);
            Text = "Caldrexa Studio Setup";
            AutoScaleMode = AutoScaleMode.Dpi;
            ClientSize = new Size(560, 410);
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(250, 250, 250);
            Font = new Font("Segoe UI", 9.5f);
            SetStyle(ControlStyles.OptimizedDoubleBuffer, true);

            Icon appIcon = null;
            try { appIcon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); Icon = appIcon; } catch { }

            // Outer subtle border
            Paint += (s, e) =>
            {
                using (var pen = new Pen(Color.FromArgb(228, 228, 231), 1))
                {
                    e.Graphics.DrawRectangle(pen, 0, 0, ClientSize.Width - 1, ClientSize.Height - 1);
                }
            };

            // Top hero header
            var header = new Panel
            {
                Location = new Point(1, 1),
                Size = new Size(558, 104),
                BackColor = Color.FromArgb(15, 15, 18)
            };
            header.Paint += (s, e) =>
            {
                var g = e.Graphics;
                g.SmoothingMode = SmoothingMode.AntiAlias;
                using (var grad = new LinearGradientBrush(header.ClientRectangle, Color.FromArgb(15, 15, 18), Color.FromArgb(32, 32, 38), 15f))
                {
                    g.FillRectangle(grad, header.ClientRectangle);
                }
                if (appIcon != null)
                {
                    g.DrawIcon(appIcon, new Rectangle(24, 28, 44, 44));
                }
            };
            header.MouseDown += (s, e) => { if (e.Button == MouseButtons.Left) { _dragging = true; _dragStart = e.Location; } };
            header.MouseMove += (s, e) => { if (_dragging) { Location = new Point(Left + e.X - _dragStart.X, Top + e.Y - _dragStart.Y); } };
            header.MouseUp += (s, e) => { _dragging = false; };

            var title = new Label
            {
                Text = "Caldrexa Studio",
                BackColor = Color.Transparent,
                ForeColor = Color.White,
                Font = new Font("Segoe UI", 16.5f, FontStyle.Bold),
                AutoSize = true,
                Location = new Point(82, 24)
            };
            var sub = new Label
            {
                Text = "Geospatial AI & Real-Time GIS Studio  •  v1.0.0",
                UseMnemonic = false,
                BackColor = Color.Transparent,
                ForeColor = Color.FromArgb(161, 161, 170),
                Font = new Font("Segoe UI", 9f),
                AutoSize = true,
                Location = new Point(84, 56)
            };

            var btnMin = new Label
            {
                Text = "—",
                BackColor = Color.Transparent,
                ForeColor = Color.FromArgb(161, 161, 170),
                Font = new Font("Segoe UI", 10f, FontStyle.Bold),
                TextAlign = ContentAlignment.MiddleCenter,
                Size = new Size(32, 28),
                Location = new Point(490, 8),
                Cursor = Cursors.Hand
            };
            btnMin.Click += (s, e) => { WindowState = FormWindowState.Minimized; };
            btnMin.MouseEnter += (s, e) => { btnMin.ForeColor = Color.White; };
            btnMin.MouseLeave += (s, e) => { btnMin.ForeColor = Color.FromArgb(161, 161, 170); };

            var btnClose = new Label
            {
                Text = "✕",
                BackColor = Color.Transparent,
                ForeColor = Color.FromArgb(161, 161, 170),
                Font = new Font("Segoe UI", 10f, FontStyle.Bold),
                TextAlign = ContentAlignment.MiddleCenter,
                Size = new Size(32, 28),
                Location = new Point(522, 8),
                Cursor = Cursors.Hand
            };
            btnClose.Click += (s, e) =>
            {
                if (_isInstalling) return;
                Close();
            };
            btnClose.MouseEnter += (s, e) => { btnClose.ForeColor = Color.FromArgb(255, 140, 140); };
            btnClose.MouseLeave += (s, e) => { btnClose.ForeColor = Color.FromArgb(161, 161, 170); };

            header.Controls.Add(title);
            header.Controls.Add(sub);
            header.Controls.Add(btnMin);
            header.Controls.Add(btnClose);
            Controls.Add(header);

            // Install path card
            var pathCard = new Panel
            {
                Location = new Point(26, 124),
                Size = new Size(508, 54),
                BackColor = Color.White
            };
            pathCard.Paint += (s, e) =>
            {
                using (var pen = new Pen(Color.FromArgb(228, 228, 231), 1))
                {
                    e.Graphics.DrawRectangle(pen, 0, 0, pathCard.Width - 1, pathCard.Height - 1);
                }
            };
            var pathHead = new Label
            {
                Text = "INSTALL LOCATION",
                ForeColor = Color.FromArgb(113, 113, 122),
                Font = new Font("Segoe UI", 7.5f, FontStyle.Bold),
                AutoSize = true,
                Location = new Point(14, 9)
            };
            _pathValLbl = new Label
            {
                Text = _installDir,
                UseMnemonic = false,
                AutoEllipsis = true,
                ForeColor = Color.FromArgb(24, 24, 27),
                Font = new Font("Segoe UI", 9f),
                AutoSize = false,
                Size = new Size(392, 20),
                Location = new Point(14, 27)
            };
            _btnBrowse = new ModernButton
            {
                Text = "Change",
                Size = new Size(78, 28),
                Location = new Point(416, 13),
                NormalBack = Color.FromArgb(244, 244, 245),
                HoverBack = Color.FromArgb(228, 228, 231),
                ForeColor = Color.FromArgb(24, 24, 27),
                BorderCol = Color.FromArgb(212, 212, 216),
                Font = new Font("Segoe UI", 8.5f, FontStyle.Bold),
                Radius = 6
            };
            _btnBrowse.Click += (s, e) =>
            {
                using (var fbd = new FolderBrowserDialog { Description = "Select installation folder for Caldrexa Studio", SelectedPath = _installDir })
                {
                    if (fbd.ShowDialog() == DialogResult.OK && !string.IsNullOrWhiteSpace(fbd.SelectedPath))
                    {
                        _installDir = fbd.SelectedPath.EndsWith("CaldrexaStudio", StringComparison.OrdinalIgnoreCase)
                            ? fbd.SelectedPath
                            : Path.Combine(fbd.SelectedPath, "CaldrexaStudio");
                        _pathValLbl.Text = _installDir;
                    }
                }
            };
            pathCard.Controls.Add(pathHead);
            pathCard.Controls.Add(_pathValLbl);
            pathCard.Controls.Add(_btnBrowse);
            Controls.Add(pathCard);

            // Options
            _chkDesktop = new CheckBox
            {
                Text = "Create Desktop shortcut icon",
                Checked = true,
                ForeColor = Color.FromArgb(40, 44, 38),
                AutoSize = true,
                Location = new Point(28, 194)
            };
            _chkStartMenu = new CheckBox
            {
                Text = "Add to Windows Start Menu",
                Checked = true,
                ForeColor = Color.FromArgb(40, 44, 38),
                AutoSize = true,
                Location = new Point(28, 222)
            };
            _chkLaunch = new CheckBox
            {
                Text = "Launch Caldrexa Studio automatically after setup",
                Checked = true,
                ForeColor = Color.FromArgb(40, 44, 38),
                AutoSize = true,
                Location = new Point(28, 250)
            };
            Controls.Add(_chkDesktop);
            Controls.Add(_chkStartMenu);
            Controls.Add(_chkLaunch);

            // Status & Percentage row
            _statusLbl = new Label
            {
                Text = "Ready to install the latest Caldrexa Studio release.",
                UseMnemonic = false,
                AutoEllipsis = true,
                ForeColor = Color.FromArgb(82, 82, 91),
                Font = new Font("Segoe UI", 9f),
                AutoSize = false,
                Size = new Size(430, 20),
                Location = new Point(26, 290)
            };
            _pctLbl = new Label
            {
                Text = "0%",
                ForeColor = Color.FromArgb(24, 24, 27),
                Font = new Font("Segoe UI", 9f, FontStyle.Bold),
                TextAlign = ContentAlignment.MiddleRight,
                AutoSize = false,
                Size = new Size(70, 20),
                Location = new Point(464, 290)
            };
            Controls.Add(_statusLbl);
            Controls.Add(_pctLbl);

            _progress = new RoundedProgressBar
            {
                Location = new Point(26, 316),
                Size = new Size(508, 12),
                Value = 0
            };
            Controls.Add(_progress);

            // Action Buttons
            _btnInstall = new ModernButton
            {
                Text = "Install Caldrexa Studio",
                Size = new Size(190, 38),
                Location = new Point(234, 350),
                NormalBack = Color.FromArgb(24, 24, 27),
                HoverBack = Color.FromArgb(39, 39, 42),
                ForeColor = Color.White,
                Font = new Font("Segoe UI", 9.5f, FontStyle.Bold),
                Radius = 9
            };
            _btnInstall.Click += OnInstallClick;

            _btnCancel = new ModernButton
            {
                Text = "Cancel",
                Size = new Size(100, 38),
                Location = new Point(434, 350),
                NormalBack = Color.White,
                HoverBack = Color.FromArgb(244, 244, 245),
                ForeColor = Color.FromArgb(39, 39, 42),
                BorderCol = Color.FromArgb(212, 212, 216),
                Font = new Font("Segoe UI", 9.5f),
                Radius = 9
            };
            _btnCancel.Click += (s, e) =>
            {
                if (_isInstalling) return;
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
            _btnInstall.Text = "Installing...";
            _btnCancel.Enabled = false;
            _btnBrowse.Enabled = false;
            _chkDesktop.Enabled = false;
            _chkStartMenu.Enabled = false;

            string zipPath = Path.Combine(Path.GetTempPath(), "CaldrexaStudio-win64-" + Guid.NewGuid().ToString("N") + ".zip");
            try
            {
                _statusLbl.Text = "Preparing bundled Caldrexa Studio runtime...";
                using (Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream(PayloadResourceName))
                {
                    if (payload == null)
                        throw new InvalidDataException("The Caldrexa Studio runtime is missing from this installer.");
                    long totalBytes = payload.CanSeek ? payload.Length : 0;
                    long copiedBytes = 0;
                    byte[] buffer = new byte[1024 * 1024];
                    using (FileStream output = new FileStream(zipPath, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                    {
                        int read;
                        while ((read = await payload.ReadAsync(buffer, 0, buffer.Length)) > 0)
                        {
                            await output.WriteAsync(buffer, 0, read);
                            copiedBytes += read;
                            if (totalBytes > 0)
                            {
                                int pct = 5 + (int)(copiedBytes * 70L / totalBytes);
                                _progress.Value = Math.Min(75, pct);
                                _pctLbl.Text = _progress.Value + "%";
                                _statusLbl.Text = string.Format("Preparing bundled runtime... {0:F1} MB / {1:F1} MB",
                                    copiedBytes / (1024.0 * 1024.0), totalBytes / (1024.0 * 1024.0));
                            }
                        }
                        await output.FlushAsync();
                    }
                }

                _statusLbl.Text = "Extracting fast desktop runtime...";
                _progress.Value = 78;
                _pctLbl.Text = "78%";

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

                _progress.Value = 94;
                _pctLbl.Text = "94%";
                _statusLbl.Text = "Creating Desktop & Start Menu shortcuts...";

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
                _pctLbl.Text = "100%";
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
                _btnInstall.Text = "Install Caldrexa Studio";
                _btnCancel.Enabled = true;
                _btnBrowse.Enabled = true;
                _chkDesktop.Enabled = true;
                _chkStartMenu.Enabled = true;
                _statusLbl.Text = "Setup failed: " + ex.Message;
                try { if (File.Exists(zipPath)) File.Delete(zipPath); } catch { }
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
            string uninstVbs = Path.Combine(_installDir, "uninstall.vbs");
            string deskLink = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Caldrexa Studio.lnk");
            string smDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Caldrexa Studio");
            File.WriteAllText(uninstVbs, string.Join("\r\n", new[]
            {
                "Dim fso, installDir",
                "Set fso = CreateObject(\"Scripting.FileSystemObject\")",
                "installDir = \"" + _installDir.Replace("\"", "\"\"") + "\"",
                "WScript.Sleep 2000",
                "If fso.FolderExists(installDir) Then fso.DeleteFolder installDir, True"
            }));
            File.WriteAllText(uninstCmd, string.Join("\r\n", new[]
            {
                "@echo off",
                "taskkill /F /IM CaldrexaStudio.exe >nul 2>&1",
                "del /F /Q \"" + deskLink + "\" >nul 2>&1",
                "rmdir /S /Q \"" + smDir + "\" >nul 2>&1",
                "reg delete \"HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\CaldrexaStudio\" /f >nul 2>&1",
                "start \"\" wscript.exe //B //NoLogo \"" + uninstVbs + "\""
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
            string installDir = null;
            if (args != null)
            {
                for (int i = 0; i < args.Length; i++)
                {
                    string a = args[i];
                    if (string.Equals(a, "/silent", StringComparison.OrdinalIgnoreCase) ||
                        string.Equals(a, "--silent", StringComparison.OrdinalIgnoreCase))
                        silent = true;
                    else if ((string.Equals(a, "--install-dir", StringComparison.OrdinalIgnoreCase) ||
                              string.Equals(a, "/install-dir", StringComparison.OrdinalIgnoreCase)) && i + 1 < args.Length)
                        installDir = args[++i];
                }
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new SetupForm(silent, installDir));
        }
    }
}
