using System.Reflection;
using System.Text.Json.Serialization;

namespace SaltPlayer.Native.Models;

/// <summary>
/// Copies server-owned track fields into an existing cached object. UI-only state
/// (playing badge, row number, cover URL) is deliberately left untouched.
/// </summary>
public static class TrackMetadata
{
    private static readonly PropertyInfo[] Fields = typeof(Track)
        .GetProperties(BindingFlags.Public | BindingFlags.Instance)
        .Where(p => p.GetCustomAttribute<JsonPropertyNameAttribute>() is not null
                    && p.Name != nameof(Track.Id)
                    && p.CanWrite && p.GetIndexParameters().Length == 0)
        .ToArray();

    public static IReadOnlyList<string> Names { get; } =
        Fields.Select(p => p.Name).ToArray();

    public static void Apply(Track target, Track source)
    {
        foreach (var property in Fields)
            property.SetValue(target, property.GetValue(source));
    }
}
