using System.Text.Json;

namespace SaltPlayer.Native.Models;

/// <summary>Defines the rule subset that the graphical row editor can round-trip safely.</summary>
public static class SmartRuleEditing
{
    private static readonly HashSet<string> TextFields = new()
    {
        "title", "artist", "album", "album_artist", "genre",
    };
    private static readonly HashSet<string> NumberFields = new()
    {
        "year", "duration", "bitrate", "sample_rate",
    };
    private static readonly HashSet<string> TextOps = new()
    {
        "eq", "neq", "contains", "is_null", "not_null",
    };
    private static readonly HashSet<string> NumberOps = new()
    {
        "eq", "neq", "gt", "gte", "lt", "lte", "is_null", "not_null",
    };

    public static bool IsEditable(JsonElement rule)
    {
        if (rule.ValueKind != JsonValueKind.Object) return false;
        if (!rule.TryGetProperty("op", out var op) || op.ValueKind != JsonValueKind.String) return false;
        var name = op.GetString();
        if (name is "and" or "or")
        {
            if (!rule.TryGetProperty("rules", out var rules) || rules.ValueKind != JsonValueKind.Array
                || rules.GetArrayLength() is < 1 or > 8) return false;
            foreach (var child in rules.EnumerateArray())
                if (!IsEditableLeaf(child)) return false;
            return true;
        }
        return IsEditableLeaf(rule);
    }

    private static bool IsEditableLeaf(JsonElement rule)
    {
        if (rule.ValueKind != JsonValueKind.Object
            || !rule.TryGetProperty("field", out var field) || field.ValueKind != JsonValueKind.String
            || !rule.TryGetProperty("op", out var op) || op.ValueKind != JsonValueKind.String) return false;
        var fieldName = field.GetString() ?? "";
        var opName = op.GetString() ?? "";
        if (TextFields.Contains(fieldName)) return TextOps.Contains(opName);
        if (NumberFields.Contains(fieldName)) return NumberOps.Contains(opName);
        return fieldName == "favorite" && opName is "eq" or "neq";
    }
}
