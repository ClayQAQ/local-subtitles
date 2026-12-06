using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Markup;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;

internal static class Entry
{
    internal static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    internal static string Quoted(string value) { return "\"" + value + "\""; }

    [STAThread]
    private static void Main(string[] args)
    {
        try
        {
            if (args.Length == 2 && args[0] == "--launch")
            {
                Process.Start(new ProcessStartInfo(Assembly.GetExecutingAssembly().Location,
                    Quoted(Path.GetFullPath(args[1]))) { UseShellExecute = false });
                return;
            }
            bool run = args.Length == 2 && (args[0] == "--run" || args[0] == "--run-accurate");
            string video = run ? args[1] : (args.Length == 1 ? args[0] : null);
            var app = new Application();
            var page = new SubtitleWindow(video, run);
            app.Run(page.Window);
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message, "本地字幕", MessageBoxButton.OK, MessageBoxImage.Error);
        }
    }
}

internal sealed class SubtitleWindow
{
    internal Window Window { get; private set; }
    private readonly Button choose, go, cancel, reveal;
    private readonly TextBlock fileName, fileInfo, state, activeLanguage;
    private readonly ComboBox languages;
    private readonly ProgressBar progress;
    private CancellationTokenSource active;
    private string videoPath, outputPath;
    private bool closeAfterStop;

    internal SubtitleWindow(string initialVideo, bool autoRun)
    {
        using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("MainWindow.xaml"))
            Window = (Window)XamlReader.Load(stream);
        using (var icon = System.Drawing.Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location))
            Window.Icon = Imaging.CreateBitmapSourceFromHIcon(icon.Handle, Int32Rect.Empty,
                System.Windows.Media.Imaging.BitmapSizeOptions.FromEmptyOptions());
        choose = Get<Button>("Choose"); go = Get<Button>("Go"); cancel = Get<Button>("Cancel");
        reveal = Get<Button>("Reveal"); fileName = Get<TextBlock>("FileName"); fileInfo = Get<TextBlock>("FileInfo");
        state = Get<TextBlock>("StateText"); languages = Get<ComboBox>("Languages"); progress = Get<ProgressBar>("Progress");
        activeLanguage = Get<TextBlock>("ActiveLanguage");
        languages.SelectionChanged += delegate { if (active == null && videoPath != null) SelectVideo(videoPath); };
        choose.Click += delegate { PickFile(); };
        go.Click += delegate { if (outputPath == null) Start(); else OpenVideo(); };
        cancel.Click += delegate { Stop(); };
        reveal.Click += delegate { RevealFile(); };
        Window.PreviewDragOver += delegate(object sender, DragEventArgs e)
        {
            e.Effects = active == null && e.Data.GetDataPresent(DataFormats.FileDrop)
                ? DragDropEffects.Copy : DragDropEffects.None;
            e.Handled = true;
        };
        Window.Drop += delegate(object sender, DragEventArgs e)
        {
            if (active != null || !e.Data.GetDataPresent(DataFormats.FileDrop)) return;
            var paths = (string[])e.Data.GetData(DataFormats.FileDrop);
            if (paths.Length == 1) SelectVideo(paths[0]);
            else Note("请一次选择一个视频。");
        };
        Window.Closing += delegate(object sender, CancelEventArgs e)
        {
            if (active == null) return;
            e.Cancel = true;
            closeAfterStop = true;
            Stop();
        };
        if (initialVideo != null)
        {
            SelectVideo(initialVideo);
            if (autoRun && videoPath != null)
                Window.ContentRendered += delegate { if (active == null && outputPath == null) Start(); };
        }
    }

    private T Get<T>(string name) where T : class { return (T)Window.FindName(name); }
    private void Note(string text) { state.Text = text; state.ToolTip = text; }

    private void PickFile()
    {
        var picker = new OpenFileDialog { Title = "选择视频",
            Filter = "视频文件|*.mp4;*.mkv;*.avi;*.mov;*.m4v;*.webm;*.wmv;*.ts;*.m2ts;*.mts;*.flv;*.mpg;*.mpeg;*.vob;*.mxf;*.3gp;*.asf;*.rm;*.rmvb;*.ogv|所有文件|*.*" };
        if (videoPath != null) picker.InitialDirectory = Path.GetDirectoryName(videoPath);
        if (picker.ShowDialog(Window) == true) SelectVideo(picker.FileName);
    }

    private void SelectVideo(string path)
    {
        if (!File.Exists(path)) { Note("请选择一个可以读取的视频文件。"); return; }
        videoPath = Path.GetFullPath(path);
        outputPath = null;
        fileName.Text = Path.GetFileName(videoPath);
        fileInfo.Text = Path.GetDirectoryName(videoPath);
        choose.ToolTip = videoPath + "\n点击更换视频";
        reveal.Visibility = Visibility.Collapsed;
        go.Content = "生成简体字幕"; go.IsEnabled = true;
        progress.Value = 0;
        Note("选择对白语言后，点击“生成简体字幕”。");
    }

    private async void Start()
    {
        if (active != null || videoPath == null) return;
        var current = new CancellationTokenSource();
        active = current;
        string selected = videoPath;
        var selectedLanguage = (ComboBoxItem)languages.SelectedItem;
        string language = (string)selectedLanguage.Tag;
        activeLanguage.Text = selectedLanguage.Content + "（更改前请取消生成）";
        languages.Visibility = Visibility.Collapsed;
        activeLanguage.Visibility = Visibility.Visible;
        choose.IsEnabled = go.IsEnabled = false;
        cancel.IsEnabled = true; cancel.Visibility = Visibility.Visible;
        progress.IsIndeterminate = true;
        Note("正在检查音轨和已有字幕…");
        try
        {
            string result = await Task.Run(() => RunWorker(selected, language, current.Token));
            outputPath = result;
            progress.IsIndeterminate = false; progress.Value = 100;
            go.Content = "播放视频";
            reveal.Visibility = Visibility.Visible;
            Note("字幕已就绪 · " + Path.GetFileName(result));
        }
        catch (OperationCanceledException) { progress.Value = 0; Note("已取消。可调整对白语言后重新生成。"); }
        catch (Exception ex)
        {
            progress.Value = 0; Note("生成未完成 · " + ex.Message);
            if (!closeAfterStop) MessageBox.Show(Window, ex.Message, "本地字幕", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
        finally
        {
            progress.IsIndeterminate = false;
            activeLanguage.Visibility = Visibility.Collapsed;
            languages.Visibility = Visibility.Visible;
            choose.IsEnabled = go.IsEnabled = true;
            cancel.Visibility = Visibility.Collapsed;
            active = null;
            current.Dispose();
            if (closeAfterStop) Window.Close();
        }
    }

    private void Stop()
    {
        if (active == null || active.IsCancellationRequested) return;
        cancel.IsEnabled = false;
        Note("正在取消…");
        active.Cancel();
    }

    private void ShowProgress(string line)
    {
        if (active == null || active.IsCancellationRequested) return;
        Note(line);
        Match percent = Regex.Match(line, @"^语音识别 (\d+)%$");
        Match fraction = Regex.Match(line, @"^翻译进度 (\d+)/(\d+)$");
        progress.IsIndeterminate = !percent.Success && !fraction.Success;
        if (percent.Success) progress.Value = int.Parse(percent.Groups[1].Value);
        if (fraction.Success) progress.Value = 100.0 * int.Parse(fraction.Groups[1].Value) / int.Parse(fraction.Groups[2].Value);
    }

    private string RunWorker(string video, string language, CancellationToken token)
    {
        var scratch = Directory.CreateDirectory(Path.Combine(Path.GetTempPath(), "LocalSubtitles-" + Guid.NewGuid().ToString("N")));
        try
        {
            var info = new ProcessStartInfo(Path.Combine(Entry.Root, "runtime", "python.exe"),
                "-X utf8 -u " + Entry.Quoted(Path.Combine(Entry.Root, "subtitles.py")) +
                " --wait-start --language " + language + " --quality accurate " + Entry.Quoted(video));
            info.WorkingDirectory = Entry.Root;
            info.UseShellExecute = false; info.CreateNoWindow = true;
            info.RedirectStandardInput = info.RedirectStandardOutput = info.RedirectStandardError = true;
            info.StandardOutputEncoding = info.StandardErrorEncoding = Encoding.UTF8;
            info.EnvironmentVariables["TEMP"] = info.EnvironmentVariables["TMP"] = scratch.FullName;
            using (var job = new ProcessJob())
            using (var process = Process.Start(info))
            {
                // The worker waits for a line before it can spawn FFmpeg, Whisper or the translator.
                try { job.Attach(process.Handle); }
                catch { if (!process.HasExited) process.Kill(); throw; }
                using (token.Register(job.Stop))
                {
                    token.ThrowIfCancellationRequested();
                    var errors = process.StandardError.ReadToEndAsync();
                    process.StandardInput.WriteLine("start"); process.StandardInput.Close();
                    string result = null, line;
                    var recent = new StringBuilder();
                    while ((line = process.StandardOutput.ReadLine()) != null)
                    {
                        if (line.StartsWith("RESULT\t", StringComparison.Ordinal)) { result = line.Substring(7); continue; }
                        if (recent.Length > 1500) recent.Remove(0, recent.Length - 900);
                        recent.AppendLine(line);
                        string message = line;
                        Window.Dispatcher.BeginInvoke(new Action(() => ShowProgress(message)));
                    }
                    process.WaitForExit();
                    string stderr = errors.GetAwaiter().GetResult().Trim();
                    token.ThrowIfCancellationRequested();
                    if (process.ExitCode != 0 || string.IsNullOrEmpty(result) || !File.Exists(result))
                    {
                        string message = recent.ToString().Trim();
                        if (!message.Contains("未完成") && stderr.Length > 0)
                            message += "\n" + stderr.Substring(Math.Max(0, stderr.Length - 800));
                        throw new InvalidOperationException(message.Length > 0 ? message : "字幕引擎未返回结果。");
                    }
                    return result;
                }
            }
        }
        catch
        {
            token.ThrowIfCancellationRequested();
            throw;
        }
        finally
        {
            for (int i = 0; i < 6; i++)
            {
                try { scratch.Delete(true); break; }
                catch (IOException) { Thread.Sleep(100); }
                catch (UnauthorizedAccessException) { Thread.Sleep(100); }
            }
        }
    }

    private void OpenVideo()
    {
        try { Process.Start(new ProcessStartInfo(videoPath) { UseShellExecute = true }); }
        catch (Exception ex) { Note("无法打开视频 · " + ex.Message); }
    }

    private void RevealFile()
    {
        try { Process.Start(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe"),
                "/select," + Entry.Quoted(outputPath)); }
        catch (Exception ex) { Note("无法打开文件夹 · " + ex.Message); }
    }
}

// One Windows job owns the worker and every inference subprocess it starts.
internal sealed class ProcessJob : IDisposable
{
    [StructLayout(LayoutKind.Sequential)]
    private struct BasicLimits
    {
        public long ProcessTime, JobTime;
        public uint Flags;
        public UIntPtr MinWorkingSet, MaxWorkingSet;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass, SchedulingClass;
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct ExtendedLimits
    {
        public BasicLimits Basic;
        public ulong ReadOps, WriteOps, OtherOps, ReadBytes, WriteBytes, OtherBytes;
        public UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory;
    }
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern SafeFileHandle CreateJobObject(IntPtr attributes, string name);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetInformationJobObject(SafeFileHandle handle, int kind, ref ExtendedLimits limits, int length);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(SafeFileHandle job, IntPtr process);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool TerminateJobObject(SafeFileHandle job, uint exitCode);
    private readonly SafeFileHandle handle;
    internal ProcessJob()
    {
        handle = CreateJobObject(IntPtr.Zero, null);
        if (handle.IsInvalid) throw new Win32Exception();
        var limits = new ExtendedLimits();
        limits.Basic.Flags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (!SetInformationJobObject(handle, 9, ref limits, Marshal.SizeOf(typeof(ExtendedLimits))))
        {
            var error = new Win32Exception();
            handle.Dispose(); throw error;
        }
    }
    internal void Attach(IntPtr process) { if (!AssignProcessToJobObject(handle, process)) throw new Win32Exception(); }
    internal void Stop() { TerminateJobObject(handle, 1); }
    public void Dispose() { handle.Dispose(); }
}
