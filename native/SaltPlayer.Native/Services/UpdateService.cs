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
            var response = await _api.PostAsync<OkResponse>("update/stage", new
            {
                path = update.PackagePath,
                sha256 = update.Sha256,
                allow_unsigned = update.AllowUnsigned,
            }, ct).ConfigureAwait(true);
            return response.Ok;
        }
        catch
        {
            return false;
        }
    }
}
