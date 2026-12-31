using System.IO.Pipes;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace SaltPlayer.Native.Services;

/// <summary>
/// Single-instance command bridge: when the user double-clicks a file in Explorer while
/// LuHuiMusic is already running, the second process forwards file paths over a user-scoped
/// named pipe (CurrentUserOnly) and exits, so the existing instance plays them directly.
/// </summary>
public static class InstanceBridge
{
    private static readonly string DataDir = ResolveDataDir();

    public static readonly string Key = ComputeKey(DataDir);
    private static string PipeName => "LuHuiMusic.Open." + Key;
    public const string ActivateEventNamePrefix = @"Global\LuHuiMusic.SingleInstance.Activate.";
    public const string MutexNamePrefix = @"Global\LuHuiMusic.SingleInstance.Mutex.";

    private static string ResolveDataDir()
    {
        var d = Environment.GetEnvironmentVariable("SALTPLAYER_DATA");
        if (!string.IsNullOrWhiteSpace(d)) return Path.GetFullPath(d);
        return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "SaltPlayerPro");
    }

    private static string ComputeKey(string data)
    {
        var hash = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(data.ToLowerInvariant())));
        return hash[..16];
    }

    public static string ActivateEventName => ActivateEventNamePrefix + Key;
    public static string MutexName => MutexNamePrefix + Key;

    public static List<string> ExtractLaunchFiles(IEnumerable<string>? args)
    {
        var result = new List<string>();
        if (args is null) return result;
        foreach (var raw in args)
        {
            if (string.IsNullOrWhiteSpace(raw)) continue;
            var s = raw.Trim().Trim('"');
            if (s.StartsWith("-", StringComparison.Ordinal)) continue;
            if (s.Length >= 2 && s[1] == ':' || s.StartsWith(@"\\", StringComparison.Ordinal))
            {
                try
                {
                    if (File.Exists(s) || Directory.Exists(s)) result.Add(Path.GetFullPath(s));
                }
                catch { }
            }
        }
        return result.Distinct(StringComparer.OrdinalIgnoreCase).ToList();
    }

    public static bool ForwardToRunningInstance(IReadOnlyList<string> paths, string? command = null)
    {
        try
        {
            var payload = JsonSerializer.Serialize(new
            {
                type = command ?? "open_files",
                paths,
            });
            var bytes = Encoding.UTF8.GetBytes(payload);
            for (var attempt = 0; attempt < 3; attempt++)
            {
                try
                {
                    using var client = new NamedPipeClientStream(".", PipeName, PipeDirection.Out,
                        PipeOptions.CurrentUserOnly);
                    client.Connect(1200);
                    client.Write(bytes, 0, bytes.Length);
                    client.Flush();
                    client.Close();
                    return true;
                }
                catch
                {
                    Thread.Sleep(150);
                }
            }
            return false;
        }
        catch
        {
            return false;
        }
    }

    public static void StartServer(Func<IReadOnlyList<string>, Task> onFiles)
    {
        var thread = new Thread(() =>
        {
            while (true)
            {
                try
                {
                    using var server = new NamedPipeServerStream(PipeName, PipeDirection.In, 1,
                        PipeTransmissionMode.Byte, PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
                    server.WaitForConnection();
                    using var ms = new MemoryStream();
                    var buf = new byte[8192];
                    int n;
                    while ((n = server.Read(buf, 0, buf.Length)) > 0)
                    {
                        if (ms.Length + n > 1024 * 1024) break;   // 1 MB 上限防爆内存
                        ms.Write(buf, 0, n);
                    }
                    try
                    {
                        server.Disconnect();
                    }
                    catch { }
                    var text = Encoding.UTF8.GetString(ms.ToArray());
                    using var doc = JsonDocument.Parse(text);
                    var root = doc.RootElement;
                    var paths = new List<string>();
                    if (root.TryGetProperty("paths", out var arr) && arr.ValueKind == JsonValueKind.Array)
                    {
                        foreach (var el in arr.EnumerateArray())
                        {
                            if (el.ValueKind == JsonValueKind.String)
                            {
                                var p = el.GetString();
                                if (!string.IsNullOrWhiteSpace(p)) paths.Add(p!);
                            }
                        }
                    }
                    if (paths.Count > 0)
                    {
                        var list = paths.ToArray();
                        _ = Task.Run(() => onFiles(list));
                    }
                }
                catch
                {
                    Thread.Sleep(200);
                }
            }
        })
        {
            IsBackground = true,
            Name = "single-instance-pipe-server",
        };
        thread.Start();
    }
}
