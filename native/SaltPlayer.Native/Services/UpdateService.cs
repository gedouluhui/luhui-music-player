using SaltPlayer.Native.Models;

namespace SaltPlayer.Native.Services;

/// <summary>Stages a verified update through the token-guarded local backend.</summary>
public sealed class UpdateService
{
    private readonly ApiClient _api;

    public UpdateService(ApiClient api)
    {
        _api = api;
    }

    public async Task<bool> CheckAndApplyAsync(UpdateInfo update, CancellationToken ct = default)
    {
        try
        {
            var staged = await _api.PostAsync<UpdateResponse>("update/stage", new
            {
                path = update.PackagePath,
                sha256 = update.Sha256,
                allow_unsigned = update.AllowUnsigned,
                publisher_thumbprint = update.PublisherThumbprint,
                manifest = update.Manifest,
            }, ct).ConfigureAwait(true);
            if (!staged.Ok || string.IsNullOrWhiteSpace(staged.Path)) return false;
            var applied = await _api.PostAsync<UpdateResponse>("update/apply", new
            {
                path = staged.Path,
                sha256 = update.Sha256,
                allow_unsigned = update.AllowUnsigned,
                publisher_thumbprint = update.PublisherThumbprint,
                manifest = update.Manifest,
                install_dir = update.InstallDirectory ?? AppContext.BaseDirectory,
            }, ct).ConfigureAwait(true);
            return applied.Ok;
        }
        catch
        {
            return false;
        }
    }
}
