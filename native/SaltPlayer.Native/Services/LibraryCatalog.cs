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
    private readonly SemaphoreSlim _gate = new(1, 1);
    private int _generation;

    public ObservableCollection<Track> Items { get; } = new();
    public int Total { get; private set; }
    public string? NextCursor { get; private set; }
    public bool Truncated { get; private set; }
    public bool IsLoading { get; private set; }
    public string Query { get; private set; } = "";
    public string Order { get; private set; } = "default";
    public bool Descending { get; private set; }

    public LibraryCatalog(ApiClient api)
    {
        _api = api;
    }

    public async Task LoadFirstPageAsync(string query, string order = "default", bool descending = false)
    {
        await _gate.WaitAsync().ConfigureAwait(true);
        try
        {
            await ResetAndLoadAsync(query, order, descending).ConfigureAwait(true);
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
                await ResetAndLoadAsync(Query, Order, Descending).ConfigureAwait(true);
        }
        finally
        {
            _gate.Release();
        }
    }

    private async Task ResetAndLoadAsync(string query, string order, bool descending)
    {
        var generation = ++_generation;
        Items.Clear();
        Total = 0;
        NextCursor = null;
        Truncated = false;
        Query = query?.Trim() ?? "";
        Order = string.IsNullOrWhiteSpace(order) ? "default" : order;
        Descending = descending;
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
            var path = $"tracks?limit={PageSize}&order={Uri.EscapeDataString(Order)}";
            if (Descending) path += "&dir=desc";
            if (!string.IsNullOrEmpty(Query))
                path += "&q=" + Uri.EscapeDataString(Query);
            if (!string.IsNullOrEmpty(cursor))
                path += "&cursor=" + Uri.EscapeDataString(cursor);
            var page = await _api.GetAsync<TracksResponse>(path).ConfigureAwait(true);
            if (generation != _generation) return;
            foreach (var track in page.Items) Items.Add(track);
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
