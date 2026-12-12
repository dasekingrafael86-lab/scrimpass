// Liest eine Fortnite-.replay-Datei und gibt eine kompakte JSON-Zusammenfassung
// auf stdout aus (Eliminierungen + eigene Platzierung). Parst bewusst NUR die
// Event-Bloecke (parsePackets: false) -- der volle Netzwerk-Paket-Stream ist
// stark versions-abhaengig und bei neueren Fortnite-Versionen nicht mehr
// zuverlaessig lesbar, die Event-Bloecke blieben in Tests aber stabil.
//
// Aufruf: node parse_replay.js <pfad-zur-replay-datei>
// Erfolg: JSON auf stdout, Exit-Code 0.
// Fehler: Fehlermeldung auf stderr, Exit-Code 1 -- der aufrufende Python-Code
// behandelt das als "konnte nicht ausgewertet werden", kein harter Fehler.

const fs = require('fs');
const parseReplay = require('fortnite-replay-parser');

// Die Bibliothek schreibt Warnungen (z. B. "Invalid userType") mit console.log auf
// stdout -- das würde die JSON-Ausgabe unbrauchbar machen. Alles nach stderr.
console.log = (...args) => console.error(...args);

// Zweiter Modus: node parse_replay.js <datei> --players
// Liest NUR die Spielerliste der Lobby (Epic-ID + Anzeigename je Spieler) aus dem
// Paket-Stream -- mit ausschliesslich dem FortPlayerState-Export, damit nichts
// anderes geparst wird. Eigener Prozess mit eigenem Zeitlimit: scheitert er
// (Fortnite-Version, Speicher), bleibt die eigentliche Auswertung unberuehrt.
// Zusätzlich zu den Feldern der Bibliothek: Team, Platzierung und Kills jedes Spielers
// (FortPlayerStateAthena). Unbekannte Felder liest der Parser einfach nicht -- dann
// fehlen sie in der Ausgabe, mehr passiert nicht.
const EXTRA_PLAYER_FIELDS = {
  TeamIndex: { name: 'TeamIndex', type: 'int', parseFunction: 'readByte', parseType: 'default' },
  SquadId: { name: 'SquadId', type: 'int', parseFunction: 'readByte', parseType: 'default' },
  Place: { name: 'Place', type: 'int', parseFunction: 'readInt32', parseType: 'default' },
  TeamKillScore: { name: 'TeamKillScore', type: 'int', parseFunction: 'readInt32', parseType: 'default' },
};

async function players(buffer) {
  const base = require('fortnite-replay-parser/NetFieldExports/FortPlayerState.json');
  const playerStateExport = { ...base, properties: { ...base.properties, ...EXTRA_PLAYER_FIELDS } };
  const result = await parseReplay(buffer, {
    parseEvents: false,
    parsePackets: true,
    onlyUseCustomNetFieldExports: true,
    customNetFieldExports: [playerStateExport],
  });
  const list = ((result.gameData || {}).players || []);
  const seen = new Map();
  const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  for (const p of list) {
    if (!p || p.bIsABot) continue;
    const id = String(p.UniqueId || p.UniqueID || '').toLowerCase();
    const name = typeof p.PlayerNamePrivate === 'string' ? p.PlayerNamePrivate.trim() : '';
    if (!/^[0-9a-f]{32}$/.test(id) || !name) continue;
    seen.set(id, {
      id, name,
      team: num(p.TeamIndex), squad: num(p.SquadId), place: num(p.Place),
      kills: num(p.KillScore), teamKills: num(p.TeamKillScore),
      disconnected: p.bIsDisconnected === true,
    });
  }
  process.stdout.write(JSON.stringify({ players: [...seen.values()] }));
}

async function main() {
  const filePath = process.argv[2];
  if (!filePath) {
    console.error('Kein Dateipfad angegeben.');
    process.exit(1);
  }

  let buffer;
  try {
    buffer = fs.readFileSync(filePath);
  } catch (err) {
    console.error(`Datei konnte nicht gelesen werden: ${err.message}`);
    process.exit(1);
  }

  if (process.argv.includes('--players')) {
    try {
      await players(buffer);
    } catch (err) {
      console.error(`Spielerliste nicht lesbar: ${err.message}`);
      process.exit(1);
    }
    return;
  }

  let result;
  try {
    result = await parseReplay(buffer, { parseEvents: true, parsePackets: false });
  } catch (err) {
    console.error(`Parse-Fehler: ${err.message}`);
    process.exit(1);
  }

  const teamStats = result.events.find(
    (e) => e.group === 'AthenaReplayBrowserEvents' && e.metadata === 'AthenaMatchTeamStats',
  );
  // Ab Fortnite 44.00 fehlt AthenaMatchTeamStats (eigene Platzierung + Spielerzahl) in den
  // Replays. Die Eliminierungen sind weiter vollständig drin -- dann ohne diese beiden Werte
  // weiter; der Server leitet die Spielerzahl aus den Eliminierungen ab.
  const hasTeamStats = !!(teamStats && typeof teamStats.position === 'number' && teamStats.totalPlayers);
  if (!hasTeamStats && !result.events.some((e) => e.group === 'playerElim')) {
    console.error('Weder AthenaMatchTeamStats noch Eliminierungen im Replay -- nicht auswertbar.');
    process.exit(1);
  }

  // WICHTIG: hier bewusst NICHT auf echte Epic-IDs filtern (Bots/Anzeigenamen
  // eingeschlossen lassen) -- die zeitliche Reihenfolge ALLER Eliminierungen
  // wird gebraucht, um korrekte Platzierungsnummern zu berechnen. Die Python-
  // Seite filtert erst beim Abgleich mit unseren eigenen Nutzern auf gueltige
  // Epic-IDs (siehe EPIC_ID_RE dort) -- sonst wuerde jede rausgefilterte
  // fremde Eliminierung die Zaehlung fuer alle nachfolgenden verschieben.
  // eliminator wird fuer die Kill-Wertung gebraucht (Turniere: Punkte pro Kill).
  // Bots heissen im Replay alle "bot" -- jeder bekommt eine eigene Kennung,
  // sonst wuerden mehrere Bots zu EINEM Eintrag zusammenfallen und die
  // Platzierungs-Zaehlung aller anderen verschieben.
  let botNo = 0;
  const eliminations = result.events
    .filter((e) => e.group === 'playerElim' && !e.knocked)
    .map((e) => ({
      eliminated: e.eliminated === 'bot' || !e.eliminated ? `bot-${++botNo}` : e.eliminated,
      eliminator: e.eliminator === 'bot' ? null : (e.eliminator || null),
      timeMs: e.startTime,
    }));

  // Aufnahmebeginn (Uhr des Spieler-PCs) und Laenge: damit ordnet der Server
  // ein Replay dem richtigen Spiel eines Turniers zu.
  const info = result.info || {};
  let startedAt = null;
  try {
    const d = info.Timestamp instanceof Date ? info.Timestamp : (info.Timestamp ? new Date(info.Timestamp) : null);
    if (d && !Number.isNaN(d.getTime())) startedAt = d.toISOString();
  } catch (err) { startedAt = null; }

  process.stdout.write(JSON.stringify({
    ownPlacement: hasTeamStats ? teamStats.position : null,
    totalPlayers: hasTeamStats ? teamStats.totalPlayers : null,
    eliminations,
    startedAt,
    lengthMs: typeof info.LengthInMs === 'number' ? info.LengthInMs : null,
  }));
}

main();
