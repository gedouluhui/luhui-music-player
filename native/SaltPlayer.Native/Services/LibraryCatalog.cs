using System.Collections.ObjectModel;
using System.Net.Http;
using SaltPlayer.Native.Models;

namespace SaltPlayer.Native.Services;

/// <summary>
/// Incremental track catalog. The UI keeps only pages it has actually displayed instead of
/// materializing the whole library at startup. Cursor requests are serialized so a fast scroll
/// cannot issue overlapping pages or let an old search overwrite a newer one.
/// </summary>
public sealed class LibraryCatalog
{
    private const int PageSize = 200;
    private readonly ApiClient _api;
    private readonly Func<Track, Track>? _unify;
    private readonly SemaphoreSlim _gate = new(1, 1);
    private int _generation;
    private string _resourcePath = "tracks";

    public ObservableCollection<Track> Items { get; } = new();
    public int Total { get; private set; }
    public string? NextCursor { get; private set; }
    public bool Truncated { get; private set; }
    public bool IsLoading { get; private set; }
    public string Query { get; private set; } = "";
    public string Order { get; private set; } = "default";
    public bool Descending { get; private set; }

    public LibraryCatalog(ApiClient api, Func<Track, Track>? unify = null)
    {
        _api = api;
        _unify = unify;
    }

    public Task LoadFirstPageAsync(string query, string order = "default", bool descending = false)
    {
        var path = $"tracks?order={Uri.EscapeDataString(order)}";
        if (descending) path += "&dir=desc";
        if (!string.IsNullOrWhiteSpace(query)) path += "&q=" + Uri.EscapeDataString(query);
        return LoadFirstPageUrlAsync(path);
    }

    public async Task LoadFirstPageUrlAsync(string resourcePath)
    {
        if (string.IsNullOrWhiteSpace(resourcePath) || resourcePath.Contains(".."))
            throw new ArgumentException("invalid catalog resource", nameof(resourcePath));
        await _gate.WaitAsync().ConfigureAwait(true);
        try
        {
            await ResetAndLoadAsync(resourcePath).ConfigureAwait(true);
        }
        finally
        {
            _gate.Release();
        }
    }

    public async Task LoadNextPageAsync()
    {
        if (string.IsNullOrEmpty(NextCursor)) return;
        var generation = _generation;
        try
        {
            await _gate.WaitAsync().ConfigureAwait(true);
            try
            {
                await LoadPageAsync(generation, NextCursor).ConfigureAwait(true);
            }
            finally
            {
                _gate.Release();
            }
        }
        catch (HttpRequestException ex) when (ex.Message.Contains("409")
                                               && ex.Message.Contains("cursor_stale"))
        {
            await RestartIfCurrentAsync(generation).ConfigureAwait(true);
        }
    }

    private async Task RestartIfCurrentAsync(int expected)
    {
        await _gate.WaitAsync().ConfigureAwait(true);
        try
        {
            if (expected == _generation)
                await ResetAndLoadAsync(_resourcePath).ConfigureAwait(true);
        }
        finally
        {
            _gate.Release();
        }
    }

    private async Task ResetAndLoadAsync(string resourcePath)
    {
        var generation = ++_generation;
        Items.Clear();
        Total = 0;
        NextCursor = null;
        Truncated = false;
        _resourcePath = resourcePath;
        await LoadPageAsync(generation, null).ConfigureAwait(true);
    }

    public Task SearchAsync(string query, string order = "default", bool descending = false) =>
        LoadFirstPageAsync(query, order, descending);

    public void ReleasePages()
    {
        // Invalidate any in-flight response before dropping references. Returning to
        // the view always starts from page one instead of keeping the whole library alive.
        ++_generation;
        Items.Clear();
        Total = 0;
        NextCursor = null;
        Truncated = false;
        IsLoading = false;
    }

    private async Task LoadPageAsync(int generation, string? cursor)
    {
        if (IsLoading || generation != _generation) return;
        IsLoading = true;
        try
        {
            var separator = _resourcePath.Contains('?') ? "&" : "?";
            var path = $"{_resourcePath}{separator}limit={PageSize}";
            if (!string.IsNullOrEmpty(cursor))
                path += "&cursor=" + Uri.EscapeDataString(cursor);
            var page = await _api.GetAsync<TracksResponse>(path).ConfigureAwait(true);
            if (generation != _generation) return;
            foreach (var track in page.Items) Items.Add(_unify?.Invoke(track) ?? track);
            Total = page.Total;
            NextCursor = page.NextCursor;
            Truncated = page.Truncated;
        }
        finally
        {
            IsLoading = false;
        }
    }
}
