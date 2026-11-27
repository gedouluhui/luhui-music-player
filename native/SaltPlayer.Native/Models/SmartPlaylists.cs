using System.Text.Json;
using System.Text.Json.Serialization;

namespace SaltPlayer.Native.Models;

public sealed class SmartPlaylistInfo
{
    [JsonPropertyName("id")] public long Id { get; set; }
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("track_count")] public int TrackCount { get; set; }
    [JsonPropertyName("rule")] public JsonElement? Rule { get; set; }
    [JsonPropertyName("pinned")] public int Pinned { get; set; }
    [JsonPropertyName("sort_order")] public int SortOrder { get; set; }
    [JsonIgnore] public string CountText => TrackCount.ToString();
}

public sealed class SmartPlaylistsResponse
{
    [JsonPropertyName("ok")] public bool Ok { get; set; }
    [JsonPropertyName("items")] public List<SmartPlaylistInfo> Items { get; set; } = new();
    [JsonPropertyName("error")] public string? Error { get; set; }
}

public sealed class SmartPlaylistPreviewResponse
{
    [JsonPropertyName("ok")] public bool Ok { get; set; }
    [JsonPropertyName("total")] public int Total { get; set; }
    [JsonPropertyName("items")] public List<Track> Items { get; set; } = new();
    [JsonPropertyName("error")] public string? Error { get; set; }
}
