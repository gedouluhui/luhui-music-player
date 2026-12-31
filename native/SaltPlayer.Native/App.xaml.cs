using System.Security.Cryptography;
using System.Text;
using Microsoft.UI.Xaml;
using SaltPlayer.Native.Services;

namespace SaltPlayer.Native;

public partial class App : Application
{
    private Window? _window;
    private static Mutex? _instanceMutex;
    private static EventWaitHandle? _activateEvent;
    private static MainWindow? _mainWindow;
    private const string InstanceRoot = @"Global\LuHuiMusic.SingleInstance.";

    public App()
    {
        InitializeComponent();
        // 启动期崩溃（0xc000027b）没有托管栈可看；审计时把未处理异常落到 trace 里定位。
        UnhandledException += (_, e) =>
        {
            try
            {
                var root = Environment.GetEnvironmentVariable("SALTPLAYER_DATA");
                if (string.IsNullOrWhiteSpace(root))
                    root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                        "SaltPlayerPro");
                var logDir = Path.Combine(root, "logs");
                Directory.CreateDirectory(logDir);
                var path = Path.Combine(logDir, "native.log");
                if (File.Exists(path) && new FileInfo(path).Length > 1_000_000)
                    File.Move(path, path + ".1", overwrite: true);
                var ex = e.Exception;
                File.AppendAllText(path,
                    $"{DateTime.Now:HH:mm:ss.fff} unhandled {ex?.GetType().Name}: {ex?.Message}\n{ex?.StackTrace}\n");
            }
            catch
            {
            }
        };
    }

    protected override void OnLaunched(LaunchActivatedEventArgs args)
    {
        var launchFiles = InstanceBridge.ExtractLaunchFiles(Environment.GetCommandLineArgs());
        if (!TryEnterSingleInstance(launchFiles))
        {
            Environment.Exit(0);
            return;
        }
        var main = new MainWindow();
        _mainWindow = main;
        _window = main;
        if (launchFiles.Count > 0)
        {
            main.QueueExternalOpen(launchFiles);
        }
        main.Activate();
        InstanceBridge.StartServer(files =>
        {
            main.DispatcherQueue.TryEnqueue(() =>
            {
                main.QueueExternalOpen(files);
            });
            return System.Threading.Tasks.Task.CompletedTask;
        });
    }

    // 双击第二次 = 已经有一份在跑：先把文件路径通过命名管道交给已运行实例播放，再拉起它的窗口。
    // 用数据目录做键，审计（独立 SALTPLAYER_DATA 临时副本）与正式实例互不干扰。
    private static bool TryEnterSingleInstance(List<string> launchFiles)
    {
        try
        {
            var mutex = new Mutex(initiallyOwned: true, InstanceBridge.MutexName, out var created);
            if (!created)
            {
                if (launchFiles.Count > 0)
                {
                    InstanceBridge.ForwardToRunningInstance(launchFiles);
                }
                try
                {
                    if (EventWaitHandle.TryOpenExisting(InstanceBridge.ActivateEventName, out var existing))
                    {
                        existing.Set();
                        existing.Dispose();
                    }
                }
                catch
                {
                }
                return false;
            }
            _instanceMutex = mutex;
            _activateEvent = new EventWaitHandle(false, EventResetMode.AutoReset, InstanceBridge.ActivateEventName);
            var listener = new Thread(() =>
            {
                while (true)
                {
                    try
                    {
                        _activateEvent.WaitOne();
                        var window = _mainWindow;
                        window?.DispatcherQueue.TryEnqueue(window.ShowFromExternalLaunch);
                    }
                    catch
                    {
                    }
                }
            })
            {
                IsBackground = true,
                Name = "single-instance-activate",
            };
            listener.Start();
            return true;
        }
        catch
        {
            return true;
        }
    }
}
