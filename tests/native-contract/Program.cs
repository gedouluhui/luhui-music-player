using System.Text.Json;
using SaltPlayer.Native.Models;

var cases = new List<(string Name, Action Run)>();
void Test(string name, Action run) => cases.Add((name, run));
void Check(bool value, string reason) { if (!value) throw new InvalidOperationException(reason); }
NativeState State(string error) => JsonSerializer.Deserialize<NativeState>(
    "{\"ok\":true,\"playing\":false,\"ended\":true,\"error\":" + error + "}")!;
void Reject(string error)
{
    try { State(error); }
    catch (JsonException) { return; }
    throw new InvalidOperationException("unsupported error shape was accepted");
}

Test("native error object preserves actual detail", () =>
{
    var state = State("{\"kind\":\"decode_failed\",\"detail\":\"synthetic corrupt frame\",\"rc\":1,\"frames\":0}");
    Check(state.Error?.Contains("synthetic corrupt frame") == true, "object detail missing");
    Check(state.Ended && !state.Playing, "converter consumed neighboring state fields");
});
Test("legacy string error remains compatible", () => Check(State("\"legacy decoder failure\"").Error == "legacy decoder failure", "string drift"));
Test("null error remains null", () => Check(State("null").Error is null, "null drift"));
Test("missing error remains null", () => Check(JsonSerializer.Deserialize<NativeState>("{\"ok\":true}")!.Error is null, "missing error drift"));
Test("empty error object cannot turn into success", () => Check(!string.IsNullOrWhiteSpace(State("{}").Error), "object must remain a failure"));
Test("known error kind without detail has useful fallback", () => Check(State("{\"kind\":\"decoder_unavailable\"}").Error?.Contains("解码") == true, "known kind fallback"));
Test("unknown error kind remains visible failure", () => Check(!string.IsNullOrWhiteSpace(State("{\"kind\":\"new_kind\",\"extra\":{\"n\":1}}").Error), "unknown error disappeared"));
foreach (var bad in new[] { "42", "true", "[]", "[{}]", "{\"detail\":[]}", "{\"kind\":42}" })
{
    var input = bad;
    Test("reject unsupported error shape " + input, () => Reject(input));
}
Test("error detail has a bounded display length", () =>
{
    var state = State(JsonSerializer.Serialize(new { kind = "decode_failed", detail = new string('x', 5000) }));
    Check(state.Error!.Length <= 1024, "unbounded error display");
});
Test("duplicate error detail is rejected instead of ambiguous interpretation", () => Reject("{\"detail\":\"first\",\"detail\":\"second\"}"));
Test("cached track metadata refreshes without replacing object identity", () =>
{
    var cached = new Track { Id = 7, Title = "old", Duration = 10 };
    var fresh = new Track { Id = 7, Title = "new", Duration = 20, Favorite = true };
    SaltPlayer.Native.Models.TrackMetadata.Apply(cached, fresh);
    Check(cached.Title == "new" && cached.Duration == 20 && cached.Favorite,
        "cached metadata stayed stale");
});
Test("smart playlist JSON preserves nested rule", () =>
{
    var item = JsonSerializer.Deserialize<SaltPlayer.Native.Models.SmartPlaylistInfo>(
        "{\"id\":1,\"name\":\"favorites\",\"track_count\":2,\"rule\":{\"op\":\"and\",\"rules\":[]}}");
    Check(item!.Id == 1 && item.Name == "favorites" && item.TrackCount == 2
        && item.Rule!.Value.ValueKind == JsonValueKind.Object, "smart playlist rule was lost");
});
Test("advanced smart rules are not silently rewritten by the graphical editor", () =>
{
    Check(SaltPlayer.Native.Models.SmartRuleEditing.IsEditable(
        JsonSerializer.SerializeToElement(new { field = "artist", op = "contains", value = "A" })),
        "supported leaf rule was rejected");
    Check(!SaltPlayer.Native.Models.SmartRuleEditing.IsEditable(
        JsonSerializer.SerializeToElement(new { op = "not", rule = new { field = "year", op = "gt", value = 2000 } })),
        "NOT rule was exposed to a leaf-only editor");
    Check(!SaltPlayer.Native.Models.SmartRuleEditing.IsEditable(
        JsonSerializer.SerializeToElement(new { field = "genre", op = "in", value = new[] { "Rock", "Jazz" } })),
        "IN rule could be rewritten as equality");
});

object Decision(NativeState state)
{
    var type = typeof(NativeState).Assembly.GetType("SaltPlayer.Native.Models.NativePlaybackDecision");
    Check(type is not null, "production NativePlaybackDecision is missing");
    return type!.GetMethod("From")!.Invoke(null, new object[] { state })!;
}
T Field<T>(object value, string field) => (T)value.GetType().GetProperty(field)!.GetValue(value)!;
Test("decode error is a stopped failure, never natural completion", () =>
{
    var d = Decision(State("{\"kind\":\"decode_failed\",\"detail\":\"bad audio\"}"));
    Check(Field<string?>(d, "Error")?.Contains("bad audio") == true, "error not visible");
    Check(!Field<bool>(d, "IsPlaying") && !Field<bool>(d, "NaturalEnd"), "failure triggered transport/next");
});
Test("legacy failure stops even if backend says playing", () =>
{
    var d = Decision(new NativeState { Ok = true, Playing = true, Ended = false, Error = "failed" });
    Check(!Field<bool>(d, "IsPlaying") && Field<string?>(d, "Error") == "failed", "legacy failure ignored");
});
Test("not-ok response has an actionable fallback", () =>
{
    var d = Decision(new NativeState { Ok = false, Ended = true, NativeNote = "device unavailable" });
    Check(Field<string?>(d, "Error") == "device unavailable" && !Field<bool>(d, "NaturalEnd"), "not-ok advanced queue");
});
Test("clean ended state is natural completion", () =>
{
    var d = Decision(new NativeState { Ok = true, Ended = true });
    Check(Field<bool>(d, "NaturalEnd") && !Field<bool>(d, "IsPlaying") && Field<string?>(d, "Error") is null, "natural end lost");
});
Test("retry after error can play without sticky failure", () =>
{
    Decision(State("\"failed\""));
    var d = Decision(new NativeState { Ok = true, Playing = true, Duration = 100, Position = 2 });
    Check(Field<bool>(d, "IsPlaying") && !Field<bool>(d, "NaturalEnd") && Field<string?>(d, "Error") is null, "sticky failure");
});
Test("paused state does not imply end", () =>
{
    var d = Decision(new NativeState { Ok = true, Playing = false });
    Check(!Field<bool>(d, "IsPlaying") && !Field<bool>(d, "NaturalEnd"), "pause advanced queue");
});
foreach (var bad in new[] { double.NaN, double.PositiveInfinity, -1.0 })
{
    var value = bad;
    Test("invalid position is not rendered or played " + value, () =>
    {
        var d = Decision(new NativeState { Ok = true, Playing = true, Position = value });
        Check(Field<string?>(d, "Error") is not null && !Field<bool>(d, "IsPlaying"), "invalid position escaped");
    });
}

const string GoodState = "{\"ok\":true,\"playing\":true,\"position\":2,\"duration\":100,\"ended\":false,\"error\":null}";
const string ErrorState = "{\"ok\":true,\"playing\":false,\"position\":2,\"duration\":100,\"ended\":true,\"error\":{\"kind\":\"decode_failed\",\"detail\":\"broken input\"}}";
(SaltPlayer.Native.Services.PlayerService Player, SaltPlayer.Native.Services.ApiClient Api) Service()
{
    var api = new SaltPlayer.Native.Services.ApiClient();
    api.Handler = (_, path, _) => Task.FromResult(path.StartsWith("native") ? GoodState : "{\"ok\":true}");
    return (new(api, new Microsoft.UI.Dispatching.DispatcherQueue()), api);
}
Task Poll(SaltPlayer.Native.Services.PlayerService player) => (Task)player.GetType()
    .GetMethod("PollAsync", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)!.Invoke(player, null)!;
Task SaveQueue(SaltPlayer.Native.Services.PlayerService player) => (Task)player.GetType()
    .GetMethod("SaveQueueAsync", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)!.Invoke(player, null)!;
Test("real PlayerService refuses failed play response", () =>
{
    var (player, api) = Service();
    api.Handler = (_, _, _) => Task.FromResult(ErrorState);
    var errors = new List<string>(); player.ErrorOccurred += errors.Add;
    player.PlayFromAsync(new[] { new Track { Id = 1, Duration = 100 } }, 0, "fixture").GetAwaiter().GetResult();
    Check(!player.IsPlaying && !player.IsBusy, "failed start still marked playing");
    Check(errors.Count == 1 && player.LastError?.Contains("broken input") == true, "actual failure was not displayed");
    Check(!player.Current!.IsPlaying, "track flag remained playing");
});
Test("real polling decoder failure never advances queue and does not become offline", () =>
{
    var (player, api) = Service();
    player.PlayFromAsync(new[] { new Track { Id=1, Duration=100 }, new Track { Id=2, Duration=100 } }, 0, "fixture").GetAwaiter().GetResult();
    var errors = new List<string>(); player.ErrorOccurred += errors.Add;
    api.Handler = (_, path, _) => Task.FromResult(path == "native/state" ? ErrorState : GoodState);
    for (int i=0;i<8;i++) Poll(player).GetAwaiter().GetResult();
    Check(player.Current?.Id == 1 && player.Index == 0, "decoder failure advanced queue");
    Check(!player.IsPlaying && errors.Count == 1 && errors[0].Contains("broken input"), "decode failure missing or spammed");
    Check(!errors.Any(x => x.Contains("无响应")), "decode failure misclassified offline");
});
Test("real natural end still advances to the next track", () =>
{
    var (player, api) = Service();
    player.PlayFromAsync(new[] { new Track { Id=1, Duration=100 }, new Track { Id=2, Duration=100 } }, 0, "fixture").GetAwaiter().GetResult();
    api.Handler = (_, path, _) => Task.FromResult(path == "native/state"
        ? "{\"ok\":true,\"playing\":false,\"ended\":true,\"position\":100,\"duration\":100}" : GoodState);
    Poll(player).GetAwaiter().GetResult();
    Check(player.Current?.Id == 2 && player.IsPlaying, "natural completion no longer advances");
});
Test("late successful play response cannot overwrite a newer failure", () =>
{
    var (player, api) = Service();
    var old = new TaskCompletionSource<string>();
    api.Handler = (_, path, payload) => path == "native" && payload.Contains("\"track_id\":1")
        ? old.Task : Task.FromResult(path == "native" ? ErrorState : "{\"ok\":true}");
    var first = player.PlayFromAsync(new[] { new Track { Id=1, Duration=100 } }, 0, "old");
    player.PlayFromAsync(new[] { new Track { Id=2, Duration=100 } }, 0, "new").GetAwaiter().GetResult();
    old.SetResult(GoodState); first.GetAwaiter().GetResult();
    Check(player.Current?.Id == 2 && !player.IsPlaying && player.LastError?.Contains("broken input") == true, "stale reply changed current state");
});

Test("real error retry rearms natural-end advancement", () =>
{
    var (player, api) = Service();
    player.PlayFromAsync(new[] { new Track { Id=1, Duration=100 }, new Track { Id=2, Duration=100 } }, 0, "fixture").GetAwaiter().GetResult();
    api.Handler = (_, path, _) => Task.FromResult(path == "native/state" ? ErrorState : GoodState);
    Poll(player).GetAwaiter().GetResult();
    api.Handler = (_, _, _) => Task.FromResult(GoodState);
    player.ToggleAsync().GetAwaiter().GetResult();
    Check(player.IsPlaying && player.LastError is null, "retry kept error or paused state");
    api.Handler = (_, path, _) => Task.FromResult(path == "native/state"
        ? "{\"ok\":true,\"playing\":false,\"ended\":true,\"duration\":100,\"position\":100}" : GoodState);
    Poll(player).GetAwaiter().GetResult();
    Check(player.Current?.Id == 2, "retry never rearmed auto-next");
});
Test("removing pending current track cancels busy generation", () =>
{
    var (player, api) = Service();
    var old = new TaskCompletionSource<string>();
    api.Handler = (_, path, payload) => path == "native" && payload.Contains("\"track_id\":1")
        ? old.Task : Task.FromResult(path == "native" ? GoodState : "{\"ok\":true}");
    var first = player.PlayFromAsync(new[] { new Track {Id=1,Duration=100},new Track{Id=2,Duration=100} },0,"fixture");
    player.RemoveAtAsync(0).GetAwaiter().GetResult();
    old.SetResult(GoodState); first.GetAwaiter().GetResult();
    Check(player.Current?.Id == 2 && !player.IsBusy && !player.IsPlaying, "pending removal left permanent busy");
    player.ToggleAsync().GetAwaiter().GetResult();
    Check(player.IsPlaying, "remaining track is not playable");
});

Test("clearing the queue persists an empty queue", () =>
{
    var (player, api) = Service();
    player.PlayFromAsync(new[] { new Track { Id=1, Duration=100 } }, 0, "fixture").GetAwaiter().GetResult();
    player.ClearQueueAsync(keepCurrent: false).GetAwaiter().GetResult();
    var call = api.Calls.LastOrDefault(x => x.Path == "queue");
    Check(call.Payload.Contains("\"items\":[]"), "empty queue was not sent to the backend");
});

Test("queue saves are serialized and coalesce changes made during a save", () =>
{
    var (player, api) = Service();
    player.Queue.Add(new Track { Id = 1, Duration = 100 });
    var entered = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
    var release = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
    var active = 0;
    var maxActive = 0;
    api.Handler = async (_, path, _) =>
    {
        if (path != "queue") return "{\"ok\":true}";
        var now = Interlocked.Increment(ref active);
        var observed = Volatile.Read(ref maxActive);
        while (now > observed && Interlocked.CompareExchange(ref maxActive, now, observed) != observed)
            observed = Volatile.Read(ref maxActive);
        try
        {
            if (now == 1)
            {
                entered.SetResult("ready");
                await release.Task;
            }
            return "{\"ok\":true}";
        }
        finally { Interlocked.Decrement(ref active); }
    };

    var first = SaveQueue(player);
    entered.Task.Wait(TimeSpan.FromSeconds(2));
    player.Queue.Add(new Track { Id = 2, Duration = 100 });
    var second = SaveQueue(player);
    Check(Volatile.Read(ref maxActive) == 1, "queue writes overlapped and could persist out of order");
    release.SetResult("done");
    Task.WaitAll(first, second);
    var queueCalls = api.Calls.Where(c => c.Path == "queue").ToArray();
    Check(queueCalls.Length == 2, "concurrent queue saves were not coalesced into one follow-up write");
    Check(queueCalls[^1].Payload.Contains("\"items\":[1,2]"), "latest queue mutation was not persisted: " + queueCalls[^1].Payload);
});

Test("offline polling stops playback instead of leaving a frozen playing state", () =>
{
    var (player, api) = Service();
    player.PlayFromAsync(new[] { new Track { Id=1, Duration=100 } }, 0, "fixture").GetAwaiter().GetResult();
    api.Handler = (_, _, _) => throw new System.Net.Http.HttpRequestException("offline");
    for (int i=0;i<6;i++) Poll(player).GetAwaiter().GetResult();
    Check(!player.IsPlaying && !player.IsBusy, "offline playback remained active");
    Check(player.LastError?.Contains("无响应") == true, "offline state was not surfaced");
});

Test("near track end prepares the next track for gapless playback", () =>
{
    var (player, api) = Service();
    player.ApplySettings(new SaltPlayer.Native.Models.SettingsDto { Gapless = true, CrossfadeSec = 0 });
    player.PlayFromAsync(new[] { new Track { Id=1, Duration=100 }, new Track { Id=2, Duration=100 } }, 0, "fixture").GetAwaiter().GetResult();
    api.Handler = (_, path, _) => Task.FromResult(path == "native/state"
        ? "{\"ok\":true,\"playing\":true,\"position\":9.4,\"duration\":10,\"ended\":false}" : GoodState);
    Poll(player).GetAwaiter().GetResult();
    Check(api.Calls.Any(c => c.Path == "native" && c.Payload.Contains("prepare_next")
        && c.Payload.Contains("\"track_id\":2")), "next track was not prefetched");
});

Test("crossfade switches before natural end after prefetch", () =>
{
    var (player, api) = Service();
    player.ApplySettings(new SaltPlayer.Native.Models.SettingsDto { Gapless = true, CrossfadeSec = 2 });
    player.PlayFromAsync(new[] { new Track { Id=1, Duration=100 }, new Track { Id=2, Duration=100 } }, 0, "fixture").GetAwaiter().GetResult();
    api.Handler = (_, path, _) => Task.FromResult(path == "native/state"
        ? "{\"ok\":true,\"playing\":true,\"position\":98.5,\"duration\":100,\"ended\":false}" : GoodState);
    Poll(player).GetAwaiter().GetResult();
    Check(player.Current?.Id == 2 && player.IsPlaying, "crossfade did not advance to the prepared track");
});

Test("library catalog releases loaded pages when its view is left", () =>
{
    var api = new SaltPlayer.Native.Services.ApiClient();
    api.Handler = (_, path, _) => Task.FromResult(JsonSerializer.Serialize(new { ok = true,
        items = new[] { new { id = 1, title = "Song" } }, total = 1, next_cursor = (string?)null }));
    var catalog = new SaltPlayer.Native.Services.LibraryCatalog(api);
    catalog.LoadFirstPageAsync("").GetAwaiter().GetResult();
    Check(catalog.Items.Count == 1, "catalog fixture did not load");
    catalog.ReleasePages();
    Check(catalog.Items.Count == 0 && catalog.Total == 0 && catalog.NextCursor is null,
        "leaving the view retained loaded track pages");
    catalog.LoadFirstPageAsync("").GetAwaiter().GetResult();
    Check(catalog.Items.Count == 1, "catalog could not reload after release");
});

Test("library catalog restarts from page one when a cursor goes stale", () =>
{
    var api = new SaltPlayer.Native.Services.ApiClient();
    var second = false;
    api.Handler = (_, path, _) =>
    {
        if (path.Contains("cursor=c2"))
        {
            second = true;
            throw new System.Net.Http.HttpRequestException("GET tracks → 409 {\\\"error\\\":\\\"cursor_stale\\\"}");
        }
        return Task.FromResult(JsonSerializer.Serialize(new { ok = true,
            items = new[] { new { id = 1, title = "Song" } }, total = 2,
            next_cursor = second ? null : "c2" }));
    };
    var catalog = new SaltPlayer.Native.Services.LibraryCatalog(api);
    catalog.LoadFirstPageAsync("").GetAwaiter().GetResult();
    catalog.LoadNextPageAsync().GetAwaiter().GetResult();
    Check(second && catalog.Items.Count == 1 && catalog.Items[0].Id == 1,
        "stale cursor did not restart cleanly");
});

Test("stale cursor recovery cannot repopulate a released catalog", () =>
{
    var api = new SaltPlayer.Native.Services.ApiClient();
    SaltPlayer.Native.Services.LibraryCatalog? catalog = null;
    api.Handler = (_, path, _) =>
    {
        if (path.Contains("cursor=c2"))
        {
            catalog!.ReleasePages();
            throw new System.Net.Http.HttpRequestException("GET tracks → 409 cursor_stale");
        }
        return Task.FromResult(JsonSerializer.Serialize(new { ok = true,
            items = new[] { new { id = 1, title = "Song" } }, total = 2, next_cursor = "c2" }));
    };
    catalog = new SaltPlayer.Native.Services.LibraryCatalog(api);
    catalog.LoadFirstPageAsync("").GetAwaiter().GetResult();
    catalog.LoadNextPageAsync().GetAwaiter().GetResult();
    Check(catalog.Items.Count == 0 && catalog.NextCursor is null,
        "stale recovery repopulated a view that had been released");
});

Test("library catalog preserves canonical track identity through a converter", () =>
{
    var api = new SaltPlayer.Native.Services.ApiClient();
    api.Handler = (_, _, _) => Task.FromResult(JsonSerializer.Serialize(new { ok = true,
        items = new[] { new { id = 7, title = "fresh" } }, total = 1, next_cursor = (string?)null }));
    var canonical = new Track { Id = 7, Title = "canonical" };
    var catalog = new SaltPlayer.Native.Services.LibraryCatalog(api, _ => canonical);
    catalog.LoadFirstPageAsync("").GetAwaiter().GetResult();
    Check(ReferenceEquals(catalog.Items[0], canonical), "catalog bypassed canonical track identity");
});

Test("library catalog can page an arbitrary smart playlist resource", () =>
{
    var api = new SaltPlayer.Native.Services.ApiClient();
    api.Handler = (_, path, _) => Task.FromResult(JsonSerializer.Serialize(new { ok = true,
        items = new[] { new { id = 1, title = "Smart" } }, total = 1, next_cursor = (string?)null }));
    var catalog = new SaltPlayer.Native.Services.LibraryCatalog(api);
    catalog.LoadFirstPageUrlAsync("smart_playlist/7?order=title&dir=desc").GetAwaiter().GetResult();
    Check(api.Calls[0].Path.Contains("smart_playlist/7?order=title&dir=desc&limit=200"),
        "smart playlist resource or sort was lost");
    Check(catalog.Items.Count == 1 && catalog.Total == 1, "smart playlist page did not load");
});

Test("library catalog loads cursor pages without materializing the full library", () =>
{
    var api = new SaltPlayer.Native.Services.ApiClient();
    api.Handler = (_, path, _) =>
    {
        var offset = path.Contains("cursor=c2") ? 200 : 0;
        var items = Enumerable.Range(offset + 1, 200)
            .Select(id => new { id, title = "Song " + id }).ToArray();
        return Task.FromResult(JsonSerializer.Serialize(new { ok = true, items, total = 1000,
            next_cursor = offset == 0 ? "c2" : null, truncated = false }));
    };
    var catalog = new SaltPlayer.Native.Services.LibraryCatalog(api);
    catalog.LoadFirstPageAsync("").GetAwaiter().GetResult();
    Check(catalog.Items.Count == 200 && catalog.Total == 1000, "first catalog page incomplete");
    catalog.LoadNextPageAsync().GetAwaiter().GetResult();
    Check(catalog.Items.Count == 400 && catalog.NextCursor is null, "second catalog page incomplete");
    Check(catalog.Items[0].Id == 1 && catalog.Items[199].Id == 200 && catalog.Items[200].Id == 201,
        "cursor pages overlapped or skipped");
});

Test("update service prepares an out-of-process helper instead of swapping a running image", () =>
{
    var api = new SaltPlayer.Native.Services.ApiClient();
    api.Handler = (_, _, _) => Task.FromResult(
        "{\"ok\":true,\"python_path\":\"pythonw.exe\",\"helper_path\":\"update_helper.py\",\"job_path\":\"job.json\"}");
    var service = new SaltPlayer.Native.Services.UpdateService(api);
    var started = 0;
    var exits = 0;
    service.ProcessStarter = _ => { started++; return true; };
    service.ExitRequested += () => exits++;
    var ok = service.CheckAndApplyAsync(new SaltPlayer.Native.Models.UpdateInfo(
        "C:/updates/app.zip", new string('a', 64), false)).GetAwaiter().GetResult();
    Check(ok && started == 1 && exits == 1, "prepared helper was not launched before exit");
    Check(api.Calls.Count == 1 && api.Calls[0].Path == "update/prepare",
        "running installation was modified through a guarded API");
});

string? ProtocolError(string json)
{
    var type = typeof(NativeState).Assembly.GetType("SaltPlayer.Native.Models.ApiProtocol");
    Check(type is not null, "production ApiProtocol missing");
    var value = JsonSerializer.Deserialize(json, type!, new JsonSerializerOptions
    { NumberHandling = System.Text.Json.Serialization.JsonNumberHandling.AllowReadingFromString });
    return value is null ? null : (string?)type!.GetMethod("GetCompatibilityError")!.Invoke(value, null);
}
foreach (var json in new[] { "null", "{\"major\":1,\"minor\":0,\"capabilities\":[\"native-error-object-v1\"]}",
    "{\"major\":1,\"minor\":99,\"capabilities\":[\"unknown-addition\"],\"future_field\":true}" })
{
    var input = json;
    Test("compatible protocol " + input, () => Check(ProtocolError(input) is null, "valid or legacy protocol rejected"));
}
foreach (var json in new[] { "{}", "{\"major\":2,\"minor\":0,\"capabilities\":[]}",
    "{\"major\":0,\"minor\":0,\"capabilities\":[]}", "{\"major\":1,\"minor\":-1,\"capabilities\":[]}",
    "{\"major\":\"1\",\"minor\":0,\"capabilities\":[]}", "{\"major\":1,\"minor\":0,\"capabilities\":null}",
    "{\"major\":1,\"minor\":0,\"capabilities\":[null]}", "[]" })
{
    var input = json;
    Test("incompatible or malformed protocol " + input, () =>
    {
        try { Check(ProtocolError(input) is not null, "malformed protocol accepted"); }
        catch (JsonException) { }
    });
}

object PresentationCall(string method, params object?[] args)
{
    var type = typeof(NativeState).Assembly.GetType("SaltPlayer.Native.Models.PlayerPresentation");
    Check(type is not null, "production PlayerPresentation missing");
    var target = type!.GetMethod(method);
    Check(target is not null, "production presentation method missing: " + method);
    return target!.Invoke(null, args)!;
}
Test("empty library duration is zero, not one minute", () => Check((string)PresentationCall("FormatDuration", 0.0) == "0 分钟", "invented empty duration"));
Test("subminute library duration is clearly labeled", () => Check((string)PresentationCall("FormatDuration", 20.0) == "不足 1 分钟", "subminute rounded into whole minute"));
Test("nonfinite library duration is safely displayed", () => Check((string)PresentationCall("FormatDuration", double.PositiveInfinity) == "0 分钟", "invalid duration"));
Test("empty hero action adds a library instead of playing nothing", () =>
{
    var hero = PresentationCall("HomeAction", null, null, false);
    Check(Field<string>(hero,"Label") == "添加音乐文件夹" && Field<string>(hero,"Action") == "add-library", "empty action is not actionable");
});
Test("recommended hero keeps displayed and clicked track identity", () =>
{
    var hero = PresentationCall("HomeAction", null, (long?)42, false);
    Check(Field<long?>(hero,"TrackId") == 42 && Field<string>(hero,"Action") == "play-recommended", "wrong recommended track");
});
Test("current hero toggles actual transport state", () =>
{
    var hero = PresentationCall("HomeAction", (long?)7, (long?)42, true);
    Check(Field<long?>(hero,"TrackId") == 7 && Field<string>(hero,"Label") == "暂停", "current action drift");
});

foreach (var key in new[] { "Delete", "Up", "Down", "Left", "Right", "Space", "N" })
{
    var input = key;
    Test("global shortcuts yield to focused controls " + input, () =>
        Check(!(bool)PresentationCall("AllowsGlobalShortcut", input, false, true, false), "stole control keyboard input"));
}
Test("Delete never clears queue globally", () => Check(!(bool)PresentationCall("AllowsGlobalShortcut","Delete",false,false,false), "destructive global shortcut"));
Test("context menu keys are recognized without stealing normal keys", () =>
{
    Check((bool)PresentationCall("IsContextMenuKey", "Menu", false), "Menu key rejected");
    Check((bool)PresentationCall("IsContextMenuKey", "F10", true), "Shift+F10 rejected");
    Check(!(bool)PresentationCall("IsContextMenuKey", "F10", false), "bare F10 intercepted");
});
Test("unfocused transport keyboard remains available", () => Check((bool)PresentationCall("AllowsGlobalShortcut","Space",false,false,false), "transport shortcut lost"));
Test("typing and modified shortcuts are not intercepted", () =>
{
    Check(!(bool)PresentationCall("AllowsGlobalShortcut","N",true,false,false), "typing intercepted");
    Check(!(bool)PresentationCall("AllowsGlobalShortcut","N",false,false,true), "modified key intercepted");
});

int failed = 0;
foreach (var (name, run) in cases)
{
    try { run(); Console.WriteLine("PASS " + name); }
    catch (Exception ex) { failed++; Console.WriteLine("FAIL " + name + " :: " + ex.GetType().Name + ": " + ex.Message); }
}
Console.WriteLine(JsonSerializer.Serialize(new { tests = cases.Count, passed = cases.Count - failed, failed }));
return failed == 0 ? 0 : 1;
