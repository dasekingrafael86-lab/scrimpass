// Aufruf: ScrimpassReplayReader <datei.replay>
// Ausgabe (stdout, JSON): {"players":[{"id","name","team","place","kills","teamKills","disconnected","platform"}],
//                          "eliminations":[{"eliminated","eliminator","knocked","timeMs"}]}
// Gleiches Format wie `node parse_replay.js <datei> --players`, damit app.py beides versteht.
using System.Text.Json;
using FortniteReplayReader;
using Unreal.Core.Models.Enums;

if (args.Length < 1 || !File.Exists(args[0]))
{
    Console.Error.WriteLine("Kein gültiger Dateipfad angegeben.");
    return 1;
}

try
{
    var reader = new ReplayReader(null, ParseMode.Normal);
    var replay = reader.ReadReplay(args[0]);

    static object? Prop(object? o, string name) => o?.GetType().GetProperty(name)?.GetValue(o);
    static string? IdOf(object? v) => v is string s ? s : Prop(v, "Id")?.ToString();

    var seen = new Dictionary<string, object>();
    foreach (var p in replay.PlayerData ?? Enumerable.Empty<FortniteReplayReader.Models.PlayerData>())
    {
        if (p.IsBot) continue;
        var id = (p.EpicId ?? "").Trim().ToLowerInvariant();
        var name = (p.PlayerName ?? "").Trim();
        if (id.Length != 32 || name.Length == 0) continue;
        seen[id] = new
        {
            id,
            name,
            team = p.TeamIndex,
            place = p.Placement,
            kills = p.Kills,
            teamKills = p.TeamKills,
            disconnected = p.Disconnected == true,
            platform = (p.Platform ?? "").Trim(),
        };
    }

    var elims = new List<object>();
    foreach (var e in replay.Eliminations ?? new List<FortniteReplayReader.Models.Events.PlayerElimination>())
    {
        var t = Prop(e, "Info") is { } info ? Prop(info, "StartTime") : null;
        elims.Add(new
        {
            eliminated = (IdOf(Prop(e, "EliminatedInfo")) ?? IdOf(Prop(e, "Eliminated")))?.ToLowerInvariant(),
            eliminator = (IdOf(Prop(e, "EliminatorInfo")) ?? IdOf(Prop(e, "Eliminator")))?.ToLowerInvariant(),
            knocked = Prop(e, "Knocked"),
            timeMs = t,
        });
    }

    Console.Out.Write(JsonSerializer.Serialize(new { players = seen.Values, eliminations = elims }));
    return 0;
}
catch (Exception ex)
{
    Console.Error.WriteLine(ex.GetType().Name + ": " + ex.Message);
    return 2;
}
