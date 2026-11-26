using System.Diagnostics;
using SaltPlayer.Native.Models;

namespace SaltPlayer.Native.Services;

/// <summary>Prepares a verified update and launches an out-of-process swap helper.</summary>
public sealed class UpdateService
{
    private readonly ApiClient _api;

    public UpdateService(ApiClient api)
    {
        _api = api;
    }

    public event Action? ExitRequested;
    public Func<ProcessStartInfo, bool>? ProcessStarter { get; set; }

    public async Task<bool> CheckAndApplyAsync(UpdateInfo update, CancellationToken ct = default)
    {
        try
        {
            var prepared = await _api.PostAsync<UpdateResponse>("update/prepare", new
            {
                path = update.PackagePath,
                sha256 = update.Sha256,
                allow_unsigned = update.AllowUnsigned,
                publisher_thumbprint = update.PublisherThumbprint,
                manifest = update.Manifest,
                install_dir = update.InstallDirectory ?? AppContext.BaseDirectory,
                parent_pid = Environment.ProcessId,
            }, ct).ConfigureAwait(true);
            if (!prepared.Ok || string.IsNullOrWhiteSpace(prepared.PythonPath)
                || string.IsNullOrWhiteSpace(prepared.HelperPath)
                || string.IsNullOrWhiteSpace(prepared.JobPath)) return false;
            var start = new ProcessStartInfo(prepared.PythonPath)
            {
                Arguments = $"\"{prepared.HelperPath}\" \"{prepared.JobPath}\"",
                WorkingDirectory = Path.GetDirectoryName(prepared.JobPath) ?? AppContext.BaseDirectory,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden,
            };
            var launched = ProcessStarter?.Invoke(start) ?? Process.Start(start) is not null;
            if (!launched) return false;
            if (ExitRequested is null)
                Environment.Exit(0);
            else
                ExitRequested.Invoke();
            return true;
        }
        catch
        {
            return false;
        }
    }
}
