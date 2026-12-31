/* =====================================================================
   Scrim Tokens -- zweite Welt in ScrimPass (DEMO, nur Oberfläche).
   1v1 / 2v2 / 3v3 auf der Realistics-Map, kein Einsatz, jeder Sieg zahlt
   eigene Währung Tokens (ab 10 Tokens: auszahlen wie bei ScrimPass oder in ScrimPass-Tokens −20 %). Alle Zahlen sind Beispieldaten.
   ===================================================================== */
(function(){
  if(typeof showView !== 'function') return;
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  // Sprache wie auf ScrimPass (EN/DE-Schalter). Feste Texte übersetzt /scrimtokens-en.js, Chat-Texte entstehen gleich in der Sprache.
  const EN = window.SP_LANG === 'en', L = (de, en) => EN ? en : de;
  const fmt = v => (Math.round(v * 100) / 100).toFixed(2).replace('.', ',');
  // Zahl, die allein steht (ohne Wort daneben): gleich im Format der Sprache, das Wörterbuch fasst sie nicht an
  const fmtS = v => EN ? (Math.round(v * 100) / 100).toFixed(2) : fmt(v);
  const de = n => Number(n).toLocaleString('de-DE');
  // Zahl, die allein steht (ohne Wort daneben) – die übersetzt das Wörterbuch nicht, darum gleich im richtigen Format
  const deN = n => Number(n).toLocaleString(window.SP_LANG === 'en' ? 'en-GB' : 'de-DE');
  const WL = (w, l) => `${w} ${window.SP_LANG === 'en' ? 'W' : 'S'} · ${l} ${window.SP_LANG === 'en' ? 'L' : 'N'}`;
  let ME = 'kungfurafi';   // wird beim Laden durch den echten ScrimPass-Namen ersetzt

  // ---------- Symbole (gleicher Strich wie die Seitenleiste) ----------
  const P = {
    info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><path d="M12 7.5h.01"/>',
    shuffle:'<path d="M16 3h5v5"/><path d="M4 20 21 3"/><path d="M21 16v5h-5"/><path d="M15 15l6 6"/><path d="M4 4l5 5"/>',
    swords:'<path d="M14.5 17.5 3 6V3h3l11.5 11.5"/><path d="M13 19l6-6"/><path d="M16 16l4 4"/><path d="M19 21l2-2"/><path d="M14.5 6.5 18 3h3v3l-3.5 3.5"/><path d="M5 14l4 4"/><path d="M7 17l-3 3"/><path d="M3 19l2 2"/>',
    user:'<path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
    users:'<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/>',
    users3:'<circle cx="12" cy="7" r="3"/><circle cx="5" cy="9" r="2.3"/><circle cx="19" cy="9" r="2.3"/><path d="M7 21v-2a5 5 0 0 1 10 0v2"/><path d="M1 21v-1.5a3.5 3.5 0 0 1 4.5-3.3M23 21v-1.5a3.5 3.5 0 0 0-4.5-3.3"/>',
    trophy:'<path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0V4z"/><path d="M17 5h3v2a3 3 0 0 1-3 3M7 5H4v2a3 3 0 0 0 3 3"/>',
    wallet:'<path d="M20 7V5a2 2 0 0 0-2-2H5a2 2 0 0 0 0 4h15v4"/><path d="M3 5v14a2 2 0 0 0 2 2h15v-4"/><path d="M18 12a2 2 0 0 0 0 4h4v-4z"/>',
    coins:'<circle cx="8" cy="8" r="6"/><path d="M18.09 10.37A6 6 0 1 1 10.34 18"/><path d="M7 6h1v4"/>',
    zap:'<path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/>',
    check:'<path d="M20 6 9 17l-5-5"/>',
    flag:'<path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"/><path d="M4 22v-7"/>',
    search:'<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    userplus:'<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M19 8v6M22 11h-6"/>',
    map:'<path d="M9 3 3 6v15l6-3 6 3 6-3V3l-6 3z"/><path d="M9 3v15M15 6v15"/>',
    clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 3"/>',
    x:'<path d="M18 6 6 18M6 6l12 12"/>',
    copy:'<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
    twitch:'<path d="M21 2H3v16h5v4l4-4h5l4-4V2zM11 11V7M16 11V7"/>',
    shield:'<path d="M12 3l7 3v5c0 4.5-3 8-7 10-4-2-7-5.5-7-10V6z"/><path d="M9 12l2 2 4-4"/>',
    star:'<path d="M12 2l2.9 6 6.6.6-5 4.4 1.5 6.5L12 16l-5.9 3.5L7.6 13l-5-4.4 6.6-.6z"/>',
    bank:'<path d="M3 21h18M5 21V10M19 21V10M9 21V10M15 21V10M2 10l10-7 10 7z"/>',
    gift:'<rect x="3" y="8" width="18" height="4" rx="1"/><path d="M12 8v13M19 12v9H5v-9M7.5 8a2.5 2.5 0 0 1 0-5C11 3 12 8 12 8s1-5 4.5-5a2.5 2.5 0 0 1 0 5"/>',
    trend:'<path d="M22 7 13.5 15.5 8.5 10.5 2 17"/><path d="M16 7h6v6"/>',
    target:'<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
    flame:'<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.07-2.14 0-5.5 3-7 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.15.43-2.29 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
    arrow:'<path d="M5 12h14M13 5l7 7-7 7"/>',
    video:'<rect x="2" y="6" width="14" height="12" rx="2"/><path d="m22 8-6 4 6 4z"/>',
    ban:'<circle cx="12" cy="12" r="9"/><path d="m5.7 5.7 12.6 12.6"/>',
    repeat:'<path d="M17 1l4 4-4 4"/><path d="M3 11V9a4 4 0 0 1 4-4h14M7 23l-4-4 4-4"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/>',
    hand:'<path d="M18 11V6a2 2 0 0 0-4 0v5M14 10V4a2 2 0 0 0-4 0v6M10 10.5V6a2 2 0 0 0-4 0v8"/><path d="M18 8a2 2 0 1 1 4 0v6a8 8 0 0 1-8 8h-2c-2.8 0-4.5-.86-5.99-2.34l-3.6-3.6a2 2 0 0 1 2.83-2.82L7 15"/>',
    lock:'<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
    chat:'<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
    send:'<path d="m22 2-7 20-4-9-9-4z"/><path d="M22 2 11 13"/>',
    upload:'<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m17 8-5-5-5 5"/><path d="M12 3v12"/>',
    alert:'<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',
    headset:'<path d="M3 14v-2a9 9 0 0 1 18 0v2"/><path d="M21 16a2 2 0 0 1-2 2h-1v-6h1a2 2 0 0 1 2 2zM3 16a2 2 0 0 0 2 2h1v-6H5a2 2 0 0 0-2 2z"/>',
  };
  const I = new Proxy({}, {get:(_, k) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${P[k] || ''}</svg>`});

  // ---------- Regeln & Ränge ----------
  const RULES = {bonusWins:2, bonusPay:0.50, pay:0.20, payoutAt:10, voteMinutes:5, reportAfter:7, firstTo:5, undoSec:15};
  const RANKS = [
    {k:'Holz', c:'#c49a6c', min:0, pct:'100 %'}, {k:'Bronze', c:'#d9895a', min:20, pct:'58 %'}, {k:'Silber', c:'#c9d1e6', min:30, pct:'31 %'},
    {k:'Gold', c:'#f6c453', min:75, pct:'14 %'}, {k:'Platin', c:'#5eead4', min:150, pct:'5,2 %'}, {k:'Diamant', c:'#7dd3fc', min:300, pct:'1,4 %'},
    {k:'Master', c:'#c084fc', min:500, pct:'0,4 %'}, {k:'Champion', c:'#4fe3b5', min:1000, pct:'0,05 %'},
  ];
  const rankOf = w => [...RANKS].reverse().find(r => w >= r.min).k;
  const RC = Object.fromEntries(RANKS.map(r => [r.k, r.c]));
  const badge = (rank, s = 16) => {
    const c = RC[rank] || '#8a93b0', t = RANKS.findIndex(r => r.k === rank);
    return `<svg class="st-badge" width="${s}" height="${s}" viewBox="0 0 24 24" aria-label="${rank}"><path d="M12 1.6 20.4 4.8v6.3c0 5.3-3.6 9.5-8.4 11.3C7.2 20.6 3.6 16.4 3.6 11.1V4.8z" fill="${c}" fill-opacity=".16" stroke="${c}" stroke-width="1.6"/><path d="M12 5.4 17 7.3v3.9c0 3.3-2.1 5.9-5 7.2-2.9-1.3-5-3.9-5-7.2V7.3z" fill="${c}"/>${t >= 4 ? '<path d="M12 8.4l1.05 2.15 2.35.33-1.7 1.66.4 2.34L12 13.77l-2.1 1.1.4-2.33-1.7-1.66 2.35-.33z" fill="#0b1220" fill-opacity=".55"/>' : ''}</svg>`;
  };
  const hue = n => [...n].reduce((a, c) => a + c.charCodeAt(0) * 7, 0) % 360;
  const av = (n, cls = '') => { const h = hue(n); return `<span class="st-av ${cls}" data-st-player="${esc(n)}" style="background:linear-gradient(135deg,hsl(${h},55%,48%),hsl(${(h + 40) % 360},55%,30%))">${esc(n.replace(/[^a-z0-9]/gi, '').slice(0, 2).toUpperCase() || '?')}</span>`; };
  const who = ([n, r], extra = '') => `<div class="st-who">${av(n)}<span><b class="st-pn" data-st-player="${esc(n)}">${esc(n)}</b><small>${badge(r, 13)}${r}${extra}</small></span></div>`;

  // ---------- Beispieldaten ----------
  const state = {
    world:'pass', wallet:0, earned:0, ledger:[], bonusUsed:0, today:0, rank:'Holz', wins:0, losses:0, streak:0, best:0, online:0, inplay:0,
    claimed:{}, histFilter:'all', board:'wins', liveFilter:'Alle', teamSize:'2v2', pickMode:'1v1', pickTeam:{}, twitch:false, match:null, epicName:'', epicOk:false, loggedIn:true,
    history:[], queue:null, pending:null, season:null, tasks:null, teams:[], invites:[], ranksPct:null, payouts:[],
  };
  // Epic-Namen: im Match sieht man unter dem ScrimPass-Namen den Epic-Namen zum Adden
  const EPIC = {kungfurafi:'KungFuRafi', ploxlucky:'PloxLucky', tronti:'Tronti FN', vdiscard:'vDiscard', klonzzz:'Klonzzz', YM:'YM ツ', shwww99:'shwww',
    philllll:'Philll', tinox:'TinoX', jarodimino:'Jarodimino', rarezfnr_1:'Rarez FNR', maideee:'Maide', noahprada:'Noah Prada', walidfn:'Walid FN'};
  const epic = n => n === ME ? (state.epicName || '–') : EPIC[n] || '–';
  // Laufende Matches: Spielstände gibt es nicht live -- nur die Phase und ob jemand auf Twitch streamt
  const LIVE = [];   // laufende Matches (vom Server)
  const DONE = [];   // gerade beendet (vom Server)
  const TEAMS = [];  // deine Teams (vom Server)
  const WEEKS = [{d:'16.–22.12.', s:'done'}, {d:'23.–29.12.', s:'live', tag:'Weihnachten'}, {d:'30.12.–5.1.', tag:'Silvester'}, {d:'6.–12.1.', tag:'Finale'}];
  const WEEK_POT = 50;
  // Zeilen: [Name, Rang, Wert, fehlende Bedingung]
  const CATS = {
    wins:{n:'Meiste Siege', short:'Siege', ic:'trophy', pot:20, unit:'Siege', col:'Siege', prize:[8, 4, 2.5, 1.5, 1, 1, 0.5, 0.5, 0.5, 0.5],
      desc:'Wer in der Woche die meisten Matches gewinnt.', tie:'Gleichstand: weniger gespielte Matches gewinnt', me:{v:9, place:58},
      rows:[['381n_','Diamant',81],['KING IS BACK','Master',59],['eqz_uziel','Diamant',46],['rarezfnr_1','Master',44],['vdiscard','Platin',39],['klonzzz','Master',38],
        ['tronti','Diamant',38],['vidaaa','Gold',37],['YM','Platin',36],['shwww99','Platin',35],['tarzyfnn','Master',33],['garciifn','Gold',31],['maideee','Platin',30],['sandro7','Platin',29],['ilyrare','Silber',28],['brixfn','Gold',27],['oskar.v','Platin',26],['teyla','Gold',25]]},
    streak:{n:'Siegesserie', short:'Serie', ic:'flame', pot:15, unit:'am Stück', col:'Serie', prize:[5, 3, 2, 1.5, 1, 1, 0.5, 0.5, 0.5],
      desc:'Die meisten Siege hintereinander – eine Niederlage beendet die Serie.', tie:'Gleichstand: wer die Serie zuerst erreicht hat', me:{v:4, place:31},
      rows:[['381n_','Diamant',17],['KING IS BACK','Master',14],['rarezfnr_1','Master',12],['eqz_uziel','Diamant',11],['ploxlucky','Gold',10,'nur 12 von 20 Matches'],['tronti','Diamant',10],
        ['klonzzz','Master',9],['YM','Platin',9],['vidaaa','Gold',8],['shanksvvs','Diamant',8],['garciifn','Gold',7],['tarzyfnn','Master',7],['voxylol','Gold',7],['sn0p1','Silber',6],['travi.7','Gold',6],['zyrofn','Platin',6],['lumenx','Gold',5],['dariuz','Silber',5],['kaii.fn','Platin',5],['novaa7','Bronze',4]]},
    matches:{n:'Meiste Matches', short:'Matches', ic:'swords', pot:15, unit:'Matches', col:'Matches', prize:[5, 3, 2, 1.5, 1, 1, 0.5, 0.5, 0.5],
      desc:'Alle Matches mit gemeldetem Ergebnis – Sieg oder Niederlage.', tie:'Gleichstand: mehr Siege gewinnt', me:{v:14, place:74},
      rows:[['garciifn','Gold',142],['381n_','Diamant',139],['munoz','Bronze',131],['xenno999','Holz',126,'Rang Bronze fehlt'],['vidaaa','Gold',118],['softy','Bronze',112],['eqz_uziel','Diamant',109],
        ['marrcc','Silber',104],['YM','Platin',101],['travi.7','Gold',97],['quickzzy','Bronze',95],['kobzyx6','Gold',93],['bosior2k','Silber',90],['laiaadiazz','Silber',88],['ferran_bh','Bronze',85],['roldan66','Bronze',82],['mexxi','Silber',80],['jolly.fn','Bronze',78]]},
  };
  const CRIT = [
    {t:'Epic-Konto verknüpft', ok:true, v:'', epic:true},
    {t:'Mindestens Rang Bronze', ok:true, v:'Gold'},
    {t:'20 Matches diese Woche', ok:false, v:'14 / 20', p:14 / 20},
    {t:'8 verschiedene Gegner', ok:true, v:'9 / 8'},
    {t:'Fair Play – keine Verwarnung', ok:true, v:'sauber'},
  ];
  let SEASON_END = Date.now();   // Ende der laufenden Saison-Woche (vom Server)

  // ---------- kleine Bausteine ----------
  const payNow = () => state.bonusUsed < RULES.bonusWins ? RULES.bonusPay : RULES.pay;
  // Was dein nächster Sieg wirklich bringt: Start-Bonus (erste 2 Matches) bzw. 0,20 -- live auf Twitch x1,5
  const payExpected = () => Math.round(payNow() * (state.tw && state.tw.bonusActive ? 1.5 : 1) * 100) / 100;
  const payChip = () => `<span class="st-pay-chip" title="${esc(state.tw && state.tw.bonusActive ? L('Stream-Bonus aktiv (×1,5)', 'Stream bonus active (×1.5)') : state.bonusUsed < RULES.bonusWins ? L(`Start-Bonus in deinen ersten ${RULES.bonusWins} Matches`, `Start bonus in your first ${RULES.bonusWins} matches`) : L('pro Sieg', 'per win'))}">+${fmtS(payExpected())}<span class="st-coin"></span>${state.tw && state.tw.bonusActive ? `<i>${I.twitch}</i>` : ''}</span>`;
  const ph = (title, sub, right = '', eyebrow = '') => `<div class="st-ph"><div>${eyebrow ? `<div class="st-label" style="color:var(--st); margin-bottom:8px">${eyebrow}</div>` : ''}<h1>${title}</h1>${sub ? `<p>${sub}</p>` : ''}</div>${right}</div>`;
  const pips = (n, cls) => Array.from({length:RULES.firstTo}, (_, i) => `<i class="${i < n ? cls : ''}"></i>`).join('');
  function countdown(fill){
    let s = Math.max(0, Math.floor((SEASON_END - Date.now()) / 1000));
    const d = Math.floor(s / 86400); s %= 86400; const h = Math.floor(s / 3600); s %= 3600; const m = Math.floor(s / 60); s %= 60;
    const p = v => String(v).padStart(2, '0');
    return `<div class="st-count ${fill ? 'fill' : ''}" data-st-count><div><b>${p(d)}</b><small>TAGE</small></div><div><b>${p(h)}</b><small>STD</small></div><div><b>${p(m)}</b><small>MIN</small></div><div><b>${p(s)}</b><small>SEK</small></div></div>`;
  }
  const PHASE = {play:['Läuft', ''], report:['Ergebnis wird gemeldet', 'gold'], wait:['Wartet auf Bestätigung', 'gold'], support:['Beim Support', 'violet']};
  const names = t => t.map(p => esc(Array.isArray(p) ? p[0] : p)).join(' · ');
  // wie names(), aber jeder Name öffnet seine Statistik
  const namesP = t => t.map(p => { const n = Array.isArray(p) ? p[0] : p; return `<span class="st-pn" data-st-player="${esc(n)}">${esc(n)}</span>`; }).join(' · ');
  const twUrl = n => 'https://www.twitch.tv/' + encodeURIComponent(String(n).replace(/[^a-z0-9_]/gi, '').toLowerCase());
  const runRow = (m, i) => `<div class="st-run" data-st-watch="${i}" role="button" tabindex="0" title="Match ansehen">
      <span class="st-tag">${m.mode}</span>
      <div class="side"><span class="st-avs">${m.a.map(p => av(p[0], 'sm')).join('')}</span><span class="nm">${namesP(m.a)}</span></div>
      <span class="vs">vs</span>
      <div class="side"><span class="st-avs">${m.b.map(p => av(p[0], 'sm')).join('')}</span><span class="nm">${namesP(m.b)}</span></div>
      <span class="st-pill ${PHASE[m.st][1]} sm st-run-st">${m.st === 'play' ? `<i class="st-dot"></i>Läuft · ${m.min ? m.min + ' Min.' : 'gerade'}` : PHASE[m.st][0]}</span>
      ${m.tw ? `<a class="st-tw-btn" href="${twUrl(m.tw.login || m.tw.n)}" target="_blank" rel="noopener" title="Stream auf Twitch öffnen">${I.twitch}<span>LIVE</span>${m.tw.v}</a>` : '<span class="st-run-tw"></span>'}
    </div>`;
  const doneRow = d => `<div class="st-done"><span class="st-tag">${d.mode}</span>
      <span class="txt"><b>${namesP(d.w)}</b> <span class="st-faint">gewinnt gegen</span> ${namesP(d.l)}<small>vor ${d.ago} Min. · ${d.how}</small></span>
      <span class="st-num st-mint">+${fmt(d.pay)}</span></div>`;
  const streamsCard = () => {
    const s = LIVE.filter(m => m.tw);
    return `<div class="st-card">
      <div class="st-mini-head"><span class="st-ic tw">${I.twitch}</span><div><h3>Live auf Twitch</h3><small>${s.length} Spieler streamen ihr Match</small></div></div>
      <div class="st-streams">${s.map(m => `<div class="st-stream">${av(m.tw.n)}<span class="txt"><b class="st-pn" data-st-player="${esc(m.tw.n)}">${esc(m.tw.n)}</b><small><span class="st-tag">${m.mode}</span> gegen ${namesP(m.a.some(p => p[0] === m.tw.n) ? m.b : m.a)}</small></span>
        <a class="st-tw-live" href="${twUrl(m.tw.login || m.tw.n)}" target="_blank" rel="noopener" title="Stream auf Twitch öffnen"><i></i>${m.tw.v}<span class="st-tw-go">${I.twitch}Ansehen</span></a></div>`).join('')}</div>
      <div class="st-tw-note">${I.zap}<span>Ab 5 Zuschauern auf deinem Stream gibt's <b>${L('×1,5', '×1.5')}</b> – <b>0,30 statt 0,20 Tokens</b> pro Sieg.</span></div>
    </div>`;
  };
  const doneCard = () => `<div class="st-card">
      <div class="st-mini-head"><span class="st-ic">${I.check}</span><div><h3>Gerade beendet</h3><small>Ergebnisse, sobald beide gemeldet haben</small></div></div>
      <div class="st-done-list">${DONE.map(doneRow).join('')}</div>
    </div>`;
  const STEPS = [
    ['search', 'Gegner finden', 'Modus wählen – wir suchen jemanden auf deinem Niveau.'],
    ['userplus', 'Adden & Lobby', 'Du siehst ScrimPass- und Epic-Namen. Adden, der Host öffnet die Map.'],
    ['swords', `First to ${RULES.firstTo} +2`, `Wer zuerst ${RULES.firstTo} Runden holt – mit 2 Runden Vorsprung –, gewinnt das Match.`],
    ['flag', 'Melden & kassieren', `Ab ${RULES.reportAfter} Min. meldet ihr Sieg oder Niederlage – dann gibt's Tokens.`],
  ];
  const steps = () => `<div class="st-steps">${STEPS.map(([ic, t, d], i) => `<div class="st-step"><div class="n">${I[ic]}</div><div class="k">SCHRITT ${i + 1}</div><b>${t}</b><small>${d}</small></div>`).join('')}</div>`;

  // ---------- Seiten ----------
  const R = {};
  const MODES = [
    {m:'1v1', n:'Solo', ic:'user', q:54, wait:'~30 s'},
    {m:'2v2', n:'Duo', ic:'users', q:152, wait:'~20 s'},
    {m:'3v3', n:'Trio', ic:'users3', q:54, wait:'~45 s'},
  ];
  const activeMatch = () => state.match && !state.match.result ? state.match : null;
  // Epic-Name immer mit Kopier-Knopf daneben – damit man sich schneller addet
  const epicCopy = n => n && n !== '–' ? `<button class="st-copy" data-copy="${esc(n)}" title="Epic-Namen kopieren" aria-label="Epic-Namen kopieren">${I.copy}</button>` : '';
  const epicTag = n => `<span class="st-epic"><i>EPIC</i>${esc(n)}${epicCopy(n)}</span>`;
  const meRow = (n, rank, wins, sub) => `<div class="st-qp">${av(n, 'lg')}<div><b>${esc(n)}</b><small>${epicTag(epic(n))}</small></div>
      <span class="st-qp-r">${badge(rank, 15)} ${rank}<small>${sub || de(wins) + ' Siege'}</small></span></div>`;
  function rewardCard(){
    const p = payNow();
    return `<div class="st-card st-reward">
      <div class="st-label">Dein nächster Sieg</div>
      <div class="st-reward-big"><b>+${fmtS(p)}</b><span>Tokens</span></div>
      ${state.bonusUsed < RULES.bonusWins ? `<div class="st-note" style="margin-top:4px"><span>${L(`0,50 in deinen ersten ${RULES.bonusWins} Matches`, `0.50 in your first ${RULES.bonusWins} matches`)}</span><span class="st-pips">${Array.from({length:RULES.bonusWins}, (_, i) => `<i class="${i < state.bonusUsed ? 'on' : ''}"></i>`).join('')}</span></div>` : ''}
      <div class="st-reward-rows">
        <div><span>Heute verdient</span><b>${fmt(state.today)} <small>Tokens · kein Tageslimit</small></b></div>
        <div><span>Token-Konto</span><b>${fmt(state.wallet)} <small>${state.wallet >= RULES.payoutAt ? 'Tokens · auszahlbar' : '/ ' + RULES.payoutAt + ' Tokens'}</small></b></div>
        <div class="st-bar sm"><i style="width:${Math.min(100, state.wallet / RULES.payoutAt * 100)}%"></i></div>
      </div>
      <button class="st-link" data-st-convert>${L('Tokens auszahlen', 'Withdraw tokens')} ${I.arrow.replace('<svg', '<svg width="14" height="14"')}</button>
    </div>`;
  }
  function rankCard(){
    const i = RANKS.findIndex(r => r.k === state.rank), cur = RANKS[i], next = RANKS[i + 1];
    const rw = state.rankWins || 0, pct = next ? Math.round((rw - cur.min) / (next.min - cur.min) * 100) : 100;
    return `<div class="st-card">
      <div class="st-mini-head">${badge(state.rank, 38)}<div><h3>${state.rank} · ${de(rw)} Siege</h3><small>${next ? `Noch ${next.min - rw} Siege bis ${next.k}` : 'Höchster Rang'}</small></div><button class="st-link" data-go="st-ranks">Ränge</button></div>
      <div class="st-bar sm"><i style="width:${pct}%"></i></div>
      <div class="st-note"><span>Nur Siege zählen</span><span>Niederlagen kosten nichts</span></div>
    </div>`;
  }
  // Twitch: echter Status von /api/twitch (verknüpft? live? Zuschauer? Fortnite?) – ohne Twitch-App bleibt es eine Vorschau
  function twitchLine(){
    const t = state.tw;
    if(!state.twitch) return `<b>Twitch (optional)</b><small>Ab 5 Zuschauern auf deinem Stream gibt's <b>0,30 statt 0,20 Tokens</b> pro Sieg.</small>`;
    if(!t || !t.connected) return `<b>Twitch verbunden</b><small>Ab 5 Zuschauern auf deinem Stream gibt's <b>0,30 statt 0,20 Tokens</b> pro Sieg.</small>`;
    const ch = `<a class="st-tw-ch" href="${esc(t.url)}" target="_blank" rel="noopener">${esc(t.displayName || t.login)}</a>`;
    if(!t.live) return `<b>Twitch verbunden</b> · ${ch}<small>Gerade nicht live – starte deinen Stream, dann zählt der Bonus automatisch.</small>`;
    return `<b>Twitch verbunden</b> · ${ch} <span class="st-twc">● LIVE</span><small>${t.bonusActive ? `${t.viewers} Zuschauer – der Bonus ist aktiv: <b>0,30 statt 0,20 Tokens</b> pro Sieg.` : t.viewers < t.minViewers ? `${t.viewers} Zuschauer – ab ${t.minViewers} Zuschauern gibt's den Bonus.` : 'Der Bonus zählt nur, wenn dein Stream Fortnite zeigt.'}</small>`;
  }
  async function loadTwitch(){
    try {
      const r = await fetch('/api/twitch');
      if(!r.ok) return;
      state.tw = await r.json();
      if(state.tw.configured) state.twitch = !!state.tw.connected;
    } catch(e){}
  }
  // Admins: in der Scrim-Tokens-Welt führt „Admin“ zum Scrim-Tokens-Admin
  function addAdminLink(){
    const na = document.getElementById('nav-admin');
    if(!na || na.hidden || document.getElementById('nav-st-admin')) return;
    const a = na.cloneNode(true);
    a.id = 'nav-st-admin'; a.href = '/admin/scrimtokens'; a.hidden = false;
    // getrennte Version: im Scrim-Tokens-Menü ganz unten "Admin" -> Scrim-Tokens-Admin; im ScrimPass-Menü bleibt "Admin" -> ScrimPass-Admin
    const stNav = document.querySelector('[data-world-nav="tokens"]');
    if(stNav && !document.body.classList.contains('merged')){
      let g = stNav.querySelector('.st-admin-group');
      if(!g){ const l = document.createElement('div'); l.className = 'nav-label'; l.textContent = 'Admin'; g = document.createElement('div'); g.className = 'nav-group st-admin-group'; stNav.append(l, g); }
      g.appendChild(a);
    } else {
      [...a.childNodes].filter(n => n.nodeType === 3 && n.nodeValue.trim()).forEach(n => { n.nodeValue = 'Scrim-Tokens-Admin'; });
      na.after(a);
    }
  }
  const stNote = msg => { if(typeof toast === 'function') toast(msg); };
  // Vor dem Launch (Map-Update): Countdown statt Suche -- Admins können trotzdem testen
  const launchSoon = () => !!(state.launchAt && utc(state.launchAt) > Date.now());
  // Suche bis zum Launch für ALLE mit Schloss gesperrt -- Admins können sie nur bewusst für diese Sitzung zum Testen freischalten
  const prelaunchUI = () => launchSoon() && !(state.isAdmin && sessionStorage.getItem('stAdminTest') === '1');
  function launchCard(){
    const d = new Date(utc(state.launchAt));
    const when = d.toLocaleDateString(EN ? 'en-GB' : 'de-DE', {weekday:'long', day:'numeric', month:'long'}) + ' · ' + d.toLocaleTimeString(EN ? 'en-GB' : 'de-DE', {hour:'2-digit', minute:'2-digit'}) + (EN ? '' : ' Uhr');
    let x = Math.max(0, Math.floor((d - Date.now()) / 1000));
    const dd = Math.floor(x / 86400); x %= 86400; const h = Math.floor(x / 3600); x %= 3600; const m = Math.floor(x / 60); const sec = x % 60;
    const p = v => String(v).padStart(2, '0');
    return `<div class="st-card st-launch">
      <div class="st-launch-l"><span class="st-pill gold">${I.clock}${L('Bald geht’s los', 'Coming soon')}</span>
        <h2>${L('Scrim Tokens startet', 'Scrim Tokens starts')} ${esc(when)}</h2>
        <p>${L('Wir machen gerade die letzten Updates an der Realistics-Map. Ab dem Start kannst du 1v1, 2v2 und 3v3 spielen, Turniere laufen – und jeder Sieg zählt für deinen Rang.', "We're putting the finishing touches on the Realistics map. From the start you can play 1v1, 2v2 and 3v3, tournaments run – and every win counts for your rank.")}</p>
        ${state.isAdmin ? `<p class="st-launch-admin">${prelaunchUI()
            ? `${L('Admin:', 'Admin:')} <button type="button" data-st-admintest="1">${L('Suche trotzdem zum Testen freischalten', 'Unlock search for testing')}</button>`
            : `${L('Admin-Testmodus: Suche ist nur für dich offen.', 'Admin test mode: search is open for you only.')} <button type="button" data-st-admintest="0">${L('Wieder sperren', 'Lock again')}</button>`}</p>` : ''}
        <div class="st-launch-facts"><span>${I.swords}1v1 · 2v2 · 3v3</span><span>${I.trophy}${L('Let’s Max Turnier · Sa 18:00', 'Let’s Max tournament · Sat 18:00')}</span><span>${I.coins}${L('Winter-Saison ab Fr 8.1.', 'Winter season from Fri 8 Jan')}</span></div></div>
      <div class="st-count st-launch-count" data-st-launch><div><b>${p(dd)}</b><small>${L('TAGE', 'DAYS')}</small></div><div><b>${p(h)}</b><small>${L('STD', 'HRS')}</small></div><div><b>${p(m)}</b><small>MIN</small></div><div><b>${p(sec)}</b><small>${L('SEK', 'SEC')}</small></div></div>
    </div>`;
  }
  document.addEventListener('click', e => {
    const b = e.target.closest('[data-st-admintest]'); if(!b) return;
    if(b.dataset.stAdmintest === '1') sessionStorage.setItem('stAdminTest', '1'); else sessionStorage.removeItem('stAdminTest');
    rerender();
  });
  setInterval(() => {                // Countdown jede Sekunde; zum Launch die Seite einmal neu zeichnen (Suche frei)
    const el = document.querySelector('[data-st-launch]'); if(!el) return;
    if(!launchSoon()){ rerender(); return; }
    const tmp = document.createElement('div'); tmp.innerHTML = launchCard(); el.replaceWith(tmp.querySelector('[data-st-launch]'));
  }, 1000);
  R['st-play'] = () => {
    const am = activeMatch(), mode = state.pickMode;
    const teams = TEAMS.filter(t => t.mode === mode);
    const tIdx = Math.min(state.pickTeam[mode] || 0, Math.max(0, teams.length - 1));
    const team = teams[tIdx];
    // Der Suchen-Knopf sitzt direkt im gewählten Modus – ohne Scrollen sichtbar
    const goBtn = !state.loggedIn ? `<a class="st-btn st-q-mgo" href="/login">${I.lock}Anmelden</a>`
      : prelaunchUI() ? `<button class="st-btn st-q-mgo st-locked" disabled title="${L('Gesperrt bis Samstag, 2.1. um 15:00 Uhr', 'Locked until Saturday 2 Jan at 15:00')}">${I.lock}${L('Gesperrt · ab Sa 15:00', 'Locked · from Sat 15:00')}</button>`
      : state.epicOk ? `<button class="st-btn st-q-mgo" data-st-search ${am ? 'disabled title="Du hast schon ein laufendes Match"' : ''}>${I.search}${L('Suchen', 'Search')}${payChip()}</button>`
      : `<button class="st-btn st-q-mgo" data-st-conn>${I.lock}Epic verknüpfen</button>`;
    const checksSec = cls => `
        <div class="st-q-sec ${cls}">
          <div class="st-label">Vor dem Start</div>
          <div class="st-checks">
            ${!state.loggedIn ? `<div class="need"><span class="ck">${I.lock}</span><span><b>Nicht angemeldet</b><small>Dein ScrimPass-Konto gilt auch hier – einmal anmelden, dann bist du auf beiden Seiten eingeloggt.</small></span><a class="st-btn sm" href="/login">Anmelden</a></div>`
              : state.epicOk ? `<div class="ok"><span class="ck">${I.check}</span><span><b>Epic-Konto verknüpft</b> · ${esc(epic(ME))}${epicCopy(epic(ME))}<small>Übernommen aus deinem ScrimPass-Konto – diesen Namen sieht dein Gegner zum Adden.</small></span></div>`
              : `<div class="need"><span class="ck">${I.alert}</span><span><b>Epic-Konto fehlt</b><small>Ohne Epic-Namen kann dein Gegner dich nicht adden.</small></span><button class="st-btn sm" data-st-conn>Verknüpfen</button></div>`}
            <div class="ok st-mapline"><span class="ck">${I.map}</span><span><b>Realistics</b> ·<span class="st-mapcode-big">${MAPCODE}</span><small>Tokens gibt's nur für Matches auf dieser Map.</small></span>
              <button class="st-btn ghost sm" data-st-copy="${MAPCODE}">${I.copy}Kopieren</button></div>
            <div class="${state.twitch ? 'ok' : 'opt'}"><span class="ck">${state.twitch ? I.check : I.twitch}</span><span>${twitchLine()}</span>
              <span class="st-pill violet st-tw-x">${L('×1,5', '×1.5')}</span>
              <button class="st-btn ${state.twitch ? 'ghost' : 'sec'} sm" data-st-twitch>${state.twitch ? 'Trennen' : 'Verbinden'}</button></div>
          </div>
        </div>`;
    return `
    ${launchSoon() ? launchCard() : ''}
    ${am ? `<div class="st-active">${av(am.opp[0].sp, 'lg')}<div><b>Du hast ein laufendes Match</b><small><span class="st-tag">${am.mode}</span> gegen ${names(am.opp.map(p => [p.sp]))} · seit ${Math.max(1, Math.round((Date.now() - am.start) / 60000))} Min.</small></div><button class="st-btn" data-go="st-match">Zum Match ${I.arrow}</button></div>` : ''}
    ${ph('Match finden', `Kostenlos und ohne Einsatz – First to ${RULES.firstTo} +2 auf der Realistics-Map.`, `<span class="st-pill"><i class="st-dot"></i><span>${MODES.reduce((a, x) => a + x.q, 0)} suchen gerade</span></span>`)}
    <div class="st-grid c1">
      <div class="st-card st-q ${state.qFit || ''}">
        <div class="st-q-sec">
          <div class="st-label">Modus</div>
          <div class="st-q-modes" data-sel="${MODES.findIndex(x => x.m === mode)}">${MODES.map(x => { const on = x.m === mode; return `<div class="st-q-mode ${on ? 'on' : ''}" data-st-pick="${x.m}" role="button" tabindex="0" aria-pressed="${on}">
            <span class="st-ic">${I[x.ic]}</span><span class="t"><b>${x.m}</b><span>${x.n}</span></span>
            <small><i class="st-dot"></i>${x.q} in der Suche · ${x.wait}</small>${on ? goBtn : ''}</div>`; }).join('')}</div>
        </div>
        ${state.loggedIn ? `        <div class="st-q-sec st-q-you ${mode === '1v1' ? 'solo' : ''}">
          <div class="st-label">${mode === '1v1' ? 'Du spielst' : 'Dein Team'}</div>
          ${mode === '1v1' ? meRow(ME, state.rank, state.rankWins || 0) : `
            <div class="st-q-teams">${teams.map((t, i) => `<button class="st-q-team ${i === tIdx ? 'on' : ''}" data-st-team="${i}">
              <span class="st-avs">${[ME, ...t.mates].map(n => av(n)).join('')}</span><span class="t"><b>${esc(t.n)}</b><small>${badge(t.rank, 12)} ${t.rank} · ${t.rec}</small></span>
              <span class="st-q-on">${(t.online || []).map(n => `<i title="${esc(n)} ist online"></i>`).join('')}${(t.online || []).length} online</span></button>`).join('')}
              <button class="st-q-team add" data-go="st-teams">${I.userplus}<span class="t"><b>Neues ${mode}-Team</b><small>Mates per ScrimPass-Namen einladen</small></span></button></div>
            ${team ? `<div class="st-q-mates">${[ME, ...team.mates].map(n => `<span>${av(n, 'sm')}<b>${esc(n)}</b><small>${esc(epic(n))}</small>${epicCopy(epic(n))}</span>`).join('')}</div>` : ''}`}
        </div>` : ''}
        ${checksSec('')}
      </div>
    </div>
    ${state.loggedIn ? `<div class="st-grid c2">${rewardCard()}${rankCard()}</div>` : ''}
    <div class="st-card"><div class="st-h2"><h2>So läuft ein Match</h2><span class="aside">meist 10–15 Minuten vom Klick bis zu den Tokens</span></div>${steps()}</div>
    <div class="st-grid c2">${doneCard()}${streamsCard()}</div>`;
  };
  // ---------- Live-Matches + dein Match-Raum ----------
  const voteMs = m => (m && m.tour ? (m.tour.voteSec || 60) * 1000 : RULES.voteMinutes * 60000);
  const mmss = v => `${Math.floor(v / 60)}:${String(v % 60).padStart(2, '0')}`;
  const left = ms => mmss(Math.max(0, Math.ceil(ms / 1000)));
  const hhmm = (d = new Date()) => `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  function mPhase(m){
    if(m.result) return 'done';
    if(m.ticket) return 'support';
    if(m.undoUntil && Date.now() < m.undoUntil) return 'undo';
    if(m.undoUntil) return 'settling';
    if(m.myVote === 'w' && !m.oppVote) return 'wait';
    if(m.oppVote === 'w' && !m.myVote) return 'confirm';
    if(Date.now() < m.unlockAt) return 'play';
    return 'report';
  }
  const PH_PILL = {play:['Läuft', ''], report:['Ergebnis melden', 'gold'], wait:['Wartet auf Bestätigung', 'gold'],
    confirm:['Bitte bestätigen', 'gold'], support:['Beim Support', 'violet'], done:['Beendet', 'muted'], undo:['Meldung gesendet', 'gold'], settling:['Wird gewertet', 'gold']};
  const REASONS = [['noshow', 'Gegner ist nicht erschienen'], ['false', 'Gegner meldet ein falsches Ergebnis'],
    ['cheat', 'Regelverstoß oder Cheating'], ['tech', 'Technisches Problem / Abbruch'], ['other', 'Etwas anderes']];

  function actionHTML(m, ph){
    const o = m.opp[0], oN = esc(o.sp), oE = esc(o.epic), host = m.me.find(p => p.host) ? 'me' : 'opp';
    if(ph === 'play'){
      const pct = Math.min(100, (Date.now() - m.start) / (m.unlockAt - m.start) * 100);
      return `<div class="st-todo2">
          <div class="${m.iAdded ? 'ok' : ''}"><span class="n">${m.iAdded ? I.check : 1}</span><span class="t"><b>${m.mode === '1v1' ? `${oE} adden` : 'Gegner adden'}</b><small>${m.mode === '1v1' ? 'Epic-Namen kopieren und in Fortnite als Freund hinzufügen.' : 'Alle Epic-Namen stehen oben – einer pro Team reicht.'}</small></span>
            ${m.iAdded ? `<span class="st-pill sm">${I.check}Erledigt</span>` : `<button class="st-btn sm" data-m="added">Hab geaddet</button>`}</div>
          <div class="${m.theyAdded ? 'ok' : ''}"><span class="n">${m.theyAdded ? I.check : 2}</span><span class="t"><b>${host === 'me' ? 'Du bist Host' : `${oN} ist Host`}</b><small>${host === 'me' ? `Realistics-Map öffnen und ${oE} in deine Party einladen.` : `Nimm die Party-Einladung von ${oE} an.`}</small></span>
            <button class="st-btn ghost sm" data-m="copy" data-v="${MAPCODE}">${I.copy}${MAPCODE}</button></div>
          <div><span class="n">3</span><span class="t"><b>First to ${RULES.firstTo} +2 spielen</b><small>Wer zuerst ${RULES.firstTo} Runden gewinnt – mit 2 Runden Vorsprung –, hat das Match gewonnen.</small></span></div>
        </div>
        <div class="st-lock"><div class="st-lock-top"><span>${I.lock}Ergebnis melden ab <b>${hhmm(new Date(m.unlockAt))}</b></span><b class="st-num" data-clock="unlock">${left(m.unlockAt - Date.now())}</b></div>
          <div class="st-bar sm"><i data-clockbar style="width:${pct}%"></i></div></div>`;
    }
    if(ph === 'undo' || ph === 'settling'){
      const won = m.myVote === 'w', sec = Math.max(0, Math.ceil((m.undoUntil - Date.now()) / 1000));
      return `<div class="st-waitbox st-undobox"><div class="st-wring" data-ring-undo style="--p:${(1 - sec / RULES.undoSec) * 100}"><b class="st-num" data-clock="undo">${sec}</b></div>
        <div><h3>${won ? 'Du hast „gewonnen“ gemeldet' : 'Du hast „verloren“ gemeldet'}</h3><p>${ph === 'undo' ? `Aus Versehen gedrückt? Du hast noch <b data-clock="undo-s">${sec} Sekunden</b> zum Rückgängigmachen. Danach zählt die Meldung${won ? '' : ' und das Match ist entschieden'}.` : 'Die Meldung zählt jetzt – einen Moment …'}</p>
        ${ph === 'undo' ? `<button class="st-btn ghost sm" data-m="undo">${I.repeat}Rückgängig machen</button>` : ''}</div></div>`;
    }
    if(ph === 'report') return `<div class="st-report">
        <h3>Wer hat gewonnen?</h3>
        <div class="st-report-btns"><button class="st-vote w" data-m="win">${I.trophy}<b>Ich habe gewonnen</b><small>${m.tour ? L('weiter in die nächste Runde', 'on to the next round') : `+${fmt(payNow())} Tokens nach Bestätigung`}</small></button>
          <button class="st-vote l" data-m="loss">${I.hand}<b>Ich habe verloren</b><small>${oN} gewinnt das Match</small></button></div>
        <p>Ein Klick reicht – ${RULES.undoSec} Sekunden lang kannst du es noch rückgängig machen. Meldet nur einer einen Sieg, zählt er nach ${m.tour ? '1 Minute' : RULES.voteMinutes + ' Minuten'} automatisch.</p></div>`;
    if(ph === 'wait') return `<div class="st-waitbox"><div class="st-wring" data-ring style="--p:${(1 - (m.deadline - Date.now()) / voteMs(m)) * 100}"><b class="st-num" data-clock="deadline">${left(m.deadline - Date.now())}</b></div>
        <div><h3>Sieg gemeldet – warte auf ${oN}</h3><p>Bestätigt ${oN} nicht bis <b>${hhmm(new Date(m.deadline))}</b>, bekommst du den Sieg automatisch. Meldet ${oN} ebenfalls einen Sieg, prüft der Support das Match.</p></div></div>`;
    if(ph === 'confirm') return `<div class="st-report">
        <h3>${oN} meldet einen Sieg</h3>
        <div class="st-report-btns"><button class="st-vote n" data-m="loss">${I.hand}<b>Stimmt, ich habe verloren</b><small>Match wird beendet</small></button>
          <button class="st-vote l" data-m="win">${I.flag}<b>Stimmt nicht, ich habe gewonnen</b><small>Support prüft das Match</small></button></div>
        <p>Ohne Antwort zählt der Sieg von ${oN} automatisch in <b class="st-num" data-clock="deadline">${left(m.deadline - Date.now())}</b>.</p></div>`;
    if(ph === 'support'){
      const t = m.ticket, n = (t.mine ? 1 : 0) + (t.theirs ? 1 : 0);
      const stp = [['Fall eröffnet', 1], [`Replays ${n}/2`, n === 2 ? 1 : 0], ['Support prüft', n === 2 ? .5 : 0], ['Entscheidung', 0]];
      return `<div class="st-ticket">
        <div class="st-ticket-head"><span class="st-ic violet">${I.headset}</span><div><b>Support-Fall #${t.no}</b><small>${esc(t.reason)} · seit ${t.at}</small></div><span class="st-pill violet sm">In Prüfung</span></div>
        <div class="st-tl">${stp.map(([s, d]) => `<span class="${d === 1 ? 'ok' : d ? 'now' : ''}">${s}</span>`).join('')}</div>
        <label class="st-drop ${t.mine ? 'ok' : ''}"><input type="file" accept=".replay" data-m-file hidden>
          <span class="st-ic ${t.mine ? '' : 'violet'}">${t.mine ? I.check : I.upload}</span>
          <span><b>${t.mine ? esc(t.mine) : 'Dein Replay hochladen'}</b><small>${t.mine ? 'Hochgeladen – danke!' : 'Fortnite speichert es unter %LOCALAPPDATA%\\FortniteGame\\Saved\\Demos'}</small></span>
          ${t.mine ? '' : '<span class="st-btn sec sm">Datei wählen</span>'}</label>
        <div class="st-tk-rows"><span>${av(m.me[0].sp, 'sm')}Dein Replay <b class="${t.mine ? 'st-mint' : 'st-faint'}">${t.mine ? '✓ da' : 'fehlt'}</b></span>
          <span>${av(o.sp, 'sm')}${oN} <b class="${t.theirs ? 'st-mint' : 'st-faint'}">${t.theirs ? '✓ da' : 'wartet …'}</b></span></div>
        <p class="st-tk-note">Bis zur Entscheidung – meist innerhalb von 24 Std. – ist das Match eingefroren. Schreib dem Support gern im Chat, was passiert ist.</p>
      </div>`;
    }
    // beendet
    if(m.result === 'void') return `<div class="st-result l"><div class="medal">${I.ban}</div>
        <div><h3>Match annulliert</h3><p>Dieses Match zählt nicht – es gibt keine Tokens. Bei Fragen hilft dir der Support.</p></div>
        <div class="st-result-btns"><button class="st-btn ghost" data-m="close">Schließen</button><button class="st-btn" data-m="next">${I.swords}Nächstes Match</button></div></div>`;
    const win = m.result === 'won';
    return `<div class="st-result ${win ? 'w' : 'l'}">
        ${win ? `<div class="st-conf">${Array.from({length:30}, (_, i) => `<i style="left:${(i * 37) % 100}%; background:${['#4fe3b5', '#8ff0d1', '#f6c453', '#a995ff'][i % 4]}; animation-delay:${(i % 7) * .07}s"></i>`).join('')}</div>` : ''}
        <div class="medal">${win ? I.trophy : I.hand}</div>
        <div><h3>${win ? `Sieg! +${fmt(m.pay)} Tokens` : 'GG – Niederlage eingetragen'}</h3>
          <p>${win ? `${esc(m.how)}. Die Tokens liegen auf deinem Token-Konto (jetzt ${fmt(state.wallet)} Tokens).` : `${esc(m.how)}. Niederlagen kosten nichts – dein Rang zählt nur Siege.`}</p></div>
        <div class="st-result-btns"><button class="st-btn ghost" data-m="close">Schließen</button><button class="st-btn" data-m="next">${I.swords}Nächstes Match</button></div>
      </div>`;
  }

  const PHASE_LBL = {play:['Match läuft', ''], report:['Ergebnis melden', 'gold'], wait:['Warte auf Bestätigung', 'gold'],
    confirm:['Bitte bestätigen', 'gold'], support:['Beim Support', 'violet'], done:['Beendet', 'muted'], undo:['Meldung gesendet', 'gold'], settling:['Wird gewertet', 'gold']};
  const voteTag = (v, mine) => v === 'w' ? `<span class="st-vt w">${I.trophy}Sieg</span>` : v === 'l' ? `<span class="st-vt l">Niederlage</span>`
    : `<span class="st-vt"><i></i>Offen</span>`;
  function sideCard(m, mine){
    const team = mine ? m.me : m.opp, lead = team[0], vote = mine ? m.myVote : m.oppVote;
    const host = team.some(p => p.host), added = mine ? m.iAdded : m.theyAdded;
    const row = p => `<div class="st-sp ${team.length > 1 ? 'sm' : ''}">
        ${av(p.sp, team.length > 1 ? 'lg' : 'xl')}
        <div class="txt"><b><span class="st-pn" data-st-player="${esc(p.sp)}">${esc(p.sp)}</span>${p.me ? '<span class="you">Du</span>' : ''}${p.tw ? '<span class="st-twc">● LIVE</span>' : ''}</b>
          ${epicTag(p.epic)}
          <small>${badge(p.rank, 13)}<span style="color:${RC[p.rank]}">${p.rank}</span> · ${de(p.wins)} Siege</small></div>
      </div>`;
    const tw = team.reduce((a, p) => a + p.wins, 0);
    return `<div class="st-side ${mine ? 'me' : ''}">
      <div class="st-side-head"><span class="lbl">${m.spectator ? (team.length > 1 ? (mine ? 'Team 1' : 'Team 2') : (mine ? 'Spieler 1' : 'Spieler 2')) : mine ? (team.length > 1 ? 'Dein Team' : 'Du') : (team.length > 1 ? 'Gegner-Team' : 'Gegner')}</span>${host ? '<span class="host">Host</span>' : ''}${voteTag(vote, mine)}</div>
      <div class="st-side-body">${team.map(row).join('')}
        <div class="st-side-stats">
          <div><span>Siege gesamt</span><b>${de(tw)}</b></div>
          <div><span>Rang</span><b style="color:${RC[lead.rank]}">${lead.rank}</b></div>
          <div><span>Spieler</span><b>${team.length}</b></div>
          <div class="win"><span>Pro Sieg</span><b class="st-mint">+${fmt(mine && !m.spectator ? payNow() : RULES.pay)} <small>Tokens</small></b></div>
        </div>
        <div class="st-side-add ${added ? 'on' : ''}">${m.spectator ? (added ? I.check + 'Hat den Gegner geaddet' : 'Noch nicht geaddet') : added ? I.check + (mine ? `Du hast ${esc(m.opp[0].epic)} geaddet` : 'Hat dich als Freund geaddet') : (mine ? 'Noch nicht geaddet' : 'Hat dich noch nicht geaddet')}
          ${mine && !added && !m.spectator ? '<button class="st-btn sm" data-m="added">Hab geaddet</button>' : ''}</div>
      </div>
    </div>`;
  }
  function centerHTML(m, ph){
    if(m.spectator) return centerSpec(m, ph);
    const o = esc(m.opp[0].sp);
    const lbl = {undo:'Meldung gesendet', settling:'Wird gewertet', play:'Match läuft', report:'Wer hat gewonnen?', wait:`Warte auf ${o}`, confirm:`${o} meldet Sieg`, support:'Beim Support', done:m.result === 'won' ? 'Sieg' : m.result === 'void' ? 'Annulliert' : 'Niederlage'}[ph];
    let body = '';
    if(ph === 'play') body = `<div class="st-cbox"><span>${I.lock}Melden ab ${hhmm(new Date(m.unlockAt))}</span><b class="st-num" data-clock="unlock">${left(m.unlockAt - Date.now())}</b>
        <div class="st-bar sm"><i data-clockbar style="width:${Math.min(100, (Date.now() - m.start) / (m.unlockAt - m.start) * 100)}%"></i></div></div>`;
    if(ph === 'report') body = `<button class="st-cbtn w" data-m="win">${I.trophy}Ich habe gewonnen</button><button class="st-cbtn l" data-m="loss">${I.hand}Ich habe verloren</button>
        <small class="st-cnote">Ein Klick reicht – ${RULES.undoSec} s lang rückgängig machbar</small>`;
    if(ph === 'undo' || ph === 'settling'){ const sec = Math.max(0, Math.ceil((m.undoUntil - Date.now()) / 1000));
      body = `<div class="st-wring" data-ring-undo style="--p:${(1 - sec / RULES.undoSec) * 100}"><b class="st-num" data-clock="undo">${sec}</b></div>
        ${ph === 'undo' ? `<button class="st-cbtn n" data-m="undo">${I.repeat}Rückgängig</button><small class="st-cnote">${m.myVote === 'w' ? '„Gewonnen“' : '„Verloren“'} zählt in <b data-clock="undo-s">${sec} Sekunden</b></small>` : `<small class="st-cnote">Die Meldung zählt jetzt …</small>`}`; }
    if(ph === 'wait') body = `<div class="st-wring" data-ring style="--p:${(1 - (m.deadline - Date.now()) / voteMs(m)) * 100}"><b class="st-num" data-clock="deadline">${left(m.deadline - Date.now())}</b></div>
        <small class="st-cnote">Ohne Antwort gewinnst du um ${hhmm(new Date(m.deadline))} automatisch</small>`;
    if(ph === 'confirm') body = `<button class="st-cbtn n" data-m="loss">${I.hand}Stimmt, ich habe verloren</button><button class="st-cbtn l" data-m="win">${I.flag}Stimmt nicht – ich habe gewonnen</button>
        <small class="st-cnote">Ohne Antwort zählt sein Sieg in <b class="st-num" data-clock="deadline">${left(m.deadline - Date.now())}</b></small>`;
    if(ph === 'support') body = `<div class="st-cbox sup"><span>${I.headset}Fall #${m.ticket.no}</span><b class="st-num">${(m.ticket.mine ? 1 : 0) + (m.ticket.theirs ? 1 : 0)}/2</b><small>Replays hochgeladen</small></div>`;
    if(ph === 'done') body = m.result === 'won' ? `<div class="st-cwin">+${fmtS(m.pay)}<small>Tokens</small></div><button class="st-cbtn w" data-m="next">${I.swords}Nächstes Match</button>`
        : `<div class="st-cwin gg">GG</div><button class="st-cbtn w" data-m="next">${I.swords}Nächstes Match</button>`;
    return `<div class="st-center ${ph}">
      <div class="st-vs">VS</div>
      <div class="st-clbl ${PHASE_LBL[ph][1]}">${lbl}</div>
      ${body}
      ${['play', 'report', 'wait', 'confirm', 'undo'].includes(ph) ? `<button class="st-cstaff" data-m="problem">${I.alert}Problem melden</button>` : ''}
    </div>`;
  }
  function centerSpec(m, ph){
    const a = esc(m.me[0].sp), b = esc(m.opp[0].sp), dl = m.deadline;
    const lbl = {play:'Match läuft', report:'Ergebnis wird gemeldet', wait:`${a} meldet Sieg`, confirm:`${b} meldet Sieg`, support:'Beim Support', done:'Beendet'}[ph];
    let body = '';
    if(ph === 'play') body = `<div class="st-cbox"><span>${I.lock}Melden ab ${hhmm(new Date(m.unlockAt))}</span><b class="st-num" data-clock="unlock">${left(m.unlockAt - Date.now())}</b>
        <div class="st-bar sm"><i data-clockbar style="width:${Math.min(100, (Date.now() - m.start) / (m.unlockAt - m.start) * 100)}%"></i></div></div>`;
    if(ph === 'report') body = `<small class="st-cnote">Die Spieler melden gleich, wer gewonnen hat.</small>`;
    if(ph === 'wait' || ph === 'confirm') body = `<div class="st-wring" data-ring style="--p:${(1 - (dl - Date.now()) / voteMs(m)) * 100}"><b class="st-num" data-clock="deadline">${left(dl - Date.now())}</b></div>
        <small class="st-cnote">Das andere Team hat bis ${hhmm(new Date(dl))} zum Bestätigen</small>`;
    if(ph === 'support') body = `<div class="st-cbox sup"><span>${I.headset}Fall #${m.ticket ? m.ticket.no : ''}</span><small>Der Support prüft das Match</small></div>`;
    if(m.admin && m.status !== 'done' && m.status !== 'void') body += `<div class="st-admin-dec"><small>${L('Support-Entscheidung', 'Support decision')}</small>
        <button class="st-cbtn w" data-adm-dec="a">${I.trophy}${L('Sieg', 'Win')} ${a}</button><button class="st-cbtn w" data-adm-dec="b">${I.trophy}${L('Sieg', 'Win')} ${b}</button>
        <button class="st-cbtn l" data-adm-dec="void">${I.x}${L('Annullieren', 'Void')}</button></div>`;
    return `<div class="st-center ${ph}"><div class="st-vs">VS</div><div class="st-clbl ${PHASE_LBL[ph][1]}">${lbl}</div>${body}</div>`;
  }
  function detailHTML(m, ph){
    if(m.spectator) return rulesBox(m);
    const o = m.opp[0], oE = esc(o.epic), host = m.me.some(p => p.host);
    let html = '';
    if(m.problemOpen) html += `<div class="st-card st-reasons-card"><div class="st-mini-head"><span class="st-ic violet">${I.headset}</span><div><h3>Was ist passiert?</h3><small>Der Support schaut sich das Match an – meist innerhalb von 24 Std.</small></div><button class="st-link" data-m="problem">Abbrechen</button></div>
      <div class="st-reasons">${REASONS.map(([k, t]) => `<button data-m="reason" data-v="${t}">${t}</button>`).join('')}</div>
      <div class="st-reason-clip">🎬 <span>${L('Hast du einen Clip als Beweis? Lade ihn direkt hoch – der Support sieht ihn sofort im Chat.', 'Got a clip as proof? Upload it right here – support sees it in the chat immediately.')}</span><label class="st-btn sec sm">${L('Video wählen', 'Choose video')}<input type="file" accept="video/*" data-clip-file hidden></label></div></div>`;
    if(ph === 'play') html += `<div class="st-card st-todo3">
        <div class="${m.iAdded ? 'ok' : ''}"><span class="n">${m.iAdded ? I.check : 1}</span><div><b>Gegner adden</b><small>${m.mode === '1v1' ? `Kopiere <b>${oE}</b> und füge ihn in Fortnite als Freund hinzu.` : 'Die Epic-Namen stehen in der Gegner-Karte – einer pro Team reicht.'}</small></div></div>
        <div class="${m.iAdded && m.theyAdded ? 'ok' : ''}"><span class="n">${m.iAdded && m.theyAdded ? I.check : 2}</span><div><b>${host ? 'Du bist Host' : `${esc(o.sp)} ist Host`}</b><small>${host ? `Realistics-Map öffnen und <b>${oE}</b> in deine Party einladen.` : `Nimm die Party-Einladung von <b>${oE}</b> an.`}</small></div></div>
        <div><span class="n">3</span><div><b>First to ${RULES.firstTo} +2</b><small>Wer zuerst ${RULES.firstTo} Runden gewinnt – mit 2 Runden Vorsprung –, hat das Match gewonnen. Loot: ScrimPass Loot. Danach meldet ihr hier.</small></div></div>
      </div>`;
    if(ph === 'support' || ph === 'done') html += `<div class="st-card st-act2">${actionHTML(m, ph)}</div>`;
    return html + rulesBox(m);
  }
  function rulesBox(m){
    return `<details class="st-rulesbox" ${m.rulesOpen ? 'open' : ''}><summary><b>Regeln für dieses Match</b><span>First to ${RULES.firstTo} +2 · ScrimPass Loot · Melden ab ${RULES.reportAfter} Min. · ${RULES.voteMinutes} Min. zum Bestätigen</span>${I.arrow}</summary>
      <ul><li><b>Map:</b> Realistics (Code oben), Region EU, kein Einsatz. Tokens gibt's nur für Matches auf dieser Map.</li>
        <li><b>Modus:</b> First to ${RULES.firstTo} +2 – gewonnen hat, wer zuerst ${RULES.firstTo} Runden holt und dabei 2 Runden vorne liegt (z. B. 5:3 oder 6:4). Loot: ScrimPass Loot.</li>
        <li><b>Melden:</b> ab ${RULES.reportAfter} Minuten nach dem Start. Meldet einer „gewonnen“, hat der andere ${m.tour ? '1 Minute' : RULES.voteMinutes + ' Minuten'} – ohne Antwort zählt die Meldung.</li>
        <li><b>Niederlage melden</b> beendet das Match sofort – der andere gewinnt.</li>
        <li><b>Beide melden Sieg?</b> Dann prüft der Support das Match. Ladet eure Replays hoch.</li>
        <li><b>Fair Play:</b> Absprachen, Falschmeldungen oder Cheats führen zum Verlust der Tokens und zur Sperre.</li></ul></details>`;
  }

  const clipHTML = c => { let d = {}; try { d = JSON.parse(c.text); } catch(e){}
    return `<div class="st-msg clip"><b>🎬 ${esc(d.by || c.name || 'Clip')}</b><video controls preload="metadata" playsinline src="/api/st/clip/${+d.clip}"></video>
      <a href="/api/st/clip/${+d.clip}" target="_blank" rel="noopener">${esc(d.name || 'Video')} · ${((d.size || 0) / 1048576).toFixed(1)} MB</a><time>${c.t || ''}</time></div>`; };
  const msgHTML = c => c.from === 'clip' ? clipHTML(c) : c.from === 'sys'
    ? `<div class="st-msg sys"><span>${esc(c.text)}</span><time>${c.t || ''}</time></div>`
    : `<div class="st-msg ${c.from}">${c.from === 'me' ? '' : `<b>${c.from === 'sup' ? `${I.headset}Support` : `<span class="st-pn" data-st-player="${esc(c.name)}">${esc(c.name)}</span>`}</b>`}<span data-i18n-skip>${esc(c.text)}</span><time>${c.t}</time></div>`;
  const msgCount = m => { const k = m.chat.filter(c => c.from !== 'sys').length; return k + (k === 1 ? ' Nachricht' : ' Nachrichten'); };
  const QUICK = L(['Hab dich geaddet ✓', 'Lade dich ein', 'Viel Glück', 'gg'], ['Added you ✓', 'Inviting you', 'Good luck', 'gg']);
  const QUICK_SUP = L(['Replay ist hochgeladen', 'Ich habe auch einen Clip', 'Danke!'], ['Replay is uploaded', 'I have a clip too', 'Thanks!']);
  const chatHTML = m => `<aside class="st-chat2">
      <div class="st-chat2-head"><b>Match-Chat</b><span data-chat-n>${msgCount(m)}</span></div>
      <div class="st-chat-list" data-chat>${m.chat.map(msgHTML).join('')}</div>
      ${m.spectator && m.admin ? `<div class="st-chat-quick"><label class="st-clip-btn">🎬 ${L('Clip hochladen', 'Upload clip')}<input type="file" accept="video/*" data-clip-file hidden></label></div>
      <form class="st-chat-form" data-admin-chat><input class="st-input" data-chat-in placeholder="${L('Als Support schreiben …', 'Write as support …')}" maxlength="200" autocomplete="off"><button class="st-btn" type="submit">${L('Senden', 'Send')}</button></form>`
      : m.spectator ? `<div class="st-watch-ro">${I.lock}<span>Nur die Spieler im Match können schreiben.</span></div>` : m.result ? '<div class="st-chat2-closed">Der Chat ist nach dem Match geschlossen.</div>' : `<div class="st-chat-quick">${(m.ticket ? QUICK_SUP : QUICK).map(q => `<button data-m="say" data-v="${q}" data-i18n-skip>${q}</button>`).join('')}<label class="st-clip-btn" title="${L('Video als Beweis (MP4, MOV, WEBM)', 'Video as proof (MP4, MOV, WEBM)')}">🎬 ${L('Clip', 'Clip')}<input type="file" accept="video/*" data-clip-file hidden></label></div>
      <form class="st-chat-form" data-chat-form><input class="st-input" data-chat-in placeholder="Nachricht schreiben …" maxlength="200" autocomplete="off" value="${esc(m.draft || '')}"><button class="st-btn" type="submit">Senden</button></form>`}
    </aside>`;

  function demoBar(m, ph){
    const b = (a, t) => `<button data-m="${a}">${t}</button>`;
    const acts = {play:[b('ff10', '⏩ 10 Minuten vorspulen')],
      report:[b('oppFirst', `${esc(m.opp[0].sp)} meldet zuerst Sieg`)],
      wait:[b('oppOk', `${esc(m.opp[0].sp)} bestätigt`), b('oppAlso', `${esc(m.opp[0].sp)} meldet auch Sieg`), b('ff5', '⏩ 5 Minuten vorspulen')],
      confirm:[b('ff5', '⏩ 5 Minuten vorspulen')],
      support:[b('supWin', 'Support gibt dir den Sieg'), b('supLoss', 'Support gibt den Sieg dem Gegner')]}[ph];
    return acts ? `<div class="st-demobar"><span>Demo</span>${acts.join('')}</div>` : '';
  }

  function roomHTML(m){
    const ph = mPhase(m), step = ph === 'done' ? 4 : ph === 'play' ? (m.iAdded && m.theyAdded ? 2 : 1) : 3;
    return `<div class="st-room2 ${roomFit}" data-room>
      <div class="st-room2-main">
        <div class="st-mhead">
          ${m.spectator ? `<button class="st-link st-spec-back" data-spec-back>${I.arrow}${m.tour ? L('Zurück zum Turnierbaum', 'Back to the bracket') : L('Zurück', 'Back')}</button>` : ''}
          <div class="st-mhead-t"><h1>${m.mode} Realistics</h1>${m.spectator ? (m.status === 'done' || m.status === 'void' ? `<span class="st-pill st-spec-pill">${L('Beendet · Ansehen', 'Finished · viewing')}</span>` : `<span class="st-pill red st-spec-pill"><i></i>LIVE · ${m.admin ? 'Support' : L('Zuschauen', 'Watching')}</span>`) : (m.tour ? `<span class="st-mbadge tour">${I.trophy}<span><small>${esc(m.tour.title)}</small>${L('Turnier', 'Tournament')} · ${L('Runde', 'Round')} ${m.tour.round}</span></span>` : `<span class="st-mbadge"><span class="st-coin"></span><span><small>Winter-Saison</small>Gewertetes Match</span></span>`)}</div>
          <div class="st-mhead-s"><span class="st-mst ${PHASE_LBL[ph][1]}"><i></i>${m.spectator ? ({play:'Match läuft', report:'Ergebnis wird gemeldet', wait:'Wartet auf Bestätigung', confirm:'Wartet auf Bestätigung', support:'Beim Support', done:'Beendet'}[ph]) : PHASE_LBL[ph][0]}</span><span class="sep"></span><span>Gestartet heute · ${hhmm(new Date(m.start))}</span></div>
          <div class="st-mhead-f">
            <div><span>Region</span><b>EU</b></div><div><span>Modus</span><b>${m.mode}</b></div><div><span>First to</span><b>${RULES.firstTo} +2</b></div><div><span>Loot</span><b>ScrimPass Loot</b></div><div><span>Match</span><b>#${m.id}</b></div>
            ${m.spectator ? '' : `<button class="st-link" data-m="copy" data-v="${location.origin}/#match-${m.id}">${I.copy}Link kopieren</button>`}
          </div>
          <div class="st-mhead-bar">${['Adden', 'Spielen', 'Melden', m.tour ? 'Weiter' : 'Tokens'].map((s, i) => `<span class="${i < step ? 'on' : ''}"><i></i>${s}</span>`).join('')}</div>
        </div>
        <div class="st-maprow">
          <div class="st-mapcode"><span class="st-maptile"><b>REALISTICS</b><small>1v1 · 2v2 · 3v3</small></span>
            <div><span class="st-label" style="color:var(--st)">Map-Code · Realistics</span><b class="st-num">${MAPCODE}</b><small class="st-map-hint">Bitte nur auf dieser Map spielen – nur dann gibt's Tokens.</small></div>
            <button class="st-btn" data-m="copy" data-v="${MAPCODE}">${I.copy}Kopieren</button></div>
          <button class="st-btn sec" data-m="rules">Regeln</button>
        </div>
        <div class="st-arena">${sideCard(m, true)}${centerHTML(m, ph)}${sideCard(m, false)}</div>
        ${detailHTML(m, ph)}
      </div>
      ${chatHTML(m)}
      <button class="st-chat-fab" data-chat-fab type="button" ${m.spectator ? 'data-spec' : ''}>${I.chat}<span>Chat</span><b data-chat-unread hidden></b></button>
    </div>`;
  }

  R['st-live'] = () => {
    if(state.spectate) return state.spectate.room ? roomHTML(state.spectate.room) : `<div class="st-empty">${L('Match wird geladen …', 'Loading match …')}</div>`;
    const list = LIVE.filter(x => state.liveFilter === 'Alle' || x.mode === state.liveFilter);
    const cnt = f => f === 'Alle' ? LIVE.length : LIVE.filter(x => x.mode === f).length;
    const mine = activeMatch();
    return `
    ${ph('Live-Matches', `${LIVE.length} Matches laufen gerade.`, '')}
    ${mine ? `<div class="st-active">${av(mine.opp[0].sp, 'lg')}<div><b>Du hast ein laufendes Match</b><small><span class="st-tag">${mine.mode}</span> gegen ${names(mine.opp.map(p => [p.sp]))}</small></div><button class="st-btn" data-go="st-match">Zum Match ${I.arrow}</button></div>` : ''}
    <div class="st-grid c21">
      <div class="st-card">
        <div class="st-h2"><h2><i class="st-dot"></i>Gerade am Laufen</h2>
          <div class="st-tabs">${['Alle', '1v1', '2v2', '3v3'].map(f => `<button class="${state.liveFilter === f ? 'on' : ''}" data-st-live="${f}">${f}<small>${cnt(f)}</small></button>`).join('')}</div></div>
        <div class="st-run-list">${list.length ? list.map(m => runRow(m, m.id)).join('') : `<div class="st-empty">${L('Gerade läuft kein Match – starte eins!', 'No match running right now – start one!')}</div>`}</div>
        <div class="st-run-note">${I.clock}<span>Spielstände werden nicht live erfasst – das Ergebnis melden die Spieler selbst nach dem Match.</span></div>
      </div>
      <div class="st-stack">${streamsCard()}${doneCard()}</div>
    </div>`;
  };
  R['st-match'] = () => state.match ? roomHTML(state.match) : `
    ${ph('Mein Match', '')}
    <div class="st-active none"><span class="st-ic lg">${I.swords}</span><div><b>Du spielst gerade kein Match</b><small>Sobald ein Gegner gefunden ist, läuft hier dein Match – mit Epic-Namen, Chat und Ergebnis-Meldung.</small></div><button class="st-btn" data-go="st-play">${I.search}Match finden</button></div>`;
  // Vor dem Saisonstart: Termin, Countdown, die 4 Wochen, die drei Ranglisten -- und was man jetzt schon tun kann (Rang aufsteigen)
  function seasonSoon(S){
    if(!S.weeks || !S.weeks.length) return `${ph('🏆 Saison', L('Die Saison startet bald – jede Woche 50 € in drei Kategorien.', 'The season starts soon – €50 every week in three categories.'))}`;
    const d = x => { const [y, m, dd] = x.split('-'); return `${+dd}.${+m}.`; };
    const start = new Date(utc(S.startsAt)), pot = S.weeks[0].pot, total = S.weeks.reduce((a, w) => a + w.pot, 0);
    const startTxt = start.toLocaleDateString(EN ? 'en-GB' : 'de-DE', {weekday:'long', day:'numeric', month:'long'});
    const min = S.criteria ? S.criteria.minRank : 'Bronze', minR = RANKS.find(r => r.k === min) || RANKS[1];
    const okRank = RANKS.findIndex(r => r.k === state.rank) >= RANKS.findIndex(r => r.k === min), left = Math.max(0, minR.min - (state.rankWins || 0));
    return `
    ${ph(`${/Winter/.test(S.season || '') ? '🎄' : '🏆'} ${total} € Preisgeld`, L(`Die ${S.season || 'Saison'} startet am ${startTxt} – 4 Wochen, jede Woche ${pot} € in drei Ranglisten.`, `The ${S.season || 'season'} starts on ${startTxt} – 4 weeks, €${pot} every week in three leaderboards.`),
      `<div><div class="st-label" style="margin-bottom:8px">${L('Start in', 'Starts in')}</div>${countdown()}</div>`, `${S.season || 'Winter-Saison'} · ${d(S.weeks[0].from)} – ${d(S.weeks[S.weeks.length - 1].to)}`)}
    <div class="st-blocks w4">${S.weeks.map((b, i) => `<div class="st-blk ${i === 0 ? 'next' : ''}"><div class="t">${L('WOCHE', 'WEEK')} ${i + 1}${i === 0 ? ' · ' + L('START', 'START') : ''}</div><b>${b.pot} €</b><small>${d(b.from)}–${d(b.to)}${b.tag ? ' · ' + b.tag : ''}</small></div>`).join('')}</div>
    <div class="st-grid c21">
      <div class="st-card st-soon">
        <div class="st-h2"><h2>${L('Bis zum Start: Rang aufsteigen', 'Until the start: rank up')}</h2></div>
        <p class="st-dim" style="margin:0 0 14px; font-size:13.5px">${L('Um Preisgeld zu gewinnen, brauchst du mindestens Rang', 'To win prize money you need at least rank')} <b style="color:${minR.c}">${min}</b> (${L(`ab ${minR.min} Siegen`, `from ${minR.min} wins`)}) <button type="button" class="st-crit-info" data-st-rankinfo="${min}" title="${L('Zu den Rängen', 'Go to ranks')}">${I.info}</button>. ${L('Jeder Sieg zählt schon jetzt.', 'Every win already counts now.')}</p>
        <div class="st-crit">
          <div class="${okRank ? 'ok' : ''}"><span class="ck">${okRank ? I.check : I.clock}</span><span class="t"><b>${L(`Rang ${min}`, `Rank ${min}`)}</b>${okRank ? '' : `<span class="st-bar sm gold"><i style="width:${Math.min(100, (state.rankWins || 0) / minR.min * 100)}%"></i></span>`}</span><span class="v">${okRank ? state.rank : L(`noch ${left} ${left === 1 ? 'Sieg' : 'Siege'}`, `${left} more ${left === 1 ? 'win' : 'wins'}`)}</span></div>
          <div class="${state.epicOk ? 'ok' : ''}"><span class="ck">${state.epicOk ? I.check : I.clock}</span><span class="t"><b>${L('Epic-Konto verknüpft', 'Epic account linked')}</b></span><span class="v">${state.epicOk ? esc(state.epicName) : L('fehlt', 'missing')}</span></div>
          <div><span class="ck">${I.clock}</span><span class="t"><b>${L(`Ab dem Start: ${S.criteria ? S.criteria.minMatches : 20} Matches pro Woche gegen ${S.criteria ? S.criteria.minOpponents : 8} verschiedene Gegner`, `From the start: ${S.criteria ? S.criteria.minMatches : 20} matches a week vs ${S.criteria ? S.criteria.minOpponents : 8} different opponents`)}</b></span><span class="v">${L('ab', 'from')} ${d(S.weeks[0].from)}</span></div>
        </div>
        <button class="st-btn block" data-go="st-play" style="margin-top:16px">${I.search}${L('Match finden & aufsteigen', 'Find a match & rank up')}</button>
      </div>
      <div class="st-card">
        <div class="st-h2"><h2>${L('Drei Ranglisten pro Woche', 'Three leaderboards a week')}</h2></div>
        <div class="st-soon-cats">${Object.values(CATS).map(x => `<div><span class="st-ic ${x.ic === 'trophy' ? 'gold' : ''}">${I[x.ic]}</span><div><b>${x.n}</b><small>${x.desc}</small></div><em>${x.pot} €</em></div>`).join('')}</div>
      </div>
    </div>`;
  }
  R['st-season'] = () => {
    const S = state.season;
    if(!S) return `${ph('🏆 Saison', L('Ranglisten werden geladen …', 'Loading leaderboards …'))}`;
    if(S.current == null) return seasonSoon(S);
    const cur = CATS[state.board] ? state.board : 'wins', c = CATS[cur], wk = S.current + 1;
    const rows = (S.boards[cur] || []);
    const placed = rows.filter(r => !r.missing && !r.prizeElsewhere), out = rows.filter(r => r.missing || r.prizeElsewhere);
    const prizeOf = i => c.prize[i] ? fmt(c.prize[i]) + ' €' : '–';
    const me = S.me || {values:{}, places:{}};
    const crit = [
      {t:'Epic-Konto verknüpft', ok:state.epicOk, v:state.epicOk ? esc(state.epicName) : 'fehlt'},
      {t:`Mindestens Rang ${S.criteria.minRank}`, info:S.criteria.minRank, ok:RANKS.findIndex(r => r.k === state.rank) >= RANKS.findIndex(r => r.k === S.criteria.minRank), v:state.rank},
      {t:`${S.criteria.minMatches} Matches diese Woche`, ok:me.matches >= S.criteria.minMatches, v:`${me.matches || 0} / ${S.criteria.minMatches}`, p:Math.min(1, (me.matches || 0) / S.criteria.minMatches)},
      {t:`${S.criteria.minOpponents} verschiedene Gegner`, ok:me.opponents >= S.criteria.minOpponents, v:`${me.opponents || 0} / ${S.criteria.minOpponents}`, p:Math.min(1, (me.opponents || 0) / S.criteria.minOpponents)},
      {t:'Fair Play – keine Verwarnung', ok:!me.warned, v:me.warned ? 'Verwarnung' : 'sauber'},
    ];
    const ok = crit.filter(x => x.ok).length, allOk = ok === crit.length, need = Math.max(0, S.criteria.minMatches - (me.matches || 0));
    const total = S.weeks.reduce((a, w) => a + w.pot, 0), pot = S.weeks[S.current].pot;
    const d = x => { const [y, m, dd] = x.split('-'); return `${+dd}.${+m}.`; };
    const stOf = i => i < S.current ? 'done' : i === S.current ? 'live' : '';
    const filler = n => Array.from({length:n}, () => ({name:'–', rank:'Holz', value:0, ph:true}));
    const pod = placed.length >= 3 ? placed : placed.concat(filler(3 - placed.length));
    const rowOf = (r, i) => `<tr class="${i === c.prize.length - 1 ? 'cut' : ''} ${r.me ? 'me' : ''}"><td><span class="st-pos">${i + 1}</span></td><td>${who([r.name, r.rank], r.me ? ' · Du' : '')}</td><td class="num">${r.value}</td><td class="num ${c.prize[i] ? 'prize' : 'st-faint'}">${prizeOf(i)}</td></tr>`;
    const myIdx = placed.findIndex(r => r.me);
    return `
    ${ph(`${/Winter/.test(S.season || '') ? '🎄' : '🏆'} ${total} € Preisgeld`, `Jede Woche ${pot} € in drei Kategorien – jede Woche startet bei null.`,
      `<div><div class="st-label" style="margin-bottom:8px">Woche ${wk} endet in</div>${countdown()}</div>`, `${S.season || 'Winter-Saison'} · ${d(S.weeks[0].from)} – ${d(S.weeks[S.weeks.length - 1].to)}`)}
    <div class="st-blocks w4">${S.weeks.map((b, i) => `<div class="st-blk ${stOf(i)}"><div class="t">WOCHE ${i + 1}${stOf(i) === 'live' ? ' · LIVE' : ''}</div><b>${b.pot} €</b><small>${d(b.from)}–${d(b.to)}${b.tag ? ' · ' + b.tag : ''}</small></div>`).join('')}</div>
    <div class="st-cats">${Object.entries(CATS).map(([k, x]) => `<button class="st-cat ${k === cur ? 'on' : ''}" data-st-board="${k}">
        <div class="st-cat-top"><span class="st-ic lg ${k === 'wins' ? 'gold' : ''}">${I[x.ic]}</span><span class="st-cat-pot"><b>${x.pot} €</b><small>pro Woche</small></span></div>
        <b class="st-cat-name">${x.n}</b><p>${x.desc}</p>
        <div class="st-cat-me"><span>Du: <b>${me.values[k] || 0} ${x.unit}</b></span><span>${me.places[k] ? 'Platz ' + me.places[k] : '–'}</span></div>
      </button>`).join('')}</div>
    <div class="st-grid c21">
      <div class="st-card">
        <div class="st-h2"><h2>${I[c.ic].replace('<svg', '<svg width="18" height="18"')}${c.n} · Woche ${wk}</h2><span class="aside">${c.tie}</span></div>
        ${rows.length ? podium(pod.map(r => [r.name, r.rank, r.value, r.ph]), r => r[3] ? '–' : `${r[2]} ${c.unit}`, prizeOf) : `<div class="st-empty">${L('Diese Woche hat noch niemand gespielt – sei der Erste!', 'Nobody has played this week yet – be the first!')}</div>`}
        ${placed.length > 3 ? `<div class="st-tablewrap"><table class="st-table"><thead><tr><th>#</th><th>Spieler</th><th class="num">${c.col}</th><th class="num">Preis</th></tr></thead><tbody>
          ${placed.slice(3, 30).map((r, k) => rowOf(r, k + 3)).join('')}
          ${myIdx >= 30 ? `<tr class="gap"><td colspan="4">• • •</td></tr>${rowOf(placed[myIdx], myIdx)}` : ''}
        </tbody></table></div>` : ''}
        ${out.length ? `<div class="st-out"><div class="st-out-h"><b>Nicht in der Wertung</b><span>Die Plätze dahinter sind nachgerückt</span></div>
          ${out.slice(0, 20).map(o => `<div class="st-out-row">${who([o.name, o.rank], o.me ? ' · Du' : '')}<span class="num">${o.value} ${c.unit}</span><span class="why">${o.missing ? `<span class="st-pill red sm">Bedingung fehlt</span><small>${esc(o.missing)}</small>` : `<span class="st-pill muted sm">Preis in „${CATS[o.prizeElsewhere.cat].n}“</span><small>${fmt(o.prizeElsewhere.amount)} € dort – ein Preis pro Woche</small>`}</span></div>`).join('')}</div>` : ''}
      </div>
      <div class="st-stack">
        <div class="st-card">
          <div class="st-mini-head"><span class="st-ic ${allOk ? '' : 'gold'}">${allOk ? I.check : I.shield}</span><div><h3>Bist du dabei?</h3><small>Bedingungen für Preisgeld · ${ok} von ${crit.length} erfüllt</small></div></div>
          <div class="st-crit">${crit.map(x => `<div class="${x.ok ? 'ok' : ''}"><span class="ck">${x.ok ? I.check : I.clock}</span><span class="t"><b>${x.t}${x.info ? ` <button type="button" class="st-crit-info" data-st-rankinfo="${x.info}" title="${L(`Wie werde ich ${x.info}? Zu den Rängen`, `How do I reach ${x.info}? Go to ranks`)}" aria-label="${L('Zu den Rängen', 'Go to ranks')}">${I.info}</button>` : ''}</b>${x.p !== undefined && !x.ok ? `<span class="st-bar sm gold"><i style="width:${x.p * 100}%"></i></span>` : ''}</span><span class="v">${x.v}</span></div>`).join('')}</div>
          <div class="st-crit-msg ${allOk ? 'ok' : ''}">${allOk ? 'Du bist bei allen Preisen dabei.' : need ? `Noch <b>${need} Matches</b> diese Woche – dann spielst du um Preisgeld mit.` : 'Erfülle die offenen Bedingungen – dann spielst du um Preisgeld mit.'}</div>
        </div>
        <div class="st-card">
          <div class="st-mini-head"><span class="st-ic gold">${I.coins}</span><div><h3>So rückt das Preisgeld nach</h3><small>An jedem Platz steht immer sein Preis</small></div></div>
          <div class="st-why">
            <div><span class="st-pill red sm">Bedingung fehlt</span><p>Der Spieler erfüllt eine Bedingung noch nicht – z. B. ${S.criteria.minMatches} Matches in der Woche. Er bekommt kein Preisgeld, alle dahinter rücken einen Platz auf.</p></div>
            <div><span class="st-pill muted sm">Preis in „Meiste Siege“</span><p>Jeder bekommt pro Woche nur <b>einen</b> Preis – seinen höchsten. Wer schon in einer anderen Liste Geld bekommt, macht hier Platz für den Nächsten. So verteilt sich das Geld auf mehr Spieler.</p></div>
          </div>
        </div>
        <div class="st-card">
          <div class="st-mini-head"><span class="st-ic">${I.flag}</span><div><h3>So wird gezählt</h3><small>Damit es fair bleibt</small></div></div>
          <ul class="st-count-rules">
            <li>Nur bestätigte Ergebnisse zählen – auch automatisch nach ${RULES.voteMinutes} Minuten.</li>
            <li>Es zählen nur Matches auf unserer Realistics-Map.</li>
            <li>Matches beim Support zählen erst nach der Entscheidung.</li>
            <li>Preisgeld kommt als Tokens auf dein Token-Konto (1 Token = 1 €).</li>
            <li>Absprachen oder Falschmeldungen: Ausschluss aus der Saison.</li>
          </ul>
        </div>
      </div>
    </div>`;
  };
  function podium(rows, val, prize){
    const order = [1, 0, 2];
    return `<div class="st-podium">${order.map(i => { const r = rows[i]; return `<div class="st-pod p${i + 1} ${r[3] ? 'empty' : ''}"><span class="place">${i + 1}</span>${r[3] ? `<span class="st-av ${i ? 'lg' : 'xl'}">?</span>` : av(r[0], i ? 'lg' : 'xl')}<b>${esc(r[0])}</b><div class="pts">${r[3] ? '' : badge(r[1], 13)} ${val(r)}</div><span class="pr">${prize(i)}</span></div>`; }).join('')}</div>`;
  }

  R['st-ranks'] = () => {
    const idx = Math.max(0, RANKS.findIndex(r => r.k === state.rank)), next = RANKS[idx + 1], rw = state.rankWins || 0;
    const from = RANKS[idx].min, to = next ? next.min : from, pct = next ? (rw - from) / (to - from) * 100 : 100;
    const R0 = state.ranksInfo, rew = k => (R0 && R0.ranks.find(x => x.rank === k)) || {};
    const reset = new Date(utc(state.rankResetAt || (R0 && R0.period.end)));
    const daysLeft = Math.max(0, Math.ceil((reset - Date.now()) / 864e5));
    const MON = ['Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli', 'August', 'September', 'Oktober', 'November', 'Dezember'];
    const resetTxt = isNaN(reset) ? '' : `${reset.getDate()}. ${MON[reset.getMonth()]}`;
    const days = n => n <= 0 ? 'Start' : `≈ ${Math.ceil(n / 5)} Tage`;
    const totalGot = R0 ? R0.ranks.filter(x => x.got).reduce((a, x) => a + x.reward, 0) : 0;
    return `
    ${ph('Ränge', 'Dein Rang zählt nur deine Siege – je höher, desto länger der Weg. Niederlagen kosten nichts.',
      resetTxt ? `<div class="st-reset-corner" title="${daysLeft} ${daysLeft === 1 ? 'Tag' : 'Tage'}">${I.repeat}<div><b>Rang-Reset am ${resetTxt}</b><small>Die Rang-Belohnungen gibt es dann wieder neu.</small></div></div>` : '')}
    <div class="st-card"><div class="st-rank-hero">
      <span style="filter:drop-shadow(0 12px 28px ${RC[state.rank]}55)">${badge(state.rank, 104)}</span>
      <div>
        <div class="st-label">Dein Rang · diese Rang-Runde</div>
        <h2 style="color:${RC[state.rank]}">${state.rank}</h2>
        <div class="st-kv"><span class="st-num" style="font-size:20px">${de(rw)} <span class="st-faint" style="font-size:13px">Siege</span></span>${next ? `<span class="st-dim" style="font-size:12.5px; font-weight:700">${badge(next.k, 14)} ${next.k} ab ${de(to)} · <span class="st-mint">+${fmt(rew(next.k).reward || 0)} Tokens</span></span>` : ''}</div>
        <div class="st-bar gold" style="margin-top:10px"><i style="width:${pct}%"></i></div>
        <div class="st-note"><span>${next ? `Noch ${to - rw} Siege bis ${next.k}` : 'Höchster Rang erreicht'}</span><span>${next ? `bei 5 Siegen am Tag ${days(to - rw)}` : ''}</span></div>
      </div>
      <div class="st-rank-stats">
        <div class="st-stat"><span class="st-label">Siege gesamt</span><b class="st-mint">${de(state.wins)}</b></div>
        <div class="st-stat"><span class="st-label">Siegquote</span><b>${state.wins + state.losses ? Math.round(state.wins / (state.wins + state.losses) * 100) : 0} %</b></div>
        <div class="st-stat"><span class="st-label">Beste Serie</span><b>${state.best} Siege</b></div>
        <div class="st-stat"><span class="st-label">Rang-Belohnungen</span><b class="st-goldc">+${fmt(totalGot)}</b></div>
      </div>
    </div></div>
    <div class="st-card">
      <div class="st-h2"><h2>${L('Rangsystem & Belohnungen', 'Rank system & rewards')}</h2><span class="aside">${L('Jeder neue Rang bringt einmal pro Rang-Runde Tokens · Prozent = so viele Spieler haben den Rang erreicht', 'Every new rank pays tokens once per rank round · percent = players who reached the rank')}</span></div>
      <div class="st-ladder">${RANKS.map((r, i) => { const x = rew(r.k), got = !!x.got; return `<div class="st-rung ${r.k === state.rank ? 'me' : i > idx ? 'locked' : ''} ${state.rankFocus === r.k ? 'focus' : ''}" data-rung="${r.k}">${badge(r.k, 44)}<b style="color:${r.c}">${r.k}</b>
        <small class="st-rung-need">${r.min ? `<span>${L('ab', 'from')} <b>${de(r.min)}</b></span><span>${L('Siegen', 'wins')}</span>` : `<span>${L('Start', 'Start')}</span><span>${L('für alle', 'everyone')}</span>`}</small>
        <span class="st-rung-rew ${got ? 'got' : ''} ${i === 0 ? 'none' : ''}">${i === 0 ? `<b>–</b><small>${L('kein Bonus', 'no bonus')}</small>` : `<b>${got ? I.check : ''}+${fmt(x.reward || 0)}</b><small>${got ? L('erhalten', 'received') : 'Tokens'}</small>`}</span>
        <em>${state.ranksPct ? L(String(state.ranksPct[r.k]).replace('.', ',') + ' %', state.ranksPct[r.k] + '%') : ''}</em></div>`; }).join('')}</div>
      <div class="st-rank-sum">${I.coins}<span>Alle Ränge zusammen: <b>+${fmt(R0 ? R0.totalRewards : 0)} Tokens</b> pro Rang-Runde – die Belohnung kommt automatisch, sobald du den Rang erreichst.</span></div>
    </div>
    <div class="st-facts">
      <div class="st-fact"><span class="st-ic">${I.trophy}</span><div><b>Nur Siege zählen</b><small>Jeder bestätigte Sieg bringt dich weiter – Niederlagen ziehen nichts ab.</small></div></div>
      <div class="st-fact"><span class="st-ic">${I.repeat}</span><div><b>Reset alle 8 Wochen</b><small>Zusammen mit dem Saisonende geht es für alle wieder bei Holz los – und jeder Rang bringt wieder seine Belohnung.</small></div></div>
      <div class="st-fact"><span class="st-ic">${I.shield}</span><div><b>Spiel so viel du willst</b><small>Kein Tageslimit – jeder bestätigte Sieg auf unserer Realistics-Map zählt.</small></div></div>
    </div>`;
  };

  const TASK_META = {d1:['swords', 'Spiel {n} Matches'], d2:['trophy', 'Gewinn {n} Matches'], d3:['users', 'Spiel 2v2 oder 3v3 ({n}×)'],
    w1:['flame', 'Gewinn {n} Matches'], w2:['trend', 'Gewinn gegen einen höheren Rang ({n}×)'], w3:['clock', 'Spiel an {n} verschiedenen Tagen']};
  const TASKS = {day:[], week:[]};
  function applyTasks(j){
    state.tasks = j;
    TASKS.day.length = 0; TASKS.week.length = 0;
    j.tasks.forEach(x => { const [ic, t] = TASK_META[x.id] || ['star', x.id];
      (x.period === 'day' ? TASKS.day : TASKS.week).push({id:x.id, ic, t:t.replace('{n}', x.need), p:x.progress, n:x.need, r:x.reward,
        step:x.step, steps:x.steps, next:x.next, done:x.claimed, total:x.total, period:x.period, tpl:t});
      state.claimed[x.id] = x.claimed; });
    const ready = [...TASKS.day, ...TASKS.week].filter(x => x.p >= x.n && !x.done).length;
    void ready;   // bewusst keine Zahl am Menüpunkt, wenn etwas abholbereit ist
    document.querySelectorAll('[data-st-tasks-nb]').forEach(e => { e.hidden = true; });
  }
  const taskRow = x => {
    const ready = x.p >= x.n && !x.done, multi = x.steps && x.steps.length > 1;
    const dots = multi ? `<span class="st-steps-dots">${x.steps.map((st, k) => `<i class="${k < x.step || x.done ? 'on' : k === x.step ? 'now' : ''}" title="Stufe ${k + 1}: ${st.need} → +${fmt(st.reward)}"></i>`).join('')}</span>` : '';
    const sub = x.done ? (x.period === 'day' ? 'Alle Stufen geschafft – morgen geht es wieder bei Stufe 1 los.' : 'Alle Stufen geschafft – am Montag geht es wieder los.')
      : multi ? `Stufe ${x.step + 1} von ${x.steps.length}${x.next ? ` · danach: ${x.tpl.replace('{n}', x.next.need)} → +${fmt(x.next.reward)}` : ' · letzte Stufe'}` : '';
    return `<div class="st-task ${x.p >= x.n ? 'done' : ''} ${x.done ? 'claimed' : ''}"><span class="st-ic">${x.done ? I.check : I[x.ic]}</span>
      <div><b>${x.done ? x.tpl.replace('{n}', x.steps[x.steps.length - 1].need) : x.t}</b>${dots}
        <div class="meta"><div class="st-bar sm"><i style="width:${x.done ? 100 : Math.min(100, x.p / x.n * 100)}%"></i></div><small>${x.done ? x.n : Math.min(x.p, x.n)}/${x.n}</small></div>
        ${sub ? `<small class="st-task-sub">${sub}</small>` : ''}</div>
      ${ready ? `<button class="st-btn sm" data-st-claim="${x.id}">+${fmt(x.r)} abholen</button>` : `<span class="st-pill ${x.done ? 'muted' : 'gold'} sm">${x.done ? `+${fmt(x.total)} abgeholt` : '+' + fmt(x.r)}</span>`}</div>`;
  };
  const untilMidnight = () => { const n = new Date(), m = new Date(n); m.setHours(24, 0, 0, 0); const ms = m - n; return `${Math.floor(ms / 36e5)}:${String(Math.floor(ms / 6e4) % 60).padStart(2, '0')}`; };
  R['st-tasks'] = () => {
    if(!state.tasks) return ph('Aufgaben', L('Wird geladen …', 'Loading …'));
    const ready = [...TASKS.day, ...TASKS.week].filter(x => x.p >= x.n && !x.done).length;
    const maxDay = TASKS.day.reduce((a, x) => a + (x.total || 0), 0), maxWeek = TASKS.week.reduce((a, x) => a + (x.total || 0), 0);
    const T = state.tasks, played = new Set(T.playedDays || []);
    // die letzten 7 Tage bis heute
    const days = Array.from({length:7}, (_, k) => { const d = new Date(); d.setDate(d.getDate() - 6 + k); return d; });
    const key = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    const wd = ['So', 'Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa'];
    return `
    ${ph('Aufgaben', 'Kleine Ziele mit Extra-Tokens – zusätzlich zu jedem Sieg. Jede Aufgabe hat 3 Stufen: abholen, dann geht es mit der nächsten weiter.', ready ? `<span class="st-pill">${ready} Belohnung${ready > 1 ? 'en' : ''} bereit</span>` : '')}
    <div class="st-card">
      <div class="st-h2"><h2><span class="st-ic gold" style="width:30px; height:30px">${I.flame}</span>Spiel-Serie · ${T.streak} ${T.streak === 1 ? 'Tag' : 'Tage'}</h2><span class="aside">${T.streakDays} Tage am Stück gespielt: +${fmt(T.streakBonus)} Tokens</span></div>
      <div class="st-streak">${days.map((d, k) => { const on = played.has(key(d)), today = k === 6; return `<div class="st-day ${on ? 'done' : ''} ${today ? 'today' : ''}">${wd[d.getDay()]}<b>${on ? '✓' : today ? 'Heute' : '–'}</b></div>`; }).join('')}</div>
    </div>
    <div class="st-grid c2">
      <div class="st-card"><div class="st-h2"><h2>Heute</h2><span class="aside">bis zu +${fmt(maxDay)} Tokens · neu in ${untilMidnight()} Std.</span></div>${TASKS.day.map(taskRow).join('')}</div>
      <div class="st-card"><div class="st-h2"><h2>Diese Woche</h2><span class="aside">bis zu +${fmt(maxWeek)} Tokens · neu am Montag</span></div>${TASKS.week.map(taskRow).join('')}
        ${refBox()}</div>
    </div>`;
  };

  const LEDGER = {win:'Sieg', stream_bonus:'Stream-Bonus (Twitch)', task:'Aufgabe', season_prize:'Winter-Saison · Preisgeld', referral:'Freund eingeladen',
    streak:'Spiel-Serie', payout:'Auszahlung beantragt', payout_refund:'Auszahlung abgelehnt – zurückgebucht', convert:'In ScrimPass-Tokens umgewandelt', admin:'Gutschrift vom Support', stream_bonus_revoked:'Stream-Bonus zurückgezogen', rank_reward:'Rang-Belohnung'};
  const ledgerText = l => `${LEDGER[l.reason] || l.reason}${l.reason === 'win' || l.reason === 'stream_bonus' ? ` <span class="st-faint">#${esc(l.ref)}</span>` : ''}`;
  const when = s => { const d = new Date(utc(s)); if(!s || isNaN(d)) return '–'; const t = new Date(); const y = new Date(); y.setDate(y.getDate() - 1);
    const hm = hhmm(d); return d.toDateString() === t.toDateString() ? `Heute, ${hm}` : d.toDateString() === y.toDateString() ? `Gestern, ${hm}` : `${d.getDate()}.${d.getMonth() + 1}., ${hm}`; };
  R['st-wallet'] = () => {
    const can = state.wallet >= RULES.payoutAt, pct = Math.min(1, state.wallet / RULES.payoutAt), C = 2 * Math.PI * 74;
    return `
    ${ph('Token-Konto', 'Deine Tokens bei Scrim Tokens – getrennt von deinen ScrimPass-Tokens. Ab 10 Tokens kannst du sie auszahlen.')}
    <div class="st-grid c21">
      <div class="st-card"><div class="st-wallet-hero">
        <div class="st-ring"><svg viewBox="0 0 172 172"><defs><linearGradient id="stRingG" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#2fbf93"/><stop offset="1" stop-color="#8ff0d1"/></linearGradient></defs>
          <circle cx="86" cy="86" r="74" fill="none" stroke="rgba(255,255,255,0.07)" stroke-width="12"/>
          <circle cx="86" cy="86" r="74" fill="none" stroke="url(#stRingG)" stroke-width="12" stroke-linecap="round" stroke-dasharray="${C}" stroke-dashoffset="${C * (1 - pct)}"/></svg>
          <div class="in"><b>${fmtS(state.wallet)}</b><small>Tokens</small></div></div>
        <div>
          <div class="st-label">${can ? 'Bereit zum Auszahlen' : 'Bis zum Auszahlen'}</div>
          <div class="st-num" style="font-size:28px; margin-top:6px">${can ? `${fmt(state.wallet)} Tokens verfügbar` : `Noch ${fmt(RULES.payoutAt - state.wallet)} Tokens`}</div>
          <div class="st-rates">
            <div class="st-rate ${state.bonusUsed >= RULES.bonusWins ? 'off' : ''}"><span class="st-label">Sieg 1–3</span><b>0,50 Tokens</b><span class="st-pips">${[0, 1, 2].map(i => `<i class="${i < state.bonusUsed ? 'on' : ''}"></i>`).join('')}</span></div>
            <div class="st-rate"><span class="st-label">Ab Sieg 4</span><b>0,20 Tokens</b><span class="st-faint" style="font-size:12px; font-weight:600">jeder weitere Sieg</span></div>
          </div>
          <div style="display:grid; grid-template-columns:1fr 1fr; gap:10px"><button class="st-btn sec" data-st-find="1v1">${I.swords}Spielen</button>
            <button class="st-btn" data-st-convert ${can ? '' : 'disabled'}>${can ? I.bank : I.lock}Auszahlen</button></div>
        </div>
      </div></div>
      <div class="st-card">
        <div class="st-mini-head"><span class="st-ic">${I.zap}</span><div><h3>Heute verdient</h3><small>Kein Tageslimit – spiel so viel du willst</small></div></div>
        <div class="st-kv"><span class="big">${fmt(state.today)} <small>Tokens</small></span></div>
        <div style="margin-top:12px">
          <div class="st-boost"><span class="st-ic violet">${I.twitch}</span><div><b>Streamen</b><small>ab 5 Zuschauern: 0,30 statt 0,20 Tokens pro Sieg</small></div><span class="st-pill violet sm">${L('×1,5', '×1.5')}</span></div>
          <div class="st-boost"><span class="st-ic">${I.userplus}</span><div><b>Freund einladen</b><small>wenn er sein erstes Match spielt</small></div><span class="st-pill sm">+0,50 Tokens</span></div>
        </div>
      </div>
    </div>
    <div class="st-h2" style="margin-bottom:-6px"><h2>Was du mit Tokens machen kannst</h2><span class="aside">jeweils ab ${RULES.payoutAt} Tokens</span></div>
    <div class="st-conv-cards">
      <div class="st-conv best"><span class="st-pill sm">Empfohlen</span><div class="st-conv-top"><span class="st-ic lg">${I.bank}</span><div><b>Auszahlen</b><small>1 Token = 1 € · wie bei ScrimPass</small></div></div>
        <p>Aufs Konto (<b>7 % Gebühr</b>) oder als Guthabenkarte (<b>+1 Token</b>) – davon kannst du dir z. B. einen <b>Masterclass-Plan</b> bei ScrimPass holen, der ScrimPass-Tokens obendrauf bringt.</p>
        <div class="st-conv-ex"><span>10 Tokens</span>${I.arrow}<b>9,30 € aufs Konto</b></div></div>
      <div class="st-conv"><span class="st-pill gold sm">20 % Gebühr</span><div class="st-conv-top"><span class="st-ic gold"><span class="credit-icon"></span></span><div><b>In ScrimPass-Tokens</b><small>für Money Rounds und Finals</small></div></div>
        <p>Direkt rüber auf dein ScrimPass-Konto – dabei behalten wir <b>20 %</b> ein. Geht in 5er-Schritten: 10 Tokens werden zu 8 ScrimPass-Tokens.</p>
        <div class="st-conv-ex"><span>10 Tokens</span>${I.arrow}<b>8 SP-Tokens</b></div></div>
    </div>
    <div class="st-card">
      <div class="st-h2"><h2>Buchungen</h2><span class="aside">nur dein Token-Konto</span></div>
      <div class="st-tablewrap"><table class="st-table"><thead><tr><th>Wann</th><th>Wofür</th><th class="num">Tokens</th></tr></thead><tbody>
        ${state.ledger.length ? state.ledger.map(l => `<tr><td class="st-dim" style="white-space:nowrap">${when(l.at)}</td><td>${ledgerText(l)}</td><td class="num ${l.amount > 0 ? 'st-mint' : 'st-dim'}">${l.amount > 0 ? '+' : '−'}${fmt(Math.abs(l.amount))}</td></tr>`).join('')
          : `<tr><td colspan="3" class="st-faint" style="text-align:center; padding:18px">${L('Noch keine Buchungen – dein erster Sieg landet hier.', 'No transactions yet – your first win shows up here.')}</td></tr>`}
      </tbody></table></div>
    </div>`;
  };

  // ---------- Tokens auszahlen (wie bei ScrimPass, 7 %) oder in ScrimPass-Tokens umwandeln (20 % Gebühr) ----------
  const cov = document.createElement('div');
  cov.className = 'st-ov';
  cov.innerHTML = '<div class="st-mm st-convm" role="dialog" aria-modal="true"></div>';
  document.body.appendChild(cov);
  const closeConv = () => cov.classList.remove('open');
  cov.addEventListener('click', e => { if(e.target === cov) closeConv(); });
  document.addEventListener('keydown', e => { if(e.key === 'Escape') closeConv(); });
  const conv = {to:'eur', amt:10, ok:false, brand:'playstation', value:10, region:'DE'};
  let GIFT = null;
  const giftCard = () => GIFT && GIFT.giftCards.find(c => c.key === conv.brand);
  const giftValues = c => c ? (c.free ? Array.from({length:10}, (_, i) => (i + 1) * 10) : c.values.filter(v => v >= RULES.payoutAt)) : [];
  function convMax(){ return conv.to === 'sp' ? Math.floor(state.wallet / 5) * 5 : Math.floor(state.wallet); }
  async function openConv(to){
    if(needLogin()) return;
    if(!GIFT) GIFT = await fetch('/api/payout/options').then(r => r.json()).catch(() => null);
    if(to) conv.to = to;
    conv.amt = Math.max(RULES.payoutAt, Math.min(convMax(), conv.amt)); conv.ok = false;
    drawConv(); cov.classList.add('open');
  }
  function giftHTML(can){
    const c = giftCard(), vals = giftValues(c);
    return `<div class="st-gift">
      <label class="st-field"><span>Karte</span><select class="st-input" data-gift="brand">${(GIFT ? GIFT.giftCards : []).map(g => `<option value="${g.key}" ${g.key === conv.brand ? 'selected' : ''}>${esc(g.label)}</option>`).join('')}</select></label>
      <label class="st-field"><span>Kartenwert</span><select class="st-input" data-gift="value">${vals.map(v => `<option value="${v}" ${v === conv.value ? 'selected' : ''}>${v} €</option>`).join('')}</select></label>
      <label class="st-field"><span>Store-Land</span><select class="st-input" data-gift="region">${(GIFT ? GIFT.regions : []).map(r => `<option value="${r.key}" ${r.key === conv.region ? 'selected' : ''}>${esc(r.label)}</option>`).join('')}</select></label>
    </div>
    <div class="st-csum">
      <div><span>Du gibst</span><b>${conv.value + 1} Tokens</b></div>
      <div class="fee"><span>Gebühr</span><b>+ 1 Token</b></div>
      <div class="tot"><span>Du bekommst</span><b>🎁 ${esc(c ? c.label : '')} · ${conv.value} €</b></div>
    </div>
    ${can && state.wallet < conv.value + 1 ? `<div class="st-conv-lock">${I.lock}<span>Für diese Karte brauchst du ${conv.value + 1} Tokens.</span></div>` : ''}`;
  }
  function drawConv(done){
    const box = cov.querySelector('.st-convm'), can = state.wallet >= RULES.payoutAt;
    if(done){
      box.innerHTML = `<button class="st-mm-x" data-x aria-label="Schließen">${I.x}</button>
        <div class="st-win"><div class="medal">${I.check}</div><h3>${done.to === 'sp' ? 'Umgewandelt' : 'Auszahlung beantragt'}</h3>
        <p class="sub">${done.to === 'gift' ? `Deine <b style="color:var(--text)">${esc(done.label)}-Karte über ${fmt(done.out)} €</b> ist beantragt. Den Code findest du hier unter Token-Konto, sobald sie raus ist.` : done.to === 'eur' ? `Deine Auszahlung über <b style="color:var(--text)">${fmt(done.out)} €</b> ist beantragt und kommt in 3–5 Werktagen aufs Konto.` : `<b style="color:var(--text)">${done.out} ScrimPass-Tokens</b> sind auf deinem ScrimPass-Konto (${fmt(done.fee)} Tokens Gebühr).`}</p></div>
        <div class="st-mm-row"><button class="st-btn ghost" data-x>Schließen</button>${done.to === 'eur' ? `<button class="st-btn" data-plans>Masterclass-Pläne ansehen</button>` : `<button class="st-btn" data-pass>Zu ScrimPass</button>`}</div>
        <div class="st-mm-foot">${done.to === 'eur' ? L('Den Stand siehst du unter Token-Konto → Buchungen.', 'You can see the status under Token account → Transactions.') : ''}</div>`;
    } else {
      if(conv.to === 'gift'){ conv.amt = conv.value + 1; }
      const max = convMax(), amt = conv.amt, fee = conv.to === 'sp' ? amt * 0.2 : Math.ceil(amt * 7) / 100, out = conv.to === 'sp' ? Math.round(amt * 0.8) : Math.round((amt - fee) * 100) / 100;
      const opt = (k, t, s, tag, cls) => `<button class="st-copt ${conv.to === k ? 'on' : ''}" data-to="${k}"><span class="r"></span><span class="t"><b>${t}</b><small>${s}</small></span><span class="st-pill ${cls} sm">${tag}</span></button>`;
      box.innerHTML = `<button class="st-mm-x" data-x aria-label="Schließen">${I.x}</button>
        <h3>Tokens auszahlen</h3><p class="sub">Auf deinem Token-Konto: <b style="color:var(--text)">${fmt(state.wallet)} Tokens</b></p>
        ${can ? '' : `<div class="st-conv-lock">${I.lock}<span>Auszahlen geht ab <b>${RULES.payoutAt} Tokens</b> – dir fehlen noch ${fmt(RULES.payoutAt - state.wallet)} Tokens.</span></div>`}
        <div class="st-copts">
          ${opt('eur', 'Aufs Bankkonto auszahlen', '1 Token = 1 € · Guthabenkarte geht auch (+1 Token)', 'Empfohlen · 7 %', '')}
          ${opt('gift', 'Als Guthabenkarte', 'PlayStation, Xbox, Steam, Amazon … · Kartenwert + 1 Token', '+1 Token', 'violet')}
          ${opt('sp', 'In ScrimPass-Tokens', 'Für Money Rounds und Finals · in 5er-Schritten', '20 % Gebühr', 'gold')}
        </div>
        ${conv.to === 'gift' ? giftHTML(can) : `<div class="st-camt"><span class="st-label">Betrag</span>
          <div class="st-camt-row"><button data-step="-1" ${!can || amt <= RULES.payoutAt ? 'disabled' : ''}>−</button><b>${fmt(amt)} Tokens</b><button data-step="1" ${!can || amt >= max ? 'disabled' : ''}>+</button><button class="all" data-all ${!can ? 'disabled' : ''}>Alles</button></div></div>
        <div class="st-csum">
          <div><span>Du gibst</span><b>${fmt(amt)} Tokens</b></div>
          <div class="fee"><span>Gebühr (${conv.to === 'sp' ? 20 : 7} %)</span><b>− ${fmt(fee)} Tokens</b></div>
          <div class="tot"><span>Du bekommst</span><b>${conv.to === 'sp' ? `<span class="credit-icon"></span>${out} ScrimPass-Tokens` : `🏦 ${fmt(out)} € aufs Konto`}</b></div>
        </div>`}
        ${conv.to === 'sp' ? `<div class="st-cwarn">${I.alert}<div><b>Achtung: 20 % Gebühr.</b> Günstiger ist es, dir die Tokens auszahlen zu lassen (7 %) und davon einen Masterclass-Plan zu kaufen – der bringt dir ScrimPass-Tokens obendrauf.
          <label><input type="checkbox" data-ok ${conv.ok ? 'checked' : ''}> Ich habe verstanden, dass 20 % Gebühr abgezogen werden.</label></div></div>` : ''}
        <div class="st-mm-row"><button class="st-btn ghost" data-x>Abbrechen</button><button class="st-btn" data-go ${!can || (conv.to === 'sp' && !conv.ok) || (conv.to === 'gift' && state.wallet < conv.value + 1) ? 'disabled' : ''}>${conv.to === 'sp' ? I.repeat : conv.to === 'gift' ? I.gift : I.bank}${conv.to === 'gift' ? `Karte für ${conv.value + 1} Tokens anfordern` : `${fmt(amt)} Tokens ${conv.to === 'sp' ? 'umwandeln' : 'auszahlen'}`}</button></div>`;
      box.querySelectorAll('[data-gift]').forEach(el => el.onchange = () => { conv[el.dataset.gift] = el.dataset.gift === 'value' ? +el.value : el.value;
        if(el.dataset.gift === 'brand'){ const v = giftValues(giftCard()); if(!v.includes(conv.value)) conv.value = v[0]; } drawConv(); });
      box.querySelectorAll('[data-to]').forEach(b => b.onclick = () => { conv.to = b.dataset.to; conv.amt = Math.max(RULES.payoutAt, Math.min(convMax(), conv.to === 'sp' ? Math.floor(conv.amt / 5) * 5 : conv.amt)); conv.ok = false; drawConv(); });
      box.querySelectorAll('[data-step]').forEach(b => b.onclick = () => { const st = conv.to === 'sp' ? 5 : 1; conv.amt = Math.max(RULES.payoutAt, Math.min(convMax(), conv.amt + st * +b.dataset.step)); drawConv(); });
      const all = box.querySelector('[data-all]'); if(all) all.onclick = () => { conv.amt = convMax(); drawConv(); };
      const ok = box.querySelector('[data-ok]'); if(ok) ok.onchange = () => { conv.ok = ok.checked; drawConv(); };
      const go = box.querySelector('[data-go]'); if(go) go.onclick = async () => {
        go.disabled = true;
        const body = conv.to === 'sp' ? {kind:'convert', tokens:amt} : conv.to === 'gift' ? {kind:'giftcard', amountCents:conv.value * 100, giftBrand:conv.brand, giftRegion:conv.region} : {kind:'bank', tokens:Math.floor(amt)};
        const j = await api('/api/st/payout', body);
        if(!j){ go.disabled = false; return; }
        applyMe(j.me); drawConv({to:conv.to, out:conv.to === 'sp' ? j.spTokens : j.amountCents / 100, fee, label:conv.to === 'gift' ? (giftCard() || {}).label : null}); loadLedger(); rerender();
      };

    }
    box.querySelectorAll('[data-x]').forEach(b => b.onclick = closeConv);
    const pl = box.querySelector('[data-plans]'); if(pl) pl.onclick = () => { closeConv(); showView('home'); setTimeout(() => document.getElementById('pricing')?.scrollIntoView({behavior:'smooth'}), 50); };
    const ps = box.querySelector('[data-pass]'); if(ps) ps.onclick = () => { closeConv(); showView('home'); };
  }

  // Token-Kontostand oben in der Leiste (statt ScrimPass-Tokens und Snipes)
  const bal = document.createElement('div');
  bal.className = 'balance-pill st-bal';
  bal.innerHTML = `<button class="seg seg-btn" data-st-bal-open title="Token-Konto"><span class="st-coin"></span> <span data-st-bal>0</span></button><button class="add" data-st-bal-conv aria-label="Tokens auszahlen" title="Tokens auszahlen">+</button>`;
  const bp = document.querySelector('.topbar-center .balance-pill');
  if(bp) bp.after(bal);
  bal.querySelector('[data-st-bal-open]').onclick = () => openConv();     // kein eigenes Token-Konto mehr: direkt Auszahlen
  bal.querySelector('[data-st-bal-conv]').onclick = () => openConv();
  function updateBal(){
    // Vorschau "eine Währung": ScrimPass-Tokens und Scrim Tokens als ein Kontostand
    const sp = document.body.classList.contains('merged') ? parseFloat((document.getElementById('credit-balance') || {}).textContent) || 0 : 0;
    document.querySelectorAll('[data-st-bal]').forEach(e => e.textContent = fmtS(state.wallet + sp));
  }
  setInterval(() => { if(document.body.classList.contains('merged')) updateBal(); }, 3000);
  updateBal();

  R['st-history'] = () => {
    const f = state.histFilter, rows = state.history.filter(h => f === 'all' || h.res === f);
    const tabs = [['all', 'Alle'], ['w', 'Siege'], ['l', 'Niederlagen'], ['p', 'Offen']];
    return `
    ${ph('Meine Matches', 'Dein Verlauf. Stimmt ein Ergebnis nicht, meldest du es direkt am Match – am besten mit Clip.')}
    <div class="st-grid c4">
      <div class="st-card st-statcard"><span class="st-label">Matches</span><b>${state.wins + state.losses}</b><small>${L('insgesamt', 'in total')}</small></div>
      <div class="st-card st-statcard"><span class="st-label">Siege</span><b class="st-mint">${state.wins}</b><small>${state.wins + state.losses ? Math.round(state.wins / (state.wins + state.losses) * 100) : 0} % Siegquote</small></div>
      <div class="st-card st-statcard"><span class="st-label">Verdient</span><b>${fmt(state.earned)}</b><small>Tokens insgesamt</small></div>
      <div class="st-card st-statcard"><span class="st-label">Beste Serie</span><b>${state.best} Siege</b><small>${L('Siege am Stück', 'wins in a row')}</small></div>
    </div>
    <div class="st-card">
      <div class="st-h2"><div class="st-tabs">${tabs.map(([k, t]) => `<button class="${f === k ? 'on' : ''}" data-st-hist="${k}">${t}</button>`).join('')}</div></div>
      ${rows.length ? `<div class="st-tablewrap"><table class="st-table"><thead><tr><th></th><th>Gegner</th><th class="hide-sm">Modus</th><th class="hide-sm">Ergebnis</th><th class="num">Tokens</th><th class="hide-sm"></th></tr></thead><tbody>
        ${rows.map(h => `<tr><td><span class="st-res ${h.res}">${h.res === 'w' ? 'S' : h.res === 'l' ? 'N' : '…'}</span></td>
          <td><div style="display:flex; align-items:center; gap:10px"><span class="st-avs">${h.vs.map(v => av(v[0])).join('')}</span><span style="min-width:0"><b style="font-size:13.5px">${h.vs.map(v => esc(v[0])).join(' · ')}</b><small style="display:block; font-size:11.5px; color:${h.note ? 'var(--st-gold)' : 'var(--text-faint)'}; font-weight:600">${h.note || h.t}</small></span></div></td>
          <td class="hide-sm"><span class="st-tag">${h.mode}</span></td><td class="hide-sm st-dim" style="font-size:12.5px; font-weight:600">${esc(h.how || '')}</td>
          <td class="num ${h.pay ? 'st-mint' : 'st-faint'}">${h.pay ? '+' + fmt(h.pay) : '–'}</td>
          <td class="num hide-sm">${h.res === 'p' ? `<button class="st-btn ghost sm" data-go="st-match" title="Zum Match" aria-label="Zum Match" style="width:34px; padding:0">${I.arrow}</button>` : ''}</td></tr>`).join('')}
      </tbody></table></div>` : '<div class="st-empty">Keine Matches in dieser Ansicht.</div>'}
    </div>`;
  };

  // ---------- Turniere (K.-o.-Baum auf unserer Map) ----------
  state.tours = state.tours || []; state.tour = null; state.tourId = null;
  async function loadTours(){
    const j = await fetch('/api/st/tournaments').then(r => r.ok ? r.json() : null).catch(() => null);
    if(j){ state.tours = j.tournaments; tourBadge(); tourBar(); }
    if(!state.tourId && state.tours.length === 1) state.tourId = state.tours[0].id;      // nur eins da: gleich öffnen
    if(state.tourId){ const d = await fetch('/api/st/tournaments/' + state.tourId).then(r => r.ok ? r.json() : null).catch(() => null); if(d) state.tour = d; }
  }
  const tDate = s => { const d = new Date(utc(s)); return d.toLocaleDateString(EN ? 'en-GB' : 'de-DE', {weekday:'short', day:'2-digit', month:'2-digit'}); };
  const tClock = s => { const d = new Date(utc(s)); return d.toLocaleTimeString(EN ? 'en-GB' : 'de-DE', {hour:'2-digit', minute:'2-digit'}); };
  const tAmount = (t, v) => t.currency === 'sp' ? `${fmtN(v)} ${L('Tokens', 'tokens')}` : `${fmtN(v)} ST`;
  const fmtN = v => (Math.round(v * 100) / 100 % 1 ? fmtS(v) : String(Math.round(v)));
  function tStatus(t){
    const now = Date.now(), ci = utc(t.checkinOpensAt), st = utc(t.startsAt);
    if(t.status === 'running') return [L(`Läuft · Runde ${t.round}`, `Live · round ${t.round}`), 'live'];
    if(t.status === 'done') return [L('Beendet', 'Finished'), 'muted'];
    if(t.status === 'cancelled') return [L('Abgesagt', 'Cancelled'), 'muted'];
    if(t.drawn && now < st) return [L('Ausgelost', 'Drawn'), 'gold'];
    if(now >= ci && now < st) return [L('Check-in offen', 'Check-in open'), 'gold'];
    return [L('Anmeldung offen', 'Sign-up open'), ''];
  }
  function prizeGroups(t){
    const out = []; (t.prizes || []).forEach((v, i) => { const last = out[out.length - 1]; if(last && last.v === v) last.to = i + 1; else out.push({from:i + 1, to:i + 1, v}); });
    return out.filter(g => g.v > 0);
  }
  const tLeft = ms => { const m = Math.max(0, Math.ceil(ms / 6e4)), h = Math.floor(m / 60), d = Math.floor(h / 24);
    return d >= 1 ? L(`in ${d} ${d === 1 ? 'Tag' : 'Tagen'}`, `in ${d} ${d === 1 ? 'day' : 'days'}`) : h >= 1 ? L(`in ${h} Std. ${m % 60} Min.`, `in ${h} h ${m % 60} min`) : L(`in ${m} Min.`, `in ${m} min`); };
  const roundName = (no, total) => total - no === 0 ? L('Finale', 'Final') : total - no === 1 ? L('Halbfinale', 'Semi-final') : total - no === 2 ? L('Viertelfinale', 'Quarter-final')
    : total - no === 3 ? L('Achtelfinale', 'Round of 16') : L(`Runde ${no}`, `Round ${no}`);
  // Abzeichen am Menüpunkt: LIVE, wenn ein Turnier läuft, sonst das Preisgeld des nächsten
  function tourBadge(){
    const nb = document.querySelector('[data-st-tour-nb]'); if(!nb) return;
    const live = (state.tours || []).find(t => t.status === 'running'), next = (state.tours || []).find(t => t.status === 'signup');
    nb.hidden = !(live || next);
    nb.classList.toggle('red', !!live); nb.classList.toggle('gold', !live);
    nb.innerHTML = live ? '<i></i>LIVE' : next ? `${fmtN(next.prizeTotal)} €` : '';
  }
  setTimeout(() => loadTours(), 1500);
  setInterval(() => { if(!document.hidden && document.body.classList.contains('world-tokens')) loadTours(); }, 60000);
  setInterval(() => { if(!document.hidden && state.inTour) loadTours(); }, 10000);      // im Turnier: Leiste + Seite aktuell
  // Turnierseite offen und es wird gleich ausgelost / läuft: alle 5 s nachladen, damit Auslosung und Runden sofort erscheinen
  setInterval(async () => {
    const t = state.tour;
    if(document.hidden || !t || !document.querySelector('#view-st-tourney.active')) return;
    const hot = t.status === 'running' || (t.status === 'signup' && Date.now() >= utc(t.drawAt) - 10 * 60000);
    if(!hot) return;
    const before = JSON.stringify(t);
    await loadTours();
    if(state.tour && JSON.stringify(state.tour) !== before && document.querySelector('#view-st-tourney.active')){
      const y = window.scrollY; render('st-tourney', true); window.scrollTo(0, y);
    }
  }, 5000);
  function tourCard(t){
    const [lbl, cls] = tStatus(t);
    return `<button class="st-card st-tcard" data-st-tour="${t.id}">
      <div class="st-tcard-top"><span class="st-ic gold">${I.trophy}</span><div><b>${esc(t.title)}</b><small>${t.host ? esc(t.host) + ' · ' : ''}${t.mode} · ${esc(t.mapName)}</small></div><span class="st-pill sm ${cls}">${lbl}</span></div>
      <div class="st-tcard-facts"><span>${I.clock}${tDate(t.startsAt)} · ${tClock(t.startsAt)}</span><span>${I.users}${de(t.entries)} ${L('dabei', 'in')}</span><span class="st-goldc">${I.coins}${L('bis zu', 'up to')} ${fmtN(t.prizeTotal)} €</span></div>
      ${t.me ? `<div class="st-tcard-me">${I.check}${t.me.place ? L(`Dein Ergebnis: ${t.me.place}. Platz`, `Your result: place ${t.me.place}`) : t.me.checkedIn ? L('Eingecheckt', 'Checked in') : L('Angemeldet', 'Signed up')}</div>` : ''}
    </button>`;
  }
  function tourCta(t){
    const now = Date.now(), ci = utc(t.checkinOpensAt), me = t.me;
    if(!state.loggedIn) return `<button class="st-btn lg" data-st-tlogin>${I.user}${L('Einloggen & anmelden', 'Log in & sign up')}</button>`;
    if(t.status === 'signup'){
      if(!me && t.drawn) return `<div class="st-tcta-ok out">${I.clock}<div><b>${L('Anmeldung geschlossen', 'Sign-up closed')}</b><small>${L(`Die Paarungen sind schon ausgelost – Start um ${tClock(t.startsAt)} Uhr. Schau gern zu!`, `The pairings are already drawn – starts at ${tClock(t.startsAt)}. Feel free to watch!`)}</small></div></div>`;
      if(!me) return `<button class="st-btn lg" data-st-tact="join">${I.userplus}${L('Kostenlos anmelden', 'Sign up for free')}</button>`;
      if(t.drawn && !me.checkedIn) return `<div class="st-tcta-ok out">${I.x}<div><b>${L('Nicht eingecheckt', 'Not checked in')}</b><small>${L('Die Auslosung ist schon gelaufen – diesmal spielst du nicht mit.', "The draw has already happened – you're not playing this time.")}</small></div></div>`;
      if(t.drawn){ const o = drawOpp(t);
        return `<div class="st-tcta-ok">${I.swords}<div><b>${o ? L(`Ausgelost: du spielst gegen ${esc(o.name)}`, `Drawn: you play ${esc(o.name)}`) : L('Ausgelost: Freilos in Runde 1', 'Drawn: bye in round 1')}</b><small>${o ? L(`Start um ${tClock(t.startsAt)} Uhr – dein Match erscheint automatisch, dann hast du 1 Minute für „Bereit“.`, `Starts at ${tClock(t.startsAt)} – your match appears automatically, then you have 1 minute to get “Ready”.`) : L('Für dich war kein Gegner übrig – du bist automatisch in Runde 2.', 'No opponent was left for you – you go straight to round 2.')}</small></div></div>`; }
      if(now < ci) return `<div class="st-tcta-ok">${I.check}<div><b>${L('Du bist angemeldet', "You're signed up")}</b><small>${L(`Check-in ab ${tClock(t.checkinOpensAt)} Uhr – ohne Check-in spielst du nicht mit.`, `Check-in from ${tClock(t.checkinOpensAt)} – no check-in, no play.`)}</small></div><button class="st-btn ghost sm" data-st-tact="leave">${L('Abmelden', 'Withdraw')}</button></div>`;
      if(!me.checkedIn) return `<button class="st-btn lg pulse" data-st-tact="checkin">${I.check}${L('Jetzt einchecken', 'Check in now')}</button>`;
      return `<div class="st-tcta-ok">${I.check}<div><b>${L('Eingecheckt – du bist dabei', "Checked in – you're in")}</b><small>${L(`Um ${tClock(t.drawAt)} Uhr wird zufällig ausgelost, gegen wen du spielst. Start um ${tClock(t.startsAt)} Uhr.`, `At ${tClock(t.drawAt)} it's drawn at random who you play. Starts at ${tClock(t.startsAt)}.`)}</small></div></div>`;
    }
    if(t.status === 'running' && me){
      if(me.status === 'in' && me.matchId) return `<button class="st-btn lg pulse" data-go="st-match">${I.swords}${L('Zu deinem Match', 'Go to your match')}</button>`;
      if(me.status === 'in') return `<div class="st-tcta-ok">${I.clock}<div><b>${L('Du bist weiter!', "You're through!")}</b><small>${L('Deine nächste Runde wird ausgelost, sobald alle Matches dieser Runde fertig sind.', 'Your next round is drawn once all matches of this round are done.')}</small></div></div>`;
      if(me.status === 'out') return `<div class="st-tcta-ok out">${I.flag}<div><b>${L('Ausgeschieden', 'Eliminated')}</b><small>${L('Dein Platz steht fest, sobald das Turnier vorbei ist.', 'Your place is set once the tournament is over.')}</small></div></div>`;
      if(me.status === 'no_checkin') return `<div class="st-tcta-ok out">${I.x}<div><b>${L('Nicht eingecheckt', 'Not checked in')}</b><small>${L('Du warst beim Start nicht eingecheckt.', "You weren't checked in at the start.")}</small></div></div>`;
    }
    if(t.status === 'done' && me && me.place) return `<div class="st-tcta-ok win">${I.trophy}<div><b>${L(`${me.place}. Platz`, `Place ${me.place}`)}</b><small>${me.prize ? L(`+${tAmount(t, me.prize)} Preisgeld sind auf deinem Konto.`, `+${tAmount(t, me.prize)} prize money is in your account.`) : L('Danke fürs Mitspielen!', 'Thanks for playing!')}</small></div></div>`;
    return '';
  }
  // Freunde einladen: +0,50 pro Freund (erstes Match gespielt), ab 3 Freunden +1 Token extra
  function refBox(){
    const n = state.referrals || 0, goal = 3, done = n >= goal;
    const dots = Array.from({length:goal}, (_, i) => `<i class="${i < n ? 'on' : ''}">${i < n ? I.check : i + 1}</i>`).join('');
    return `<div class="st-ref">
      <div class="st-ref-top"><span class="st-ic">${I.userplus}</span>
        <div class="st-ref-txt"><b>${L('Lade Freunde ein', 'Invite friends')}</b><small>${L('+0,50 Tokens pro Freund – sobald er sein erstes Match gespielt hat', '+0.50 tokens per friend – once they have played their first match')}</small></div>
        <button class="st-btn ghost sm" data-go="referrals">${L('Einladen', 'Invite')}</button></div>
      <div class="st-ref-ladder ${done ? 'done' : ''}"><div class="st-ref-dots">${dots}</div>
        <span>${done ? L('🎉 Bonus geholt: +1 Token extra', '🎉 Bonus earned: +1 extra token') : L(`<b>+1 Token extra</b> bei ${goal} Freunden · noch ${goal - n}`, `<b>+1 extra token</b> at ${goal} friends · ${goal - n} to go`)}</span></div>
    </div>`;
  }
  // Ausgeloste 1. Runde (5 Min. vor dem Start): Spieler stehen in Losreihenfolge, 1–2, 3–4, …, der Letzte bei ungerader Zahl hat Freilos
  const drawnPlayers = t => (t.players || []).filter(p => p.seed && p.status !== 'no_checkin' && p.status !== 'left');
  function drawOpp(t){
    if(!t.drawn || !t.me) return undefined;
    const ps = drawnPlayers(t), i = ps.findIndex(p => p.id === t.me.entryId);
    if(i < 0) return undefined;
    return i % 2 ? ps[i - 1] : (ps[i + 1] || null);      // null = Freilos
  }
  // Ganzer Baum von Anfang an: gespielte/laufende Runden echt, kommende als gestrichelte "?"-Kästchen
  const MIN_SEATS = 16;
  function bracketPlan(t){
    if(t.status === 'signup' && !(t.rounds || []).length){
      // Vor der Auslosung: mind. 16 Plätze; jede Anmeldung füllt einen Platz, sind alle voll, kommen automatisch neue dazu.
      // Nach der Auslosung (5 Min. vor Start): genau die ausgelosten Paarungen.
      const ps = t.drawn ? drawnPlayers(t) : (t.players || []).filter(p => p.status !== 'left');
      let n = t.drawn ? Math.max(2, ps.length) : Math.max(MIN_SEATS, ps.length), no = 1;
      const first = [];
      for(let i = 0; i + 1 < n; i += 2) first.push({pre:true, a:ps[i] || null, b:ps[i + 1] || null});
      if(n % 2) first.push({pre:true, a:ps[n - 1] || null, b:null, bye:true});
      const rounds = [{no, real:false, pre:true, drawn:!!t.drawn, slots:first}];
      n = first.length;
      while(n > 1){
        no++;
        const matches = Math.floor(n / 2), bye = n % 2;
        rounds.push({no, real:false, slots:[...Array(matches).fill({ph:true}), ...(bye ? [{ph:true, bye:true}] : [])]});
        n = matches + bye;
      }
      return rounds;
    }
    const rounds = (t.rounds || []).map(r => ({no:r.no, slots:r.slots, real:true}));
    let n = rounds.length ? rounds[rounds.length - 1].slots.filter(s => s.winner || s.status !== 'done').length
                          : Math.max(2, t.status === 'signup' ? (t.checkedIn || t.entries || 0) : 0);
    if(!rounds.length && n < 2) n = 2;
    let no = rounds.length;
    if(rounds.length){ const last = rounds[rounds.length - 1]; if(last.slots.every(s => s.status === 'done')) n = last.slots.filter(s => s.winner).length; else n = last.slots.length; }
    if(t.status === 'done' || t.status === 'cancelled') return rounds;
    while(n > 1){
      no++;
      const matches = Math.floor(n / 2), bye = n % 2;
      rounds.push({no, real:false, slots:[...Array(matches).fill({ph:true}), ...(bye ? [{ph:true, bye:true}] : [])]});
      n = matches + bye;
    }
    return rounds;
  }
  function bracketHTML(t){
    const rounds = bracketPlan(t);
    if(!rounds.length) return '';
    const total = rounds.length, myId = t.me && t.me.entryId;
    const row = (e, s) => {
      if(!e) return `<div class="st-bk-p bye">${L('Freilos', 'Bye')}</div>`;
      const won = s.winner === e.id, lost = s.status === 'done' && s.winner && !won;
      return `<div class="st-bk-p ${won ? 'won' : ''} ${lost || (s.status === 'done' && !s.winner) ? 'lost' : ''} ${e.id === myId ? 'me' : ''}">${av(e.name, 'sm')}<span>${esc(e.name)}</span>${won ? I.check : ''}</div>`;
    };
    const ph = `<div class="st-bk-p q"><span class="st-bk-qm">?</span><span>${L('steht noch nicht fest', 'not decided yet')}</span></div>`;
    const seat = p => p ? `<div class="st-bk-p ${p.id === myId ? 'me' : ''}">${av(p.name, 'sm')}<span>${esc(p.name)}</span></div>`
      : `<div class="st-bk-p q free"><span class="st-bk-qm">+</span><span>${L('Freier Platz', 'Open spot')}</span></div>`;
    return `<div class="st-card" id="st-bracket"><div class="st-h2"><h2>${L('Turnierbaum', 'Bracket')}</h2><span class="aside">${t.status === 'signup' && t.drawn
        ? L(`🎲 Ausgelost! Das sind die Paarungen der 1. Runde – Start um ${tClock(t.startsAt)} Uhr.`, `🎲 Drawn! These are the round 1 pairings – starts at ${tClock(t.startsAt)}.`)
        : t.status === 'signup'
        ? L(`${de(t.entries)} von ${Math.max(MIN_SEATS, t.entries)} Plätzen belegt · sind alle voll, kommen automatisch neue Plätze dazu – es können beliebig viele mitmachen. Wer gegen wen spielt, wird um ${tClock(t.drawAt)} Uhr zufällig ausgelost.`, `${t.entries} of ${Math.max(MIN_SEATS, t.entries)} spots taken · when all are full, new spots are added automatically – anyone can join. Who plays whom is drawn at random at ${tClock(t.drawAt)}.`)
        : L('Klick auf ein Match, um es mit Chat anzusehen · ungerade Zahl: einer hat ein Freilos', 'Click a match to watch it with chat · odd number: one player gets a bye')}</span></div>
      <div class="st-bracket">${rounds.map(r => `<div class="st-bk-col ${r.real ? '' : 'future'}">
        <div class="st-bk-h">${roundName(r.no, total)}<small>${r.pre && !r.drawn ? L(`Auslosung um ${tClock(t.drawAt)} Uhr`, `Draw at ${tClock(t.drawAt)}`) : ((k) => `${k} ${k === 1 ? 'Match' : 'Matches'}`)(r.slots.filter(x => !x.bye && x.how !== 'bye').length)}</small></div>
        <div class="st-bk-list">${r.slots.map(s => s.pre ? `<div class="st-bk-m pre ${r.drawn ? 'drawn' : 'undrawn'} ${(s.a && t.me && s.a.id === t.me.entryId) || (s.b && t.me && s.b.id === t.me.entryId) ? 'mine' : ''}">${seat(s.a)}${s.bye ? `<div class="st-bk-p bye">${I.arrow}${L('Freilos', 'Bye')}</div>` : seat(s.b)}</div>`
          : s.ph ? `<div class="st-bk-m ph">${ph}${s.bye ? `<div class="st-bk-p bye">${I.arrow}${L('Freilos – direkt weiter', 'Bye – straight through')}</div>` : ph}</div>`
          : `<div class="st-bk-m ${s.live ? 'live' : ''} ${s.how === 'bye' ? 'isbye' : ''} ${(s.a && s.a.id === myId) || (s.b && s.b.id === myId) ? 'mine' : ''} ${s.matchId ? 'click' : ''}" ${s.matchId ? `data-st-watch="${s.matchId}" role="button" tabindex="0" title="${L('Match mit Chat ansehen', 'Watch match with chat')}"` : ''} data-slot="${s.id}">
          ${row(s.a, s)}${s.how === 'bye' ? `<div class="st-bk-p bye">${I.arrow}${L('Freilos – direkt weiter', 'Bye – straight through')}</div>` : row(s.b, s)}
          ${s.live && s.matchId ? `<span class="st-bk-live"><i></i>${s.support ? L('Support', 'Support') : 'LIVE'}</span>` : s.matchId ? `<span class="st-bk-eye">${I.chat}</span>` : ''}
          ${s.how === 'no_show' ? `<small class="st-bk-note">${L('kampflos', 'walkover')}</small>` : s.how === 'no_show_both' ? `<small class="st-bk-note">${L('beide nicht bereit', 'neither ready')}</small>` : ''}
        </div>`).join('')}</div></div>`).join('')}</div></div>`;
  }
  // "Dein Turnier": deine Runden mit Gegner und Ergebnis -- Klick springt zu deinem Match im Baum
  function myTourBox(t){
    const me = t.me; if(!me) return '';
    const mine = [];
    (t.rounds || []).forEach(r => r.slots.forEach(s => { if((s.a && s.a.id === me.entryId) || (s.b && s.b.id === me.entryId)) mine.push({r:r.no, s}); }));
    const total = bracketPlan(t).length;
    const rows = mine.map(({r, s}) => {
      const opp = s.a && s.a.id === me.entryId ? s.b : s.a;
      const st = s.how === 'bye' ? ['bye', L('Freilos', 'Bye')] : s.status !== 'done' ? ['live', s.support ? L('Beim Support', 'With support') : L('Läuft', 'Live')]
        : s.winner === me.entryId ? ['won', L('Gewonnen', 'Won')] : ['lost', s.how === 'no_show' ? L('Nicht bereit', 'Not ready') : L('Verloren', 'Lost')];
      return `<div class="st-mt-row ${st[0]}"><span class="st-mt-r">${roundName(r, total)}</span><span class="st-mt-vs">${opp ? `${L('gegen', 'vs')} ${av(opp.name, 'sm')}<b>${esc(opp.name)}</b>` : `<b>${L('ohne Gegner', 'no opponent')}</b>`}</span><span class="st-mt-st">${st[1]}</span></div>`;
    }).join('');
    const head = t.status === 'done' && me.place ? `<b>${L('Abgeschlossen', 'Finished')} · ${L(`${me.place}. Platz`, `Place ${me.place}`)}</b>${me.prize ? `<em>+${tAmount(t, me.prize)}</em>` : ''}`
      : me.status === 'out' ? `<b>${L('Ausgeschieden', 'Eliminated')}</b><small>${L('Dein Platz steht am Ende des Turniers fest', 'Your place is set when the tournament ends')}</small>`
      : t.status === 'running' ? `<b>${L(`Du bist dabei · ${roundName(mine.length ? mine[mine.length - 1].r : 1, total)}`, `You're in · ${roundName(mine.length ? mine[mine.length - 1].r : 1, total)}`)}</b>`
      : me.checkedIn && t.drawn ? ((o) => `<b>${o ? L(`Ausgelost · gegen ${esc(o.name)}`, `Drawn · vs ${esc(o.name)}`) : L('Ausgelost · Freilos in Runde 1', 'Drawn · bye in round 1')}</b><small>${L(`Start um ${tClock(t.startsAt)} Uhr`, `Starts at ${tClock(t.startsAt)}`)}</small>`)(drawOpp(t))
      : me.checkedIn ? `<b>${L('Eingecheckt', 'Checked in')}</b><small>${L(`Um ${tClock(t.drawAt)} Uhr wird ausgelost, gegen wen du spielst`, `At ${tClock(t.drawAt)} it's drawn who you play`)}</small>`
      : `<b>${L('Angemeldet', 'Signed up')}</b><small>${L('Denk an den Check-in', 'Remember to check in')}</small>`;
    return `<button class="st-card st-mytour" data-st-jump="${mine.length ? mine[mine.length - 1].s.id : ''}" title="${L('Zu meinem Platz im Turnierbaum', 'Go to my spot in the bracket')}">
      <div class="st-mytour-h"><span class="st-ic gold">${I.trophy}</span><div><span class="st-label">${L('Dein Turnier', 'Your tournament')}</span>${head}</div><span class="st-mytour-go">${L('Zu meinem Platz', 'My spot')} ${I.arrow}</span></div>
      ${rows ? `<div class="st-mt-rows">${rows}</div>` : ''}
    </button>`;
  }
  R['st-tourney'] = () => {
    if(!state.tourTab) state.tourTab = 'prize';
    const t = state.tourId && state.tour && state.tour.id === state.tourId ? state.tour : null;
    if(!t){
      const list = state.tours || [];
      return `${ph(L('Turniere', 'Tournaments'), L('K.-o.-Turniere auf unserer Map: wer gewinnt, kommt weiter – bis einer übrig ist. Kostenlos, mit Preisgeld.', 'Knockout tournaments on our map: winners advance until one is left. Free, with prize money.'))}
        ${list.length ? `<div class="st-tlist">${list.map(tourCard).join('')}</div>` : `<div class="st-card st-empty">${I.trophy}<b>${L('Gerade kein Turnier', 'No tournament right now')}</b><small>${L('Neue Turniere erscheinen hier – mit Datum, Preisgeld und Anmeldung.', 'New tournaments appear here – with date, prize money and sign-up.')}</small></div>`}`;
    }
    const [lbl, cls] = tStatus(t), groups = prizeGroups(t);
    const left = utc(t.startsAt) - Date.now();
    return `
    <button class="st-back" data-st-tback>${I.arrow}${L('Alle Turniere', 'All tournaments')}</button>
    <div class="st-card st-thero">
      <div class="st-thero-main">
        <div class="st-label" style="color:var(--st-gold)">${L('TURNIER', 'TOURNAMENT')} · ${t.mode} · ${esc(t.mapName)}</div>
        <h1>${esc(t.title)}</h1>
        <div class="st-thero-meta"><span class="st-pill ${cls}">${lbl}</span>${t.host ? `<span>${I.star}${esc(t.host)}</span>` : ''}<span>${I.clock}${tDate(t.startsAt)} · ${tClock(t.startsAt)} ${L('Uhr', '')}</span>${t.status === 'signup' && left > 0 ? `<span class="st-num st-goldc">${tLeft(left)}</span>` : ''}</div>
        <div class="st-thero-cta">${tourCta(t)}</div>
        ${t.status !== 'done' && t.status !== 'cancelled' ? `<div class="st-tmap"><span class="st-ic">${I.map}</span>
          <div><span class="st-label">${L('Map-Code', 'Map code')} · ${esc(t.mapName)}</span><b class="st-num">${esc(t.mapCode)}</b><small>${L('Alle Turnier-Matches laufen auf dieser Map – nur hier zählt dein Ergebnis.', 'All tournament matches are played on this map – only results here count.')}</small></div>
          <button class="st-btn ghost sm" data-st-copy="${esc(t.mapCode)}">${I.copy}${L('Kopieren', 'Copy')}</button></div>` : ''}
      </div>
      <div class="st-thero-pool"><span class="st-label">${L('Preisgeld', 'Prize money')}</span><b>${fmtN(t.prizeTotal)} €</b><small>${t.currency === 'sp' ? L('in ScrimPass-Tokens · 1 Token = 1 €', 'in ScrimPass tokens · 1 token = €1') : L('in Scrim Tokens', 'in Scrim Tokens')}</small></div>
    </div>
    <div class="st-ttabs">${[['ov', L('Übersicht', 'Overview')], ['prize', L('Preispool', 'Prize pool')], ['board', 'Leaderboard']].map(([k, l]) =>
      `<button class="${(state.tourTab || 'prize') === k ? 'on' : ''}" data-st-ttab="${k}">${l}</button>`).join('')}</div>
    ${state.tourTab === 'ov' ? `
    <div class="st-tfacts">
      <div class="st-stat"><span class="st-label">${L('Angemeldet', 'Signed up')}</span><b>${de(t.entries)}</b><small>${L('unbegrenzt Plätze', 'unlimited spots')}</small></div>
      <div class="st-stat"><span class="st-label">${L('Eingecheckt', 'Checked in')}</span><b>${de(t.checkedIn)}</b><small>${L(`Check-in ab ${tClock(t.checkinOpensAt)}`, `check-in from ${tClock(t.checkinOpensAt)}`)}</small></div>
      <div class="st-stat"><span class="st-label">${L('Runde', 'Round')}</span><b>${t.round || '–'}</b><small>${t.status === 'running' ? L('läuft', 'live') : t.status === 'done' ? L('beendet', 'finished') : L('noch nicht gestartet', 'not started yet')}</small></div>
      <div class="st-stat"><span class="st-label">${L('Modus', 'Mode')}</span><b>${t.mode}</b><small>First to ${t.firstTo} +2</small></div>
    </div>
    ${myTourBox(t)}
    <div class="st-grid c21">
      <div class="st-card" style="grid-column:1 / -1"><div class="st-h2"><h2>${L('So läuft es', 'How it works')}</h2></div>
        <div class="st-trules">
          <div>${I.check}<span><b>${L('Anmelden & einchecken', 'Sign up & check in')}</b> ${L(`– Check-in öffnet ${Math.round((utc(t.startsAt) - utc(t.checkinOpensAt)) / 6e4)} Min. vor dem Start. Nur Eingecheckte kommen in den Turnierbaum.`, `– check-in opens ${Math.round((utc(t.startsAt) - utc(t.checkinOpensAt)) / 6e4)} min before the start. Only checked-in players enter the bracket.`)}</span></div>
          <div>${I.swords}<span><b>${L('Wer gewinnt, kommt weiter', 'Winners advance')}</b> ${L(`– ${t.mode}, First to ${t.firstTo} +2 auf ${esc(t.mapName)} (${esc(t.mapCode)}).`, `– ${t.mode}, first to ${t.firstTo} +2 on ${esc(t.mapName)} (${esc(t.mapCode)}).`)}</span></div>
          <div>${I.shuffle}<span><b>${L('Zufällige Auslosung', 'Random draw')}</b> ${L(`– ${Math.round((utc(t.startsAt) - utc(t.drawAt)) / 6e4)} Min. vor dem Start wird unter allen Eingecheckten zufällig ausgelost, wer gegen wen spielt. Absprechen mit Freunden geht also nicht.`, `– ${Math.round((utc(t.startsAt) - utc(t.drawAt)) / 6e4)} min before the start, who plays whom is drawn at random among everyone checked in. So no teaming up with friends.`)}</span></div>
          <div>${I.users}<span><b>${L('Beliebig viele Spieler', 'Any number of players')}</b> ${L('– sind alle Plätze voll, kommen automatisch neue dazu.', '– when all spots are full, new ones are added automatically.')}</span></div>
          <div>${I.users}<span><b>${L('Ungerade Zahl? Freilos', 'Odd number? Bye')}</b> ${L('– wer keinen Gegner hat, ist automatisch in der nächsten Runde.', '– whoever has no opponent goes straight to the next round.')}</span></div>
          <div>${I.clock}<span><b>${L('1 Minute für „Bereit“', '1 minute to get “Ready”')}</b> ${L('– wer nicht bereit ist, verliert kampflos.', "– if you're not ready, you lose by walkover.")}</span></div>
          <div>${I.flag}<span><b>${L('Gegner AFK?', 'Opponent AFK?')}</b> ${L(`Melde „gewonnen“ – dein Gegner hat dann 1 Minute zum Antworten, sonst zählt dein Sieg automatisch.`, 'Report “won” – your opponent then has 1 minute to respond, otherwise your win counts automatically.')}</span></div>
          <div>${I.headset}<span><b>${L('Streit?', 'Dispute?')}</b> ${L('Melden beide „gewonnen“, entscheidet der Support anhand der Replays.', 'If both report “won”, support decides using the replays.')}</span></div>
        </div>
      </div>
    </div>
    ${t.status === 'signup' && (t.players || []).length ? `<div class="st-card"><div class="st-h2"><h2>${L('Dabei', 'Signed up')}</h2><span class="aside">${de(t.entries)}</span></div>
      <div class="st-tplayers">${t.players.slice(0, 300).map(p => `<span class="st-tchip">${av(p.name, 'sm')}${esc(p.name)}</span>`).join('')}${t.players.length > 300 ? `<span class="st-tchip">+${de(t.players.length - 300)}</span>` : ''}</div></div>` : ''}
` : ''}
    ${(state.tourTab || 'prize') === 'prize' ? `
      <div class="st-pp-card">
        <div class="st-pp-title">🏆 ${L('Preisverteilung', 'Prize distribution')}</div>
        <div class="st-pp-total"><span class="lbl">${L('GESAMTES PREISPOOL', 'TOTAL PRIZE POOL')}</span>
          <span class="val">${t.currency === 'sp' ? '<span class="credit-icon"></span>' : '<span class="st-coin"></span>'} ${fmtN(t.prizeTotal)} <small>${L('Tokens', 'tokens')}</small></span>
          <small>${t.currency === 'sp' ? L('ScrimPass-Tokens · 1 Token = 1 € · wird automatisch ausgezahlt', 'ScrimPass tokens · 1 token = €1 · paid out automatically') : L('Scrim Tokens · wird automatisch ausgezahlt', 'Scrim Tokens · paid out automatically')}</small></div>
        ${groups.map((g, i) => `<div class="st-pp-row ${i === 0 ? 't1' : i === 1 ? 't2' : i === 2 ? 't3' : ''}">
          <span class="icon">${i === 0 ? '🥇' : i === 1 ? '🥈' : i === 2 ? '🥉' : '🏆'}</span>
          <span class="label">${g.from === g.to ? L(`${g.from}. Platz`, `Place ${g.from}`) : L(`${g.from}.–${g.to}. Platz`, `Places ${g.from}–${g.to}`)}${g.from !== g.to ? `<small>${L(`${g.to - g.from + 1} Spieler · je`, `${g.to - g.from + 1} players · each`)}</small>` : ''}</span>
          <span class="val">${t.currency === 'sp' ? '<span class="credit-icon"></span>' : '<span class="st-coin"></span>'} ${fmtN(g.v)}</span>
        </div>`).join('')}
        <p class="st-pp-note">${L('Fliegen mehrere in derselben Runde raus, steht vorne, wessen Match zuerst fertig gemeldet war.', 'If several players go out in the same round, whoever\'s match was reported first ranks higher.')}</p>
      </div>` : ''}
    ${state.tourTab === 'board' ? `${myTourBox(t)}
    ${bracketHTML(t)}
    ${t.status === 'done' && (t.standings || []).length ? `<div class="st-card"><div class="st-h2"><h2>${L('Endstand', 'Final standings')}</h2></div>
      <div class="st-tstand">${t.standings.slice(0, 64).map(e => `<div class="${t.me && e.id === t.me.entryId ? 'me' : ''}"><b>${e.place}.</b>${av(e.name, 'sm')}<span>${esc(e.name)}</span>${e.prize ? `<em>+${tAmount(t, e.prize)}</em>` : ''}</div>`).join('')}</div></div>` : ''}` : ''}`;
  };

  R['st-teams'] = () => {
    const mine = state.teams.filter(t => t.myStatus === 'member'), inv = state.teams.filter(t => t.myStatus === 'invited');
    const mates = state.teamSize === '2v2' ? 1 : 2;
    const team = t => { const mem = t.members.filter(m => m.status === 'member'), open = t.members.filter(m => m.status === 'invited');
      return `<div class="st-team"><span class="st-avs">${mem.map(m => av(m.name, 'lg')).join('')}</span>
      <div><b>${esc(t.name)}</b><small><span class="st-tag">${t.mode}</span>${WL(t.wins, t.losses)}${open.length ? ` · <span class="st-goldc">${L('eingeladen', 'invited')}: ${open.map(m => esc(m.name)).join(', ')}</span>` : ''}${!t.complete ? ` · ${L('noch nicht vollständig', 'not complete yet')}` : ''}</small></div>
      ${t.complete ? `<button class="st-btn" data-st-find="${t.mode}" data-st-team-id="${t.id}">${I.search}Zusammen suchen</button>` : `<form class="st-team-inv" data-st-inv="${t.id}"><input class="st-input" placeholder="ScrimPass-Name" required><button class="st-btn sec sm">${L('Einladen', 'Invite')}</button></form>`}
      <button class="st-btn ghost sm" data-st-leave="${t.id}" title="${t.owner ? L('Team auflösen', 'Disband team') : L('Team verlassen', 'Leave team')}">${I.x}</button></div>`; };
    return `
    ${ph('Teams', 'Feste Teams für 2v2 und 3v3: Ihr sucht gemeinsam und sammelt zusammen Siege.')}
    <div class="st-grid c21">
      <div class="st-stack">
        ${inv.map(t => `<div class="st-invite">${av(t.invitedBy)}<div style="flex:1; min-width:160px"><b style="font-size:13.5px">${esc(t.invitedBy)}</b> <span class="st-dim" style="font-size:13.5px">lädt dich ins ${t.mode}-Team <b style="color:var(--text)">„${esc(t.name)}“</b> ein</span></div><button class="st-btn sm" data-st-tacc="${t.id}">Annehmen</button><button class="st-btn ghost sm" data-st-leave="${t.id}">Ablehnen</button></div>`).join('')}
        ${mine.length ? mine.map(team).join('') : `<div class="st-card st-empty">${L('Du hast noch kein Team. Leg rechts eins an – deine Mates bekommen eine Einladung.', 'You have no team yet. Create one on the right – your mates get an invite.')}</div>`}
      </div>
      <form class="st-card" data-st-newteam>
        <div class="st-mini-head"><span class="st-ic">${I.userplus}</span><div><h3>Neues Team</h3><small>Mitspieler bekommen eine Einladung</small></div></div>
        <div class="st-seg">${['2v2', '3v3'].map(m => `<button type="button" class="${state.teamSize === m ? 'on' : ''}" data-st-size="${m}">${m}</button>`).join('')}</div>
        <label class="st-field"><span>Teamname</span><input class="st-input" name="name" placeholder="z. B. Night Owls" required maxlength="32"></label>
        ${Array.from({length:mates}, (_, i) => `<label class="st-field"><span>Mitspieler ${mates > 1 ? i + 1 : ''}</span><input class="st-input" name="m${i}" placeholder="ScrimPass-Name"></label>`).join('')}
        <button class="st-btn block">Team erstellen</button>
      </form>
    </div>`;
  };
  R['st-guide'] = () => `
    ${ph("So funktioniert's", 'Kostenlos spielen, gewinnen, Tokens bekommen – in vier Schritten.')}
    <div class="st-card">${steps()}</div>
    <div class="st-facts">
      <div class="st-fact"><span class="st-ic">${I.shield}</span><div><b>Kein Einsatz. Nie.</b><small>Mitspielen ist immer kostenlos – verlieren kostet nichts.</small></div></div>
      <div class="st-fact"><span class="st-ic">${I.coins}</span><div><b>${L('0,50 Tokens pro Sieg zum Start', '0.50 tokens per win to start')}</b><small>${L(`In deinen ersten ${RULES.bonusWins} Matches bringt jeder Sieg 0,50 Tokens, danach 0,20 – mit Twitch-Stream 0,30.`, `In your first ${RULES.bonusWins} matches every win pays 0.50 tokens, then 0.20 – 0.30 while streaming.`)}</small></div></div>
      <div class="st-fact"><span class="st-ic">${I.bank}</span><div><b>Auszahlen ab 10 Tokens</b><small>Aufs Konto oder als Guthabenkarte – oder in ScrimPass-Tokens mit 20 % Gebühr.</small></div></div>
    </div>
    <div class="st-grid c2">
      <div class="st-card">
        <div class="st-h2"><h2>Fair-Play-Regeln</h2></div>
        <div class="st-rules">
          <div class="st-rule"><span class="st-ic">${I.clock}</span><span><b>Melden ab ${RULES.reportAfter} Min.</b> Danach hat der andere ${RULES.voteMinutes} Minuten – ohne Antwort zählt die erste Meldung.</span></div>
          <div class="st-rule"><span class="st-ic">${I.map}</span><span><b>Nur auf unserer Map.</b> Tokens gibt's nur für Matches auf unserer Realistics-PvP-Map (Code ${MAPCODE}) – auf anderen Maps können wir nichts auszahlen.</span></div>
          <div class="st-rule"><span class="st-ic">${I.repeat}</span><span><b>Zufällige Gegner.</b> Aussuchen kann man sich niemanden. Deine letzten 2 Gegner kommen nicht direkt wieder – alle anderen schon, auch wenn du früher schon gegen sie gespielt hast. Wartest du länger als eine Minute, kann auch einer der letzten beiden kommen, aber nie dreimal hintereinander.</span></div>
          <div class="st-rule"><span class="st-ic">${I.zap}</span><span><b>Kein Tageslimit.</b> Spiel so viel du willst – jeder Sieg zählt, Saison-Preise kommen obendrauf.</span></div>
          <div class="st-rule"><span class="st-ic">${I.video}</span><span><b>Streitfall?</b> Unser Team entscheidet – ein Clip hilft am meisten.</span></div>
          <div class="st-rule"><span class="st-ic" style="color:var(--st-red); background:var(--st-red-soft); border-color:rgba(226,89,107,0.4)">${I.ban}</span><span><b>Absprachen & Falschmeldungen</b> führen zum Verlust der Tokens und zur Sperre.</span></div>
        </div>
      </div>
      <div class="st-faq">
        <details open><summary>Sind das dieselben Tokens wie bei ScrimPass?</summary><p>Nein – die Tokens aus Scrim Tokens sammelst du getrennt von deinen ScrimPass-Tokens. Ab 10 Tokens lässt du sie dir auszahlen wie bei ScrimPass: aufs Konto (7 % Gebühr) oder als Guthabenkarte. Direkt in ScrimPass-Tokens umwandeln geht auch, kostet aber 20 % Gebühr.</p></details>
        <details><summary>Kann ich mir meinen Gegner aussuchen?</summary><p>Nein, Gegner werden zufällig zugelost. Damit es abwechslungsreich bleibt, kommen deine letzten 2 Gegner nicht direkt wieder – alle anderen schon, egal ob du schon mal gegen sie gespielt hast. Wartest du länger als eine Minute, kann auch einer der letzten beiden kommen, aber nie dreimal hintereinander.</p></details>
        <details><summary>Was, wenn wir unterschiedliche Ergebnisse melden?</summary><p>Dann geht das Match automatisch an den Support. Ladet beide euer Replay direkt im Match hoch – wer falsch meldet, verliert die Tokens und kann gesperrt werden.</p></details>
        <details><summary>Muss ich den SP-Client installieren?</summary><p>Nein. Der SP-Client ist nur für Turniere nötig. Bei Scrim Tokens meldet ihr das Ergebnis selbst.</p></details>
        <details><summary>Wie finde ich ein Team für 2v2 oder 3v3?</summary><p>Lege unter „Teams“ ein festes Team an und lade deine Mates mit ihrem ScrimPass-Namen ein. Danach sucht ihr gemeinsam.</p></details>
        <details><summary>Wann bekomme ich meine Tokens?</summary><p>Sobald dein Gegner bestätigt – spätestens 5 Minuten nach deiner Meldung. Meldet er Niederlage, sofort.</p></details>
      </div>
    </div>`;

  // ---------- Startseite (gleicher Aufbau wie die ScrimPass-Startseite) ----------
  const ck = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 6 9 17l-5-5"/></svg>';
  const homeCard = (cls, m, live) => `<div class="tourney-card ${cls}">
      ${live ? `<div class="tc-top"><div class="tc-title"><span class="tc-badge">${m.mode}</span>Match läuft</div><span class="tc-live tw">${I.twitch}LIVE · ${m.tw ? m.tw.v : 0}</span></div>
      <div class="st-home-vs">${[m.a[0], m.b[0]].map((p, i) => `<div class="${i ? 'r' : ''}">${av(p[0])}<span><b>${esc(p[0])}</b><small>Epic: ${esc(EPIC[p[0]] || '–')}${epicCopy(EPIC[p[0]])}</small></span></div>`).join('<span class="vs">VS</span>')}</div>
      <div class="tc-meta"><span>Realistics · EU · First to ${RULES.firstTo} +2</span><span class="tc-mode">seit ${m.min} Min.</span></div>` : ''}
      <div class="tc-bottom"><span class="free-entry-pill">${I.shield}Kein Einsatz</span><span class="tc-credits">+${fmtS(payNow())} Tokens</span></div>
    </div>`;
  const seasonWeek = () => state.season && state.season.current != null ? state.season.current + 1 : 1;
  const seasonName = () => (state.season && state.season.season) || 'Winter-Saison';
  const seasonEnd = () => { const w = state.season && state.season.weeks; if(!w || !w.length) return ''; const [y, m, d] = w[w.length - 1].to.split('-'); return `${+d}.${+m}.`; };
  R['st-home'] = () => `
    <div class="hero st-home">
      <div class="live-pill"><span class="live-dot"></span><span><b data-st-online>${state.online}</b> online · <b data-st-inplay>${state.inplay}</b> Matches live</span></div>
      <h1 class="display">Scrim Tokens</h1>
      <h2 class="display" data-i18n-skip>${L('Gewinne <span class="g">Matches</span>, verdiene <span class="y">Tokens</span>', 'Win <span class="g">matches</span>, earn <span class="y">tokens</span>')}</h2>
      <p class="lead">1v1, 2v2 und 3v3 auf der Realistics-Map – kostenlos und ohne Einsatz. Jeder Sieg bringt dir Tokens – ab 10 Tokens auszahlbar.</p>
      <div class="stats-row">
        <div class="stat">${I.swords.replace('<svg', '<svg class="icon"')}<b class="stat-word">1v1 · 2v2 · 3v3</b></div>
        <div class="stat">${I.coins.replace('<svg', '<svg class="icon"')}<b class="stat-word">${state.loggedIn && state.bonusUsed >= RULES.bonusWins ? L(`${fmtS(RULES.pay)} Tokens pro Sieg`, `${fmtS(RULES.pay)} tokens per win`) : L('0,50 Tokens pro Sieg', '0.50 tokens per win')}</b></div>
        <div class="stat">${I.bank.replace('<svg', '<svg class="icon"')}<b class="stat-word">Auszahlbar ab 10 Tokens</b></div>
      </div>
      <div class="cta-row">
        <button class="btn-primary" data-go="st-play">${I.swords}Match finden</button>
        <button class="btn-secondary" data-st-scroll="st-home-how">So funktioniert's</button>
      </div>
      <div class="banner gold home-tourney-banner st-home-banner" role="button" tabindex="0" data-go="st-season">
        <div class="banner-icon">🏆</div>
        <div class="banner-text">${state.season && state.season.current == null && state.season.weeks && state.season.weeks.length
          ? `<div class="banner-title gold-text">${seasonName()} · ${L('Start am', 'starts')} ${(([y, m, d]) => `${+d}.${+m}.`)(state.season.weeks[0].from.split('-'))}</div><div class="banner-sub">${L('4 Wochen je 50 € · jetzt schon Rang aufsteigen', '4 weeks of €50 each · rank up now')}</div>`
          : `<div class="banner-title gold-text">${seasonName()} · Woche ${seasonWeek()} läuft</div><div class="banner-sub">Jede Woche 50 € in drei Ranglisten${seasonEnd() ? ' · bis ' + seasonEnd() : ''}</div>`}</div>
        <div class="banner-price gold-text">200 €</div>
      </div>

      <div class="feature-split">
        <div class="feature-cards">${homeCard('back-2', LIVE[2])}${homeCard('back-1', LIVE[4])}${homeCard('front', LIVE[0] || {mode:'1v1', a:[[ME === 'Gast' ? L('Du', 'You') : ME, state.rank]], b:[[L('Dein Gegner', 'Your opponent'), 'Gold']], min:0}, true)}</div>
        <div class="feature-content">
          <div class="feature-badge">${I.swords}SCRIM TOKENS</div>
          <h2 class="display">Spielen, gewinnen,<br>Tokens kassieren</h2>
          <ul class="feature-list">
            <li><span class="ic">⚡</span>Gegner auf deinem Niveau in unter einer Minute</li>
            <li><span class="ic">🤝</span>Beide melden das Ergebnis – fair und schnell</li>
            <li><span class="ic">💶</span>Ab 10 Tokens auszahlbar – aufs Konto oder als Guthabenkarte</li>
          </ul>
          <button class="btn-primary" data-go="st-play">${I.swords}Match finden</button>
        </div>
      </div>

      <h3 class="section-title display" id="st-home-how">So läuft ein Match</h3>
      <p class="section-sub">Vom Klick bis zu den Tokens meist 10–15 Minuten.</p>
      <div class="st-card st-home-steps">${steps()}</div>

      <h3 class="section-title display">Was ein Sieg bringt</h3>
      <p class="section-sub">Mitspielen kostet nie etwas – verlieren auch nicht.</p>
      <div class="pricing-grid">
        <div class="plan-card">
          <div class="plan-name display">${L('Zum Start', 'To start')}</div>
          <div class="plan-price">0,50 <span>Tokens je Sieg</span></div>
          <div class="plan-desc">${L(`In deinen ersten ${RULES.bonusWins} Matches.`, `In your first ${RULES.bonusWins} matches.`)}</div>
          <ul class="plan-features"><li>${ck}<span>Gilt in <b>1v1, 2v2 und 3v3</b></span></li><li>${ck}<span>Sofort auf deinem <b>Token-Konto</b></span></li><li>${ck}<span><b>Kein Einsatz</b> nötig</span></li></ul>
          <button class="plan-cta" data-go="st-play">Jetzt spielen</button>
        </div>
        <div class="plan-card featured">
          <div class="plan-badge">🎄 Winter-Saison</div>
          <div class="plan-name display">Saison-Preise</div>
          <div class="plan-price">200 € <span>Preisgeld</span></div>
          <div class="plan-desc">Jede Woche 50 € – 28 Plätze bekommen Geld.</div>
          <ul class="plan-features"><li>${ck}<span><b>20 €</b> Meiste Siege</span></li><li>${ck}<span><b>15 €</b> Längste Siegesserie</span></li><li>${ck}<span><b>15 €</b> Meiste Matches</span></li></ul>
          <button class="plan-cta" data-go="st-season">Rangliste ansehen</button>
        </div>
        <div class="plan-card">
          <div class="plan-name display">Jeder weitere Sieg</div>
          <div class="plan-price">0,20 <span>Tokens je Sieg</span></div>
          <div class="plan-desc">${L(`Ab deinem ${RULES.bonusWins + 1}. Match – mit Twitch-Stream 0,30.`, `From your ${RULES.bonusWins + 1}rd match – 0.30 while streaming.`)}</div>
          <ul class="plan-features"><li>${ck}<span><b>Kein Tageslimit</b> – spiel so viel du willst</span></li><li>${ck}<span><b>Auszahlbar ab ${RULES.payoutAt}</b> Tokens</span></li><li>${ck}<span>Aufs Konto oder als <b>Guthabenkarte</b></span></li></ul>
          <button class="plan-cta" data-st-convert>${L('Tokens auszahlen', 'Withdraw tokens')}</button>
        </div>
      </div>
    </div>`;

  // ---------- Rendern & Welt ----------
  // Ein Konto für beide Seiten: wer bei ScrimPass angemeldet ist, ist es auch hier (und umgekehrt).
  const PERSONAL = {'st-match':'Mein Match', 'st-wallet':'Dein Token-Konto', 'st-history':'Deine Matches', 'st-tasks':'Deine Aufgaben', 'st-teams':'Deine Teams'};
  const needLogin = () => { if(state.loggedIn) return false; location.href = '/login'; return true; };
  const loginCard = title => `${ph(title, '')}
    <div class="st-card st-login"><span class="st-ic lg">${I.lock}</span><div><b>Melde dich an</b>
      <p>Ein Konto für ScrimPass und Scrim Tokens: Einmal anmelden – dann bist du auf beiden Seiten eingeloggt, mit deinem Epic-Konto, deinen Tokens und Auszahlungsdaten.</p></div>
      <a class="st-btn" href="/login">Anmelden</a></div>`;
  // ---------- Daten je Seite nachladen ----------
  const loadedAt = {};
  async function loadLive(){
    const j = await fetch('/api/st/live').then(r => r.ok ? r.json() : null).catch(() => null); if(!j) return;
    applyInfo(j.info);
    LIVE.length = 0; DONE.length = 0;
    j.live.forEach(m => { [...m.a, ...m.b].forEach(p => { if(p.epic) EPIC[p.sp] = p.epic; });
      const t = [...m.a, ...m.b].find(p => p.twitch && p.twitch.live);
      LIVE.push({id:m.id, mode:m.mode, a:m.a.map(p => [p.sp, p.rank]), b:m.b.map(p => [p.sp, p.rank]), min:m.min, st:PHASE_OF[m.phase] || 'play',
        tw:t ? {n:t.sp, v:t.twitch.viewers, login:t.twitch.login} : null}); });
    j.done.forEach(d => DONE.push({mode:d.mode, w:d.w, l:d.l, ago:d.ago, how:{confirmed:'bestätigt', loss_reported:'bestätigt', auto:'automatisch', support:'Support'}[d.how] || '', pay:d.pay}));
  }
  async function loadSeason(){
    const j = await fetch('/api/st/season').then(r => r.ok ? r.json() : null).catch(() => null); if(!j) return;
    state.season = j;
    if(j.prizes) Object.keys(j.prizes).forEach(k => { if(CATS[k]){ CATS[k].prize = j.prizes[k]; CATS[k].pot = j.prizes[k].reduce((a, b) => a + b, 0); } });
    if(j.endsAt) SEASON_END = utc(j.endsAt);
    else if(j.startsAt && j.current == null) SEASON_END = utc(j.startsAt);       // vor dem Start: Countdown bis Woche 1
  }
  async function loadTasks(){ const j = await fetch('/api/st/tasks').then(r => r.ok ? r.json() : null).catch(() => null); if(j) applyTasks(j); }
  async function loadHistory(){
    const j = await fetch('/api/st/history').then(r => r.ok ? r.json() : null).catch(() => null); if(!j) return;
    state.history = j.matches.map(h => ({t:when(h.at), mode:h.mode, vs:h.vs, res:h.res, how:h.res === 'p' ? L('läuft noch', 'in progress') : (HOW[h.how] || ''), pay:h.pay,
      note:h.res === 'p' ? L('Match läuft – Ergebnis offen', 'Match running – result open') : ''}));
  }
  async function loadTeams(){
    const j = await fetch('/api/st/teams').then(r => r.ok ? r.json() : null).catch(() => null); if(!j) return;
    state.teams = j.teams;
    TEAMS.length = 0;
    j.teams.filter(t => t.myStatus === 'member' && t.complete).forEach(t => {
      t.members.forEach(m => { if(m.epic) EPIC[m.name] = m.epic; });
      TEAMS.push({id:t.id, n:t.name, mode:t.mode, mates:t.members.filter(m => !m.me && m.status === 'member').map(m => m.name),
        online:t.members.filter(m => !m.me && m.online).map(m => m.name), rank:state.rank, rec:WL(t.wins, t.losses)}); });
  }
  async function loadLedger(){ const j = await fetch('/api/st/ledger').then(r => r.ok ? r.json() : null).catch(() => null); if(j){ state.ledger = j.entries; state.payouts = j.payouts; } }
  async function loadRanks(){ const j = await fetch('/api/st/ranks').then(r => r.ok ? r.json() : null).catch(() => null); if(j){ state.ranksInfo = j; state.ranksPct = Object.fromEntries(j.ranks.map(r => [r.rank, r.pct])); } }
  const NEEDS = {'st-home':[loadLive, loadSeason], 'st-live':[loadLive], 'st-play':[loadLive, loadTeams, loadRanks], 'st-season':[loadSeason], 'st-ranks':[loadRanks],
    'st-tasks':[loadTasks], 'st-history':[loadHistory], 'st-teams':[loadTeams], 'st-wallet':[loadLedger], 'st-tourney':[loadTours, loadTeams]};
  const PERSONAL_LOAD = new Set([loadTasks, loadHistory, loadTeams, loadLedger]);
  async function ensure(name, force){
    const fns = (NEEDS[name] || []).filter(f => state.loggedIn || !PERSONAL_LOAD.has(f));
    if(!fns.length) return;
    if(!force && loadedAt[name] && Date.now() - loadedAt[name] < 4000) return;
    loadedAt[name] = Date.now();
    await Promise.all(fns.map(f => f()));
    const a = document.querySelector('.st-view.active');
    if(a && a.id === 'view-' + name){ const keep = window.scrollY; render(name, true); window.scrollTo(0, keep); }
  }
  // Live-Liste etc. sichtbar? Alle paar Sekunden still aktualisieren (außer im eigenen Match-Raum)
  setInterval(() => { const a = document.querySelector('.st-view.active'); if(!a || document.hidden) return; const n = a.id.replace('view-', '');
    if(n === 'st-live' && state.spectate) return; if(['st-live', 'st-home', 'st-season', 'st-tourney'].includes(n)) ensure(n, true); }, 10000);
  function render(name, fromLoad){
    if(!fromLoad) ensure(name);

    const el = document.getElementById('view-' + name);
    if(!el || !R[name]) return;
    el.innerHTML = name === 'st-home' ? R[name]() : `<div class="st-wrap">${!state.loggedIn && PERSONAL[name] ? loginCard(PERSONAL[name]) : R[name]()}</div>`;
    bind(el, name);
    if(name === 'st-play') fitQueue();          // gleich mit anpassen -- kein Zucken durch ein späteres Nachrücken
    if(name === 'st-ranks' && state.rankJump && Date.now() - state.rankJump < 3000) jumpToRanks();   // Daten kamen nach: Ansicht halten
    setTopVar();
  }
  // Unterkante der oberen Leiste -> CSS-Variable, damit der Match-Chat genau in den Rest des Fensters passt
  // Unterkante der festen Kopfzeile -- inklusive Turnier-Leiste, falls sie gerade da ist
  function headBottom(){
    const tb = document.querySelector('.main > .topbar'), bar = document.getElementById('st-tourbar');
    return Math.max(tb ? tb.getBoundingClientRect().bottom : 0, bar ? bar.getBoundingClientRect().bottom : 0);
  }
  function setTopVar(){
    const tb = document.querySelector('.main > .topbar');
    // getBoundingClientRect liefert sichtbare Pixel, CSS rechnet beim Desktop-Zoom in ungezoomten -> zurückrechnen
    const z = parseFloat(getComputedStyle(document.documentElement).zoom) || 1;
    if(tb) document.documentElement.style.setProperty('--st-top', (headBottom() / z).toFixed(1) + 'px');
  }
  window.addEventListener('resize', setTopVar);
  const rerender = () => { const a = document.querySelector('.st-view.active'); if(a) render(a.id.replace('view-', '')); };
  function bind(root, name){
    const on = (sel, fn) => root.querySelectorAll(sel).forEach(b => b.addEventListener('click', () => fn(b)));
    on('[data-st-find]', b => { if(b.dataset.stTeamId){ const k = TEAMS.filter(t => t.mode === b.dataset.stFind).findIndex(t => t.id === +b.dataset.stTeamId); if(k >= 0) state.pickTeam[b.dataset.stFind] = k; } openMM(b.dataset.stFind); });
    on('[data-go]', b => showView(b.dataset.go));
    on('[data-st-pick]', b => { if(state.pickMode === b.dataset.stPick) return; state.pickMode = b.dataset.stPick; const y = window.scrollY; render(name, true); window.scrollTo(0, y); });
    on('[data-st-team]', b => { state.pickTeam[state.pickMode] = +b.dataset.stTeam; render(name); });
    on('[data-st-search]', () => openMM(state.pickMode));
    root.querySelectorAll('.st-q-mgo').forEach(b => b.addEventListener('click', e => e.stopPropagation()));
    root.querySelectorAll('[data-st-pick]').forEach(b => b.addEventListener('keydown', e => { if((e.key === 'Enter' || e.key === ' ') && e.target === b){ e.preventDefault(); b.click(); } }));
    on('[data-st-copy]', b => { try { navigator.clipboard.writeText(b.dataset.stCopy); } catch(e){} const o = b.innerHTML; b.innerHTML = I.check + 'Kopiert'; setTimeout(() => b.innerHTML = o, 1400); });
    on('[data-st-twitch]', async () => {
      if(needLogin()) return;
      const t = state.tw;
      if(t && t.configured){
        if(!t.connected){ location.href = '/auth/twitch/login'; return; }
        await fetch('/api/twitch/disconnect', {method:'POST'}); await loadTwitch(); render(name);
        stNote(L('Twitch getrennt – du kannst es jederzeit wieder verknüpfen.', 'Twitch disconnected – you can link it again any time.')); return;
      }
      // Twitch-App noch nicht eingetragen: kein Schein-Schalter, nur ein ehrlicher Hinweis
      stNote(L('Die Twitch-Verknüpfung wird gerade eingerichtet – bald kannst du hier deinen Kanal verbinden.', 'The Twitch connection is being set up – you can link your channel here soon.'));

    });
    on('[data-st-conn]', () => goConnections());
    on('[data-st-convert]', () => openConv());
    if(name === 'st-match') bindRoom(root);
    if(name === 'st-live' && state.spectate) bindSpectate(root);
    on('[data-st-scroll]', b => document.getElementById(b.dataset.stScroll).scrollIntoView({behavior:'smooth', block:'start'}));
    on('[data-st-live]', b => { state.liveFilter = b.dataset.stLive; render(name); });
    on('[data-st-board]', b => { state.board = b.dataset.stBoard; render(name); });
    on('[data-st-hist]', b => { state.histFilter = b.dataset.stHist; render(name); });
    on('[data-st-size]', b => { state.teamSize = b.dataset.stSize; render(name); });
    on('[data-st-tacc]', async b => { if(await api(`/api/st/teams/${b.dataset.stTacc}/accept`, {})){ await loadTeams(); render(name); } });
    on('[data-st-leave]', async b => { if(await api(`/api/st/teams/${b.dataset.stLeave}/leave`, {})){ await loadTeams(); render(name); stNote(L('Team verlassen', 'Left the team')); } });
    root.querySelectorAll('[data-st-inv]').forEach(f => f.addEventListener('submit', async e => { e.preventDefault(); const v = f.querySelector('input').value.trim(); if(!v) return;
      if(await api(`/api/st/teams/${f.dataset.stInv}/invite`, {username:v})){ stNote(L('Einladung verschickt', 'Invite sent')); await loadTeams(); render(name); } }));
    const nt = root.querySelector('[data-st-newteam]');
    if(nt) nt.addEventListener('submit', async e => { e.preventDefault(); if(needLogin()) return;
      const fd = new FormData(nt), invite = [...fd.keys()].filter(k => /^m\d$/.test(k)).map(k => String(fd.get(k)).trim()).filter(Boolean);
      if(await api('/api/st/teams', {mode:state.teamSize, name:String(fd.get('name')).trim(), invite})){ stNote(L('✅ Team erstellt – Einladungen sind raus', '✅ Team created – invites sent')); await loadTeams(); render(name); } });
    on('[data-st-tour]', async b => { state.tourId = +b.dataset.stTour; state.tour = null; state.tourTab = null; await loadTours();
      state.tourTab = 'prize'; render(name, true); window.scrollTo(0, 0); });
    on('[data-st-tback]', () => { state.tourId = null; state.tour = null; render(name, true); });
    on('[data-st-ttab]', b => { state.tourTab = b.dataset.stTtab; render(name, true); });
    on('[data-st-tlogin]', () => needLogin());
    on('[data-st-watch]', b => { state.watchFrom = 'st-tourney'; openWatch(b.dataset.stWatch); });
    on('[data-st-jump]', b => { const sl0 = b.dataset.stJump;
      if(state.tourTab !== 'board'){ state.tourTab = 'board'; render(name, true); setTimeout(() => { const nb = document.querySelector(`#view-${name} [data-st-jump]`); if(nb) nb.click(); }, 60); return; }
      const sl = sl0, el = sl ? root.querySelector(`.st-bk-m[data-slot="${sl}"]`) : root.querySelector('#st-bracket');
      if(!el) return; el.scrollIntoView({behavior:'smooth', block:'center', inline:'center'}); el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash'); });
    on('[data-st-tact]', async b => {
      if(needLogin()) return;
      const act = b.dataset.stTact, t = state.tour;
      let body = {};
      if(act === 'join' && t.mode !== '1v1'){
        const team = (state.teams || []).find(x => x.mode === t.mode && x.myStatus === 'member' && x.complete);
        if(!team){ stNote(L(`Für ${t.mode} brauchst du ein vollständiges Team – leg eins unter „Teams“ an.`, `For ${t.mode} you need a complete team – create one under “Teams”.`)); showView('st-teams'); return; }
        body = {teamId:team.id};
      }
      b.disabled = true;
      const j = await api(`/api/st/tournaments/${t.id}/${act}`, body);
      if(j){ state.tour = j; stNote(act === 'join' ? (j.me && j.me.checkedIn ? L('✅ Angemeldet und eingecheckt', '✅ Signed up and checked in') : L('✅ Angemeldet – denk an den Check-in', '✅ Signed up – remember to check in'))
        : act === 'checkin' ? L('✅ Eingecheckt – bleib auf der Seite', '✅ Checked in – stay on the page') : L('Abgemeldet', 'Withdrawn')); await loadTours(); }
      render(name, true);
    });
    on('[data-st-claim]', async b => {
      if(needLogin()) return;
      b.disabled = true;
      const j = await api(`/api/st/tasks/${b.dataset.stClaim}/claim`, {});
      if(j){ applyTasks(j); applyMe(j.me); stNote(L('✅ Belohnung abgeholt', '✅ Reward claimed')); }
      render(name);
    });
  }
  const PASS_VIEWS = new Set(['home', 'matches', 'tournaments', 'matchdetail', 'history', 'dropmaps', 'myplan', 'referrals', 'redeem', 'spclient']);
  // Eine Seite für beide Bereiche: kein Umschalten mehr, nur die Farbe des aktuellen Bereichs gleitet mit
  // Zwei Versionen: getrennt mit Umschaltleiste (Standard, live) und verbunden als Vorschau (?verbunden)
  const CLASSIC = !/[?&]verbunden\b/.test(location.search);
  (function noLive(){
    // Live-Matches (Zuschauen bei anderen) gibt es in keiner Version mehr
    document.querySelectorAll('.nav-item[data-view="st-live"], .nav-item[data-view="st-wallet"]').forEach(b => b.remove());
    document.querySelectorAll('.st-side-pill[data-view="st-live"]').forEach(p => { p.removeAttribute('data-view'); p.classList.add('static'); });
  })();
  (function merge(){
    if(CLASSIC) return;
    document.body.classList.add('merged');
    if(!document.querySelector('.theme-glow')){ const g = document.createElement('div'); g.className = 'theme-glow'; g.innerHTML = '<i class="g-sp"></i><i class="g-st"></i>'; document.body.prepend(g); }
    // Ein gemeinsames Menü, nach Zweck sortiert. Jeder Punkt behält seine Farbe: ScrimPass violett, Scrim Tokens grün.
    const sp = document.querySelector('[data-world-nav="pass"]'), st = document.querySelector('[data-world-nav="tokens"]');
    if(!sp || !st || document.querySelector('.merged-nav')) return;
    const pick = (root, sel) => root.querySelector(sel);
    const item = (root, view, zone, label) => { const b = pick(root, `.nav-item[data-view="${view}"]`); if(!b) return null; b.dataset.zone = zone;
      if(label){ const t = [...b.childNodes].find(n => n.nodeType === 3 && n.textContent.trim()); if(t) t.textContent = label; } return b; };
    const groups = [
      [L('Spielen', 'Play'), [item(st, 'st-play', 'st', L('Match finden', 'Find match')), item(sp, 'matches', 'sp', L('Gratisrunden', 'Free games')),
        item(sp, 'tournaments', 'sp', L('Turniere', 'Tournaments')), item(st, 'st-match', 'st')]],
      [L('Fortschritt', 'Progress'), [item(st, 'st-season', 'st'), item(st, 'st-ranks', 'st', L('Ränge & Aufgaben', 'Ranks & challenges'))]],
      [L('Lernen', 'Learn'), [item(sp, 'dropmaps', 'sp', 'Masterclass')]],
      [L('Ich', 'Me'), [item(st, 'st-history', 'st', L('Matchverlauf', 'Match history')),
        item(st, 'st-teams', 'st'), item(sp, 'referrals', 'sp', L('Freunde einladen', 'Invite friends'))]],
      [L('Hilfe', 'Help'), [item(st, 'st-guide', 'st'), item(sp, 'settings', 'sp'), pick(sp, '#nav-admin'), pick(sp, '#nav-st-admin')]],
    ];
    // Abzeichen der K.-o.-Turniere wandert zum gemeinsamen Punkt "Turniere"
    const tnb = st.querySelector('[data-st-tour-nb]'), tItem = sp.querySelector('.nav-item[data-view="tournaments"]');
    if(tnb && tItem) tItem.appendChild(tnb);
    // Eine Marke: Scrim Tokens. Logo oben führt zur Scrim-Tokens-Startseite.
    const brand = document.querySelector('.brand'); if(brand) brand.dataset.view = 'st-home';
    const nav = document.createElement('div'); nav.className = 'merged-nav';
    const pill = pick(st, '.st-side-pill'), client = pick(sp, '.sp-client-tab');
    const top = document.createElement('div'); top.className = 'mg-top';
    if(client) top.appendChild(client);
    if(pill){ pill.removeAttribute('data-view'); pill.classList.add('static'); top.appendChild(pill); }
    nav.appendChild(top);
    groups.forEach(([label, items]) => {
      const list = items.filter(Boolean); if(!list.length) return;
      const l = document.createElement('div'); l.className = 'nav-label'; l.textContent = label;
      const g = document.createElement('div'); g.className = 'nav-group'; list.forEach(b => g.appendChild(b));
      nav.append(l, g);
    });
    sp.before(nav);
    sp.hidden = true; st.hidden = true; sp.classList.add('mg-old'); st.classList.add('mg-old');
  })();
  let swapT = null;
  function setWorld(w){
    if(state.world && state.world !== w){ document.body.classList.add('theme-swap'); clearTimeout(swapT); swapT = setTimeout(() => document.body.classList.remove('theme-swap'), 500); }
    state.world = w;
    document.body.classList.toggle('world-tokens', w === 'tokens');
    const bm = document.querySelector('.brand-mark'); if(bm) bm.setAttribute('aria-label', w === 'tokens' ? 'Scrim Tokens' : 'ScrimPass');
    try { localStorage.setItem('sp_world', w); } catch(e){}
  }
  const baseShow = showView;
  let openingWatch = false;
  window.showView = function(name){
    if(state.spectate && !openingWatch) { clearTimeout(specT); state.spectate = null; }
    if(name === 'st-live' && !state.isAdmin && !state.spectate) name = 'st-play';          // Zuschauen bei fremden Matches: nur noch für den Support
    if(name === 'st-wallet'){ openConv(); return; }      // Token-Konto gibt es nicht mehr -- direkt Auszahlen
    if(name === 'st-tourney') state.tourTab = 'prize';   // Turniere öffnen immer mit dem Preispool
    if(String(name).startsWith('st-')){ setWorld('tokens'); render(name); }
    else if(PASS_VIEWS.has(name)) setWorld('pass');
    const r = baseShow.apply(this, [name].concat([].slice.call(arguments, 1)));
    if(String(name).startsWith('st-')) window.scrollTo(0, 0);
    if(name === 'st-play') jumpToQueue();
    if(name === 'st-ranks'){ state.rankJump = Date.now(); jumpToRanks(); }
    if(name === 'st-match' && state.match) setTimeout(jumpToRoom, 30);
    mgTabs(name);
    return r;
  };
  // Zusammengelegte Seiten: ein Menüpunkt, oben Reiter zum Umschalten (die Farbe folgt dem Reiter)
  const MG_SETS = [
    [['st-history', L('1v1 – 3v3', '1v1 – 3v3'), 'st'], ['history', 'Battle Royale', 'sp']],
    [['tournaments', 'Battle Royale', 'sp'], ['st-tourney', L('1v1 K.-o.', '1v1 knockout'), 'st']],
    [['st-ranks', L('Ränge', 'Ranks'), 'st'], ['st-tasks', L('Aufgaben', 'Challenges'), 'st']],
    [['dropmaps', 'Dropmaps', 'sp'], ['myplan', L('Mein Plan', 'My plan'), 'sp'], ['redeem', 'Shop', 'sp']],
  ];
  let mgBar = null;
  function mgTabs(name){
    if(!document.body.classList.contains('merged')) return;
    const set = MG_SETS.find(x => x.some(t => t[0] === name));
    const host = document.getElementById('view-' + name);
    if(!mgBar){ mgBar = document.createElement('div'); mgBar.className = 'mg-tabs'; }
    if(!set || !host){ mgBar.hidden = true; return; }
    host.parentNode.insertBefore(mgBar, host.parentNode.querySelector('.view'));
    mgBar.hidden = false;
    mgBar.innerHTML = set.map(([v, label, zone]) => `<button class="mg-tab ${zone} ${v === name ? 'on' : ''}" data-mg-go="${v}">${label}</button>`).join('');
    mgBar.querySelectorAll('[data-mg-go]').forEach(b => b.onclick = () => showView(b.dataset.mgGo));
    // der gemeinsame Menüpunkt bleibt markiert
    const lead = document.querySelector(`.merged-nav .nav-item[data-view="${set[0][0]}"]`) || document.querySelector(`.merged-nav .nav-item[data-view="${set[1][0]}"]`);
    if(lead) lead.classList.add('active');
  }
  // Match finden: direkt zur Modus-Karte springen (Überschrift liegt darüber, man kann hochscrollen).
  // Läuft schon ein Match, bleibt dessen Hinweis oben sichtbar.
  // Match finden: der ganze Kasten (mit Rändern) soll ins Fenster passen – egal welches Gerät.
  // Passt er nicht, wird er stufenweise kompakter (Abstände, dann Beschreibungen, dann Mitspieler-Zeile).
  const FIT_LEVELS = ['fit1', 'fit2', 'fit3'];
  function fitQueue(){
    const v = document.getElementById('view-st-play'), card = v && v.querySelector('.st-q'), tb = document.querySelector('.main > .topbar');
    if(!card || !tb || !v.classList.contains('active')) return;
    FIT_LEVELS.forEach(c => card.classList.remove(c));
    const z = parseFloat(getComputedStyle(document.documentElement).zoom) || 1;
    const avail = window.innerHeight - Math.max(0, headBottom()) - 28 * z;
    state.qFit = '';
    for(const c of FIT_LEVELS){
      if(card.getBoundingClientRect().height <= avail) break;
      card.classList.add(c); state.qFit = c;
    }
  }
  // Ränge: Standardansicht = dein Rang + Rangsystem direkt im Bild (Titel/Reset darüber per Hochscrollen, Infos darunter)
  function jumpToRanks(){
    const v = document.getElementById('view-st-ranks'), tb = document.querySelector('.main > .topbar');
    const t = v && v.querySelector('.st-rank-hero'), card = t && t.closest('.st-card');
    if(!card || !tb) return;
    const z = parseFloat(getComputedStyle(document.documentElement).zoom) || 1;
    const go = () => { const y = window.scrollY + card.getBoundingClientRect().top - headBottom() - 14 * z;
      if(Math.abs(y - window.scrollY) > 2) window.scrollTo(0, Math.max(0, Math.round(y))); };
    go(); requestAnimationFrame(go);
  }
  function jumpToQueue(){
    const v = document.getElementById('view-st-play'), tb = document.querySelector('.main > .topbar');
    const t = v && (v.querySelector('.st-active') || v.querySelector('.st-q'));
    if(!t || !tb) return;
    fitQueue();
    const z = parseFloat(getComputedStyle(document.documentElement).zoom) || 1, top = headBottom();
    const y = window.scrollY + t.getBoundingClientRect().top - top - 14 * z;
    if(y > 0) window.scrollTo(0, Math.round(y));
    // Leisten können beim Scrollen ihre Höhe ändern (Handy): einmal nachmessen und korrigieren
    requestAnimationFrame(() => { const tb2 = headBottom(), d = t.getBoundingClientRect().top - tb2 - 14 * z;
      if(Math.abs(d) > 2) window.scrollTo(0, Math.max(0, Math.round(window.scrollY + d))); });
  }
  // Match-Raum (eigener oder zuschauen): direkt zum Map-Code springen – darunter stehen beide Spieler-Karten komplett,
  // der Kopf mit „1v1 Realistics“ liegt darüber (hochscrollen)
  let roomFit = '';
  function fitRoom(){
    // Platz ab dem Map-Code bis unten: passt der Bereich bis zum Ende der Spieler-Karten nicht, stufenweise kompakter
    const v = document.querySelector('.st-view.active'), room = v && v.querySelector('.st-room2'), tb = document.querySelector('.main > .topbar');
    if(!room || !tb || window.innerWidth <= 860) return;
    const map = room.querySelector('.st-maprow'), arena = room.querySelector('.st-arena');
    if(!map || !arena) return;
    room.classList.remove('rfit1', 'rfit2');
    const z = parseFloat(getComputedStyle(document.documentElement).zoom) || 1;
    const avail = window.innerHeight - headBottom() - 30 * z;
    for(const c of ['rfit1', 'rfit2']){
      if(arena.getBoundingClientRect().bottom - map.getBoundingClientRect().top <= avail) break;
      room.classList.add(c);
    }
    roomFit = ['rfit1', 'rfit2'].filter(c => room.classList.contains(c)).join(' ');
  }
  function jumpToRoom(){
    const v = document.querySelector('.st-view.active'), tb = document.querySelector('.main > .topbar');
    const t = v && v.querySelector('.st-room2 .st-maprow');
    if(!t || !tb) return;
    fitRoom();
    const z = parseFloat(getComputedStyle(document.documentElement).zoom) || 1;
    // passt der ganze Raum bis zum Ende der Spieler-Karten schon so ins Fenster, bleibt der Kopf mit „1v1 Realistics“ sichtbar
    const arena = v.querySelector('.st-arena');
    if(arena && window.scrollY === 0 && arena.getBoundingClientRect().bottom <= window.innerHeight - 16 * z) return;
    const y = window.scrollY + t.getBoundingClientRect().top - headBottom() - 14 * z;
    if(y > 0) window.scrollTo(0, Math.round(y));
    setTimeout(() => { const d = t.getBoundingClientRect().top - headBottom() - 14 * z;
      if(Math.abs(d) > 2) window.scrollTo(0, Math.max(0, Math.round(window.scrollY + d))); }, 60);
  }
  let fitT = null;
  window.addEventListener('resize', () => { clearTimeout(fitT); fitT = setTimeout(() => { fitQueue(); fitRoom(); }, 120); });
  document.querySelectorAll('[data-world-go]').forEach(b => b.addEventListener('click', () => {
    showView(b.dataset.worldGo === 'tokens' ? 'st-home' : 'home');
  }));
  document.addEventListener('click', e => {
    if(state.world === 'tokens' && e.target.closest('.brand')){ e.preventDefault(); e.stopPropagation(); showView('st-home'); }
  }, true);
  // ---------- Gleiches Konto auf beiden Seiten: Name & Epic-Name aus ScrimPass übernehmen ----------
  function goConnections(){ showView('profile'); setTimeout(() => document.querySelector('.profile-tab[data-tab="connections"]')?.click(), 0); }
  (async () => {
    try {
      const pr = await fetch('/api/profile');
      if(pr.status === 401){ state.loggedIn = false; state.epicOk = false; state.epicName = ''; ME = 'Gast'; rerender(); return; }
      const p = pr.ok ? await pr.json() : null;
      const c = await fetch('/api/connections').then(r => r.ok ? r.json() : null);
      if(p && p.username) ME = p.username;
      if(c){ state.epicOk = !!(c.epic && c.epic.connected); state.epicName = state.epicOk ? c.epic.username : ''; }
      await loadTwitch();
      rerender(); navBadge();
      [0, 1200, 4000].forEach(ms => setTimeout(addAdminLink, ms));
      const tq = new URLSearchParams(location.search).get('st_twitch');
      if(tq){
        history.replaceState(null, '', location.pathname + location.hash);
        showView('st-play');
        stNote({ok:L('✅ Twitch verbunden – ab 5 Zuschauern bekommst du den Stream-Bonus automatisch.', '✅ Twitch connected – with 5+ viewers you get the stream bonus automatically.'),
          taken:L('Dieser Twitch-Kanal ist schon mit einem anderen ScrimPass-Konto verknüpft.', 'This Twitch channel is already linked to another ScrimPass account.'),
          cancelled:L('Twitch-Verknüpfung abgebrochen.', 'Twitch connection cancelled.'),
          not_configured:L('Die Twitch-Verknüpfung ist noch nicht eingerichtet.', 'The Twitch connection isn\'t set up yet.')}[tq] || L('Twitch-Verknüpfung hat nicht geklappt – versuch es bitte nochmal.', 'Twitch connection failed – please try again.'));
      }
    } catch(e){}
  })();

  // Statistik im Avatar-Menü: in der Scrim-Tokens-Welt die Scrim-Tokens-Zahlen
  const sov = document.createElement('div');
  sov.className = 'st-ov';
  sov.innerHTML = '<div class="st-mm st-stats" role="dialog" aria-modal="true"></div>';
  document.body.appendChild(sov);
  const closeStats = () => sov.classList.remove('open');
  sov.addEventListener('click', e => { if(e.target === sov) closeStats(); });
  document.addEventListener('keydown', e => { if(e.key === 'Escape') closeStats(); });
  function openStats(){
    const tot = state.wins + state.losses, rate = tot ? Math.round(state.wins / tot * 100) : 0;
    const i = RANKS.findIndex(r => r.k === state.rank), next = RANKS[i + 1];
    const MODESTAT = ['1v1', '2v2', '3v3'].map(m => [m, ...((state.split || {})[m] || [0, 0])]);
    sov.querySelector('.st-stats').innerHTML = `<button class="st-mm-x" data-x aria-label="Schließen">${I.x}</button>
      <div class="st-stats-head">${av(ME, 'xl')}<div><div class="st-label" style="color:var(--st)">Statistik · Scrim Tokens</div><h3>${esc(ME)}</h3>
        <small>${badge(state.rank, 14)} ${state.rank} · ${de(state.wins)} Siege${state.epicOk ? ` · ${epicTag(state.epicName)}` : ''}</small></div></div>
      <div class="st-stats-hero"><div><span class="st-label">Mit Scrim Tokens verdient</span><b class="st-mint">${fmt(state.earned)} <small>Tokens</small></b></div><div class="r"><span class="st-label">Siegquote</span><b>${rate} %</b></div></div>
      <div class="st-wl"><span class="w" style="width:${rate}%"></span><span class="l" style="width:${100 - rate}%"></span></div>
      <div class="st-wl-leg"><span><i class="w"></i><b>${state.wins}</b> Siege</span><span><b>${state.losses}</b> Niederlagen<i class="l"></i></span></div>
      <div class="st-stats-grid">
        <div><span class="st-label">Matches</span><b>${tot}</b></div>
        <div><span class="st-label">Beste Serie</span><b>${state.best}</b></div>
        <div><span class="st-label">Aktuelle Serie</span><b>${state.streak}</b></div>
        <div><span class="st-label">Rang</span><b style="color:${RC[state.rank]}">${state.rank}</b></div>
        <div><span class="st-label">Bis ${next ? next.k : '–'}</span><b>${next ? next.min - (state.rankWins || 0) : 0}</b></div>
        <div><span class="st-label">Token-Konto</span><b class="st-goldc">${fmt(state.wallet)}</b></div>
      </div>
      <div class="st-stats-modes">${MODESTAT.map(([m, w, l]) => `<div><span class="st-tag">${m}</span><span class="st-bar sm"><i style="width:${Math.round(w / (w + l) * 100)}%"></i></span><span class="v">${WL(w, l)}</span></div>`).join('')}</div>
      <div class="st-mm-row"><button class="st-btn ghost" data-pass>ScrimPass-Statistik</button><button class="st-btn" data-hist>${I.clock}Meine Matches</button></div>`;
    const box = sov.querySelector('.st-stats');
    box.querySelector('[data-x]').onclick = closeStats;
    box.querySelector('[data-hist]').onclick = () => { closeStats(); showView('st-history'); };
    box.querySelector('[data-pass]').onclick = () => { closeStats(); showView('home'); setTimeout(() => document.getElementById('avatar-item-stats')?.click(), 0); };
    sov.classList.add('open');
  }
  // ---------- Statistik anderer Spieler (Klick auf Name/Avatar) – vom Server ----------
  const pov = document.createElement('div');
  pov.className = 'st-ov st-ov-top';
  pov.innerHTML = '<div class="st-mm st-stats st-pstats" role="dialog" aria-modal="true"></div>';
  document.body.appendChild(pov);
  const closePlayer = () => pov.classList.remove('open');
  pov.addEventListener('click', e => { if(e.target === pov) closePlayer(); });
  const monthName = s => { const d = new Date(utc(s)); return isNaN(d) ? '–' : d.toLocaleDateString(EN ? 'en-GB' : 'de-DE', {month:'short', year:'numeric'}); };
  async function openPlayer(n){
    if(n === ME){ openStats(); return; }
    const box = pov.querySelector('.st-stats');
    box.innerHTML = `<div class="st-empty">${L('Lädt …', 'Loading …')}</div>`; pov.classList.add('open');
    const r = await api(`/api/st/player/${encodeURIComponent(n)}`);
    if(!r){ closePlayer(); return; }
    if(r.epic) EPIC[n] = r.epic;
    const p = {rank:r.rank, wins:r.wins, losses:r.losses, rate:r.rate, form:r.form, tot:r.matches, cur:r.streak, best:r.best, left:r.left, reliab:r.reliability,
      warns:r.warnings, split:['1v1', '2v2', '3v3'].map(m => r.split[m] || [0, 0]), since:monthName(r.since), tw:r.twitch ? {v:r.twitch.live ? r.twitch.viewers : 0, login:r.twitch.login} : null};
    box.innerHTML = `<button class="st-mm-x" data-x aria-label="Schließen">${I.x}</button>
      <div class="st-stats-head">${av(n, 'xl')}<div><div class="st-label" style="color:var(--st)">Spieler · Scrim Tokens</div><h3>${esc(n)}</h3>
        <small>${badge(p.rank, 14)} <span>${p.rank}</span> · <span>${de(p.wins)} Siege</span>${r.epic ? ` · ${epicTag(r.epic)}` : ''}</small></div></div>
      <div class="st-stats-hero"><div><span class="st-label">Siegquote</span><b class="st-mint">${p.rate} %</b></div>
        <div class="r"><span class="st-label">Letzte Matches</span><span class="st-form">${p.form.length ? '' : '–'}${p.form.map(f => `<i class="${f}" title="${f === 'w' ? 'Sieg' : 'Niederlage'}">${f === 'w' ? L('S', 'W') : L('N', 'L')}</i>`).join('')}</span></div></div>
      <div class="st-wl"><span class="w" style="width:${p.rate}%"></span><span class="l" style="width:${100 - p.rate}%"></span></div>
      <div class="st-wl-leg"><span><i class="w"></i><b>${deN(p.wins)}</b> Siege</span><span><b>${deN(p.losses)}</b> Niederlagen<i class="l"></i></span></div>
      <div class="st-stats-grid">
        <div><span class="st-label">Matches</span><b>${deN(p.tot)}</b></div>
        <div><span class="st-label">Aktuelle Serie</span><b>${p.cur}</b></div>
        <div><span class="st-label">Beste Serie</span><b>${p.best}</b></div>
        <div><span class="st-label">Verlassen</span><b class="${p.left ? 'st-goldc' : ''}">${p.left}</b></div>
        <div><span class="st-label">Zuverlässig</span><b>${L(String(p.reliab).replace('.', ',') + ' %', p.reliab + '%')}</b></div>
        <div><span class="st-label">Fair Play</span><b class="${p.warns ? 'st-redc' : 'st-mint'}">${p.warns ? p.warns + ' Verwarnung' + (p.warns > 1 ? 'en' : '') : 'sauber'}</b></div>
      </div>
      <div class="st-stats-modes">${['1v1', '2v2', '3v3'].map((m, i) => { const [w, l] = p.split[i]; return `<div><span class="st-tag">${m}</span><span class="st-bar sm"><i style="width:${w + l ? Math.round(w / (w + l) * 100) : 0}%"></i></span><span class="v">${WL(w, l)}</span></div>`; }).join('')}</div>
      <div class="st-pstats-foot"><span>Dabei seit ${p.since}</span>${p.tw ? `<a class="st-btn sec sm" href="${twUrl(p.tw.login)}" target="_blank" rel="noopener">${I.twitch}${p.tw.v ? `Live · ${p.tw.v} Zuschauer` : 'Twitch-Kanal'}</a>` : ''}</div>
      <p class="st-pstats-note">„Verlassen“ = Matches, die der Spieler ohne Ergebnis verlassen hat oder zu denen er nicht erschienen ist.</p>`;
    box.querySelector('[data-x]').onclick = closePlayer;
    pov.classList.add('open');
  }
  // ---------- Live-Match ansehen: Teams, Stand und Chat (nur lesen) ----------
  const wov = document.createElement('div');
  wov.className = 'st-ov';
  wov.innerHTML = '<div class="st-mm st-watch" role="dialog" aria-modal="true"></div>';
  document.body.appendChild(wov);
  const closeWatch = () => wov.classList.remove('open');
  wov.addEventListener('click', e => { if(e.target === wov) closeWatch(); });
  // Live-Match ansehen: gleiche Ansicht wie der eigene Match-Raum, nur zum Zuschauen
  let specT = null;
  async function openWatch(id, join){
    state.spectate = {id, room:null, join:!!join};
    openingWatch = true;
    try { if(!document.querySelector('#view-st-live.active')) showView('st-live'); else render('st-live', true); } finally { openingWatch = false; }
    window.scrollTo(0, 0);
    await refreshSpectate(true);
  }
  function closeSpectate(note){
    clearTimeout(specT); specT = null;
    if(!state.spectate) return;
    state.spectate = null;
    if(note) stNote(note);
    if(document.querySelector('#view-st-live.active')){ render('st-live'); window.scrollTo(0, 0); }
  }
  async function refreshSpectate(first){
    clearTimeout(specT);
    const sp = state.spectate; if(!sp) return;
    const r = await fetch(`/api/st/watch/${encodeURIComponent(sp.id)}${sp.join ? '?join=1' : ''}`).catch(() => null);
    if(state.spectate !== sp) return;
    const v = r && r.ok ? await r.json() : null;
    if(!v){ closeSpectate(L('Dieses Match ist nicht mehr live.', 'This match is no longer live.')); return; }
    if((v.status === 'done' || v.status === 'void') && !v.tournament){ closeSpectate(L('Das Match ist vorbei.', 'The match is over.')); return; }
    const sig = JSON.stringify([v.status, v.aVote, v.bVote, v.aAdded, v.bAdded, v.chat.length]);
    if(first || sig !== sp.sig){ sp.sig = sig; sp.room = toSpectate(v);
      if(document.querySelector('#view-st-live.active')){ const keep = window.scrollY; render('st-live', true); if(!first) window.scrollTo(0, keep); else setTimeout(jumpToRoom, 30); } }
    specT = setTimeout(() => { if(document.querySelector('#view-st-live.active') && state.spectate) refreshSpectate(); }, 3000);
  }
  document.addEventListener('click', e => {
    const cp = e.target.closest('[data-copy]');
    if(!cp) return;
    e.preventDefault(); e.stopPropagation();
    try { navigator.clipboard.writeText(cp.dataset.copy); } catch(x){}
    if(cp._t) return;
    const o = cp.innerHTML; cp.classList.add('done'); cp.innerHTML = I.check;
    stNote(L(`„${cp.dataset.copy}“ kopiert – in Fortnite als Freund hinzufügen`, `"${cp.dataset.copy}" copied – add them as a friend in Fortnite`));
    cp._t = setTimeout(() => { cp.innerHTML = o; cp.classList.remove('done'); cp._t = null; }, 1400);
  }, true);
  document.addEventListener('click', e => {
    if(!document.body.classList.contains('world-tokens')) return;
    if(e.target.closest('a, .st-copy, [data-m="copy"]')) return;
    const pl = e.target.closest('[data-st-player]');
    if(pl && !pl.closest('.st-qm-seat')){ e.preventDefault(); e.stopPropagation(); openPlayer(pl.dataset.stPlayer); return; }
    const w = e.target.closest('[data-st-watch]');
    if(w){ openWatch(w.dataset.stWatch); }
  });
  document.addEventListener('keydown', e => {
    if(e.key === 'Escape'){ closePlayer(); closeWatch(); }
    if((e.key === 'Enter' || e.key === ' ') && e.target.matches && e.target.matches('[data-st-watch]')){ e.preventDefault(); openWatch(e.target.dataset.stWatch); }
  });
  document.addEventListener('click', e => {
    if(state.world !== 'tokens') return;
    const st = e.target.closest('#avatar-item-stats'), tm = e.target.closest('#avatar-item-teams');
    if(!st && !tm) return;
    e.preventDefault(); e.stopPropagation();
    document.getElementById('avatar-dropdown')?.classList.remove('open');
    document.getElementById('avatar-trigger')?.setAttribute('aria-expanded', 'false');
    if(st) openStats(); else showView('st-teams');
  }, true);

  // Umschaltleiste rechts: echte Zahl offener ScrimPass-Runden
  (async () => {
    try {
      const d = await fetch('/api/matches').then(r => r.json());
      const n = (d.matches || []).filter(m => m.status === 'open' || m.status === 'live').length;
      const w = document.querySelector('[data-sp-open-wrap]');
      if(w && n){ w.querySelector('[data-sp-open]').textContent = n; w.querySelector('[data-sp-open]').nextSibling.textContent = n === 1 ? ' offene Runde' : ' offene Runden'; w.hidden = false; }
    } catch(e){}
  })();
  // ---------- Server: alles kommt vom Match-Server (/api/st/...) ----------
  const utc = s => s ? Date.parse(String(s).replace(' ', 'T') + (/[zZ+]/.test(String(s).slice(10)) ? '' : 'Z')) : 0;
  async function api(path, body, method){
    const opt = body === undefined && !method ? {} : {method:method || 'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body || {})};
    let r, j = {};
    try { r = await fetch(path, opt); j = await r.json().catch(() => ({})); } catch(e){ stNote(L('Keine Verbindung – bitte gleich nochmal.', 'No connection – please try again.')); return null; }
    if(!r.ok || j.error){ if(j.error) stNote(window.t ? window.t(j.error) : j.error); return null; }
    return j;
  }
  let MAPCODE = '7280-9361-9608', MAPNAME = 'Realistics';
  const HOW = {confirmed:'Bestätigt', loss_reported:'Bestätigt', auto:'Automatisch', support:'Support', not_accepted:'Nicht angenommen'};
  const PHASE_OF = {play:'play', report:'report', wait:'wait', support:'support'};
  function applyInfo(info){
    if(!info) return;
    state.online = info.online; state.inplay = info.inplay; state.launchAt = info.launchAt || null;
    MAPCODE = info.mapCode || MAPCODE; MAPNAME = info.mapName || MAPNAME;
    Object.assign(RULES, {pay:info.rules.pay, bonusPay:info.rules.bonusPay, bonusWins:info.rules.bonusWins, payoutAt:info.rules.payoutAt,
      voteMinutes:info.rules.voteMinutes, reportAfter:info.rules.reportAfter, firstTo:info.rules.firstTo});
    MODES.forEach(x => { x.q = info.queues[x.m] || 0; x.wait = 'EU'; });
    document.querySelectorAll('[data-st-online]').forEach(e => e.textContent = state.online);
    document.querySelectorAll('[data-st-inplay]').forEach(e => e.textContent = state.inplay);
  }
  // Server-Match -> Form, die die Match-Raum-Bausteine erwarten
  const uiKeep = {};
  function toRoom(sv){
    if(!sv) return null;
    const mine = sv.mySide || 'a', other = mine === 'a' ? 'b' : 'a', keep = uiKeep[sv.id] || (uiKeep[sv.id] = {});
    const pl = side => sv[side].map((p, i) => { if(p.epic) EPIC[p.sp] = p.epic; return {sp:p.sp, epic:p.epic, rank:p.rank, wins:p.wins, host:sv.hostSide === side && i === 0,
      tw:!!(p.twitch && p.twitch.live), twitch:p.twitch, me:p.me}; });
    const res = sv.status === 'done' ? (sv.winner === mine ? 'won' : 'lost') : sv.status === 'void' ? 'void' : null;
    const t = sv.ticket;
    return {
      id:sv.id, mode:sv.mode, status:sv.status, start:utc(sv.startedAt), unlockAt:utc(sv.unlockAt), deadline:utc(sv.voteDeadline),
      me:pl(mine), opp:pl(other), iAdded:sv[mine + 'Added'], theyAdded:sv[other + 'Added'], myVote:sv[mine + 'Vote'], oppVote:sv[other + 'Vote'], tour:sv.tournament || null, undoUntil:sv.myVoteUntil ? utc(sv.myVoteUntil) : 0, _u:(sv.undoSec && (RULES.undoSec = sv.undoSec)),
      ticket:t && (sv.status === 'support' || t.status === 'open') ? {no:t.no, reason:t.reason, at:hhmm(new Date(utc(t.at))), mine:t.replays.mine,
        theirs:t.replays.count - (t.replays.mine ? 1 : 0) > 0 ? '✓' : null} : null,
      result:res, how:HOW[sv.how] || (res === 'void' ? 'Annulliert' : ''), pay:sv.myPay || 0,
      chat:sv.chat.map(c => ({from:c.kind === 'clip' ? 'clip' : c.kind === 'sys' ? 'sys' : c.kind === 'support' ? 'sup' : c.mine ? 'me' : 'opp', name:c.name, text:c.text, t:hhmm(new Date(utc(c.at)))})),
      problemOpen:keep.problemOpen, rulesOpen:keep.rulesOpen, draft:keep.draft || '', _scrollRules:keep._scrollRules,
    };
  }
  function toSpectate(sv){
    const r = toRoom(Object.assign({}, sv, {mySide:'a'}));
    r.spectator = true;
    r.me.forEach(p => { p.me = false; });
    r.chat = sv.chat.map(c => ({from:c.kind === 'clip' ? 'clip' : c.kind === 'sys' ? 'sys' : c.kind === 'support' ? 'sup' : sv.b.some(p => p.sp === c.name) ? 'opp b' : 'opp', name:c.name, text:c.text, t:hhmm(new Date(utc(c.at)))}));
    r.admin = !!sv.admin;
    return r;
  }
  let lastSig = '', dismissed = null;
  function applyMe(me){
    state.loggedIn = !!me.loggedIn;
    if(!me.loggedIn){ ME = 'Gast'; state.match = null; return; }
    ME = me.name; state.epicOk = !!me.epic; state.epicName = me.epic || '';
    Object.assign(state, {wallet:me.wallet, earned:me.earned, today:me.today, bonusUsed:me.bonusUsed, wins:me.wins, losses:me.losses,
      streak:me.streak, best:me.best, rank:me.rank, split:me.split, queue:me.queue, banUntil:me.banUntil, rankWins:me.rankWins, rankResetAt:me.rankResetAt, isAdmin:!!me.isAdmin, inTour:!!me.inTournament, referrals:me.referrals || 0});
    const jm = /^#st-join-(SC-\d+)$/.exec(location.hash);
    if(jm && state.isAdmin && !(state.spectate && state.spectate.id === jm[1])){ history.replaceState(null, '', location.pathname + location.search); setTimeout(() => openWatch(jm[1], true), 50); }
    if(state.match && !state.match.result && me.lastMatch && !me.match) setTimeout(() => checkNudges(true), 2500);
    const sv = me.match || (me.lastMatch && me.lastMatch.id !== dismissed ? me.lastMatch : null);
    state.match = sv && sv.status !== 'accept' ? toRoom(sv) : null;
    state.pending = me.match && me.match.status === 'accept' ? me.match : null;
    updateBal(); navBadge();
  }
  async function sync(){
    const j = await fetch('/api/st/state').then(r => r.ok ? r.json() : null).catch(() => null);
    if(!j) return;
    applyInfo(j.info); applyMe(j.me);
    syncModal();
    const sig = JSON.stringify([state.match && [state.match.id, state.match.status, state.match.myVote, state.match.oppVote, state.match.iAdded, state.match.theyAdded,
      state.match.chat.length, state.match.ticket && [state.match.ticket.mine, state.match.ticket.theirs]], !!state.queue, state.wallet]);
    if(sig !== lastSig){ lastSig = sig; redraw(); }
  }
  // je nach Lage öfter oder seltener nachfragen
  let syncT = null;
  function schedule(){
    clearTimeout(syncT);
    // im Turnier (eingecheckt oder noch dabei): immer schnell abfragen -- für "Bereit" gibt es nur 1 Minute
    const busy = state.queue || state.pending || (state.match && !state.match.result) || state.inTour;
    syncT = setTimeout(async () => { if(document.body.classList.contains('world-tokens') || busy) await sync(); schedule(); },
      busy ? 2000 : document.body.classList.contains('world-tokens') ? 8000 : 30000);
  }

  // ---------- Matchsuche (Fenster) ----------
  const ov = document.createElement('div');
  ov.className = 'st-ov';
  ov.innerHTML = '<div class="st-mm" role="dialog" aria-modal="true"></div>';
  document.body.appendChild(ov);
  const mm = ov.querySelector('.st-mm');
  let mmView = null;  // 'search' | 'found' | null
  let timers = [];
  const clear = () => { timers.forEach(t => { clearInterval(t); clearTimeout(t); }); timers = []; };
  const closeMM = () => { ov.classList.remove('open'); clear(); mmView = null; };
  ov.addEventListener('click', e => { if(e.target === ov) hideMM(); });
  document.addEventListener('keydown', e => { if(e.key === 'Escape' && ov.classList.contains('open')) hideMM(); });
  // Fenster zu – die Suche läuft weiter (oben in der Leiste sichtbar)
  let mmHidden = false;
  const hideMM = () => { mmHidden = true; closeMM(); };
  const frame = (cls, body) => {
    mm.className = 'st-mm st-qm ' + cls;
    mm.innerHTML = `<button class="st-mm-x" data-x aria-label="Schließen">${I.x}</button>${body}`;
    mm.querySelectorAll('[data-x]').forEach(b => b.onclick = hideMM);
  };
  const title = mode => `<h2 class="st-qm-title" data-text="${mode} ${MAPNAME}">${mode} ${MAPNAME}</h2>`;
  const selTeam = mode => { const ts = TEAMS.filter(t => t.mode === mode); return ts[Math.min(state.pickTeam[mode] || 0, Math.max(0, ts.length - 1))]; };
  async function openMM(mode){
    if(needLogin()) return;
    if(prelaunchUI()){ stNote(L('Scrim Tokens startet am Samstag, 2. Januar um 15:00 Uhr.', 'Scrim Tokens starts Saturday 2 January at 15:00.')); showView('st-play'); return; }
    if(activeMatch()){ showView('st-match'); return; }
    if(!state.queue){
      const body = {mode};
      if(mode !== '1v1'){ const t = selTeam(mode); if(!t){ stNote(L(`Lege zuerst ein ${mode}-Team an.`, `Create a ${mode} team first.`)); showView('st-teams'); return; } body.teamId = t.id; }
      const j = await api('/api/st/queue', body);
      if(!j) return;
      applyMe(Object.assign({loggedIn:true}, j));
    }
    mmHidden = false; syncModal(true); schedule(); rerender();
  }
  function drawSearch(){
    const q = state.queue, mode = q.mode, team = q.members.length > 1;
    frame('search', `<span class="st-qm-pill"><i></i>Suche läuft</span>${title(mode)}
      <p class="st-qm-sub">Wir suchen einen Gegner auf deinem Niveau${team ? ' – du spielst mit deinem Team' : ''}.</p>
      <div class="st-radar">${I.search}</div>
      <div class="st-qm-wait"><b class="st-num" data-t>0:00</b><span>${(MODES.find(x => x.m === mode) || MODES[0]).q} ${L('in der Suche', 'searching')} · EU</span></div>
      <p class="st-qm-foot">${L('Du spielst nie zweimal hintereinander gegen denselben Gegner.', 'You never play the same opponent twice in a row.')}</p>
      <button class="st-qm-link" data-leave>Suche abbrechen</button>`);
    const since = utc(q.since);
    const upd = () => mm.querySelectorAll('[data-t]').forEach(e => e.textContent = mmss(Math.max(0, Math.floor((Date.now() - since) / 1000))));
    upd(); timers.push(setInterval(upd, 1000));
    // „Suche abbrechen“ und das ✕ oben beenden die Suche (Klick daneben schließt nur das Fenster)
    const leave = async () => { const j = await api('/api/st/queue/leave', {}); if(j) applyMe(Object.assign({loggedIn:true}, j)); closeMM(); rerender(); };
    mm.querySelector('[data-leave]').onclick = leave;
    mm.querySelectorAll('[data-x]').forEach(b => { b.onclick = leave; b.setAttribute('aria-label', L('Suche abbrechen', 'Cancel search')); b.title = L('Suche abbrechen', 'Cancel search'); });
  }
  function drawFound(pm){
    const SEGS = 30, mine = pm.mySide, other = mine === 'a' ? 'b' : 'a', team = pm.mode !== '1v1';
    const meOk = pm[mine].every(p => !p.me || p.accepted), oppOk = pm[other].every(p => p.accepted), dl = utc(pm.acceptDeadline);
    const seat = (who, ico, name, ok) => `<div class="st-qm-seat ${ok ? 'ready' : ''}" data-seat="${who}"><div class="ring">${ico}<span class="ok">${I.check}</span></div><b>${name}</b><span class="st" data-st>${ok ? 'Bereit' : who === 'me' ? 'Nicht bestätigt' : 'Wartet …'}</span></div>`;
    const tour = pm.tournament;
    frame('found', `<span class="st-qm-pill on"><i></i>${tour ? L(`Turnier · Runde ${tour.round}`, `Tournament · round ${tour.round}`) : 'Match gefunden'}</span>${title(pm.mode)}
      <p class="st-qm-sub">${tour ? L(`Drück innerhalb von <b data-t>${Math.max(0, Math.ceil((dl - Date.now()) / 1000))}</b> Sekunden auf „Bereit“ – sonst kommt dein Gegner kampflos weiter.`, `Press “Ready” within <b data-t>${Math.max(0, Math.ceil((dl - Date.now()) / 1000))}</b> seconds – otherwise your opponent advances by walkover.`)
        : `Bestätige innerhalb von <b data-t>${Math.max(0, Math.ceil((dl - Date.now()) / 1000))}</b> Sekunden · dein Gegner bleibt verborgen, bis ihr beide bereit seid.`}</p>
      <div class="st-qm-face">${seat('me', I[team ? 'users' : 'user'], team ? 'Dein Team' : 'Du', meOk)}
        <div class="st-qm-vs"><i data-l class="${meOk ? 'on' : ''}"></i><span>VS</span><i data-r class="${oppOk ? 'on' : ''}"></i></div>
        ${seat('opp', I.lock, 'Verborgen', oppOk)}</div>
      <button class="st-qm-accept" data-go ${meOk ? 'disabled' : ''}>${I.check}${meOk ? L('Bereit – warte auf Gegner …', 'Ready – waiting for opponent …') : tour ? L('Bereit', 'Ready') : 'Match annehmen'}</button>
      ${tour ? '' : `<button class="st-qm-link" data-decline>Ablehnen und Suche verlassen</button>`}
      <div class="st-qm-bar" data-bar>${Array.from({length:SEGS}, () => '<i></i>').join('')}</div>
      <div class="st-qm-foot">${tour ? esc(tour.title) : 'Wer nicht annimmt, kommt 2 Minuten nicht in die Suche.'}</div>`);
    const upd = () => { const left = Math.max(0, (dl - Date.now()) / 1000); mm.querySelectorAll('[data-t]').forEach(e => e.textContent = Math.ceil(left));
      mm.querySelectorAll('[data-bar] i').forEach((e, i) => e.classList.toggle('off', i >= Math.ceil(left / 60 * SEGS))); };
    foundMeOk = meOk; foundDeclined = false;
    // Minute abgelaufen: sofort nachfragen, damit das Match gleich abgebrochen wird (nicht erst beim nächsten Abfragen)
    let expired = false;
    const tick = () => { upd(); if(!expired && dl - Date.now() <= 0){ expired = true; setTimeout(() => sync(), 600); } };
    tick(); timers.push(setInterval(tick, 500));
    mm.querySelector('[data-go]').onclick = async e => { e.currentTarget.disabled = true; const j = await api(`/api/st/match/${pm.id}/accept`, {}); if(j){ applyMe(Object.assign({loggedIn:true}, j)); syncModal(true); } };
    // „Ablehnen“ und das ✕ oben lehnen das Match ab (2 Minuten Suchpause). Im Turnier schließt das ✕ nur das Fenster –
    // dort würde Ablehnen kampflos verlieren heißen.
    const decline = async () => { foundDeclined = true; await api(`/api/st/match/${pm.id}/decline`, {}); closeMM();
      stNote(L('Match abgelehnt – 2 Minuten Suchpause.', 'Match declined – 2-minute search break.')); await sync(); };
    const dec = mm.querySelector('[data-decline]'); if(dec) dec.onclick = decline;
    if(!tour) mm.querySelectorAll('[data-x]').forEach(b => { b.onclick = decline; b.setAttribute('aria-label', L('Match ablehnen', 'Decline match')); b.title = L('Match ablehnen', 'Decline match'); });
  }
  let foundSig = '', foundMeOk = false, foundDeclined = false;
  // ---------- Ton „Match gefunden“ (Web Audio, keine Datei): Marimba-Wirbel C–E–G–C, schnell und weich, mit rundem Hall
  // (Variante „3b schneller Wirbel“ aus design/sounds/varianten-marimba)
  let actx = null, foundSoundFor = null, actxIR = null;
  function audio(){
    try { actx = actx || new (window.AudioContext || window.webkitAudioContext)(); if(actx.state === 'suspended') actx.resume(); } catch(e){ actx = null; }
    return actx;
  }
  function hall(a){
    if(actxIR) return actxIR;
    const len = Math.floor(a.sampleRate * 1.1), ir = a.createBuffer(2, len, a.sampleRate);
    for(let c = 0; c < 2; c++){ const d = ir.getChannelData(c); let lp = 0;
      for(let i = 0; i < len; i++){ lp += ((Math.random() * 2 - 1) - lp) * 0.35; d[i] = lp * Math.exp(-i / (a.sampleRate * 0.15)); } }
    return (actxIR = ir);
  }
  function playFound(){
    const a = audio(); if(!a) return;
    const t0 = a.currentTime + 0.03, out = a.createGain(), dry = a.createGain(), wet = a.createGain(), conv = a.createConvolver();
    out.gain.value = 0.3; dry.gain.value = 0.78; wet.gain.value = 0.3;
    conv.buffer = hall(a);
    out.connect(dry); dry.connect(a.destination); out.connect(conv); conv.connect(wet); wet.connect(a.destination);
    [523.25, 659.25, 783.99, 1046.5].forEach((f, i) => {
      const st = t0 + i * 0.055, last = i === 3, decay = last ? 0.4 : 0.22;
      // Grundton + kurzer, heller "Holz"-Anschlag (4. Teilton, klingt schnell ab)
      [[1, 0.5, decay], [4, 0.125, 1 / 30]].forEach(([mul, vol, tau]) => {
        const o = a.createOscillator(), g = a.createGain();
        o.type = 'sine'; o.frequency.value = f * mul;
        g.gain.setValueAtTime(0, st); g.gain.linearRampToValueAtTime(vol, st + 0.004); g.gain.setTargetAtTime(0, st + 0.004, tau);
        g.gain.setTargetAtTime(0, st + 0.55, 0.11);                     // weich ausblenden, kein Knacken
        o.connect(g); g.connect(out); o.start(st); o.stop(st + 1.1);
      });
    });
  }
  window.stPlayFound = playFound;
  document.addEventListener('click', e => {
    const b = e.target.closest('[data-st-rankinfo]'); if(!b) return;
    e.preventDefault(); state.rankFocus = b.dataset.stRankinfo; showView('st-ranks');
    // Standardansicht zeigt die Leiste schon -- nur scrollen, falls der Rang (z. B. auf dem Handy) nicht im Bild ist
    setTimeout(() => { const r = document.querySelector(`#view-st-ranks [data-rung="${state.rankFocus}"]`); if(!r) return;
      const b = r.getBoundingClientRect(); if(b.top < 0 || b.bottom > window.innerHeight) r.scrollIntoView({block:'center', behavior:'smooth'}); }, 350);
    setTimeout(() => { state.rankFocus = null; document.querySelectorAll('.st-rung.focus').forEach(x => x.classList.remove('focus')); }, 4000);
  });                 // zum Ausprobieren in der Konsole
  // erster Klick auf der Seite schaltet den Ton frei (Browser erlauben Audio erst nach einer Nutzeraktion)
  document.addEventListener('pointerdown', () => audio(), {once:true, capture:true});
  function syncModal(force){
    if(state.pending){
      const pm = state.pending, sig = JSON.stringify([pm.id, pm.a.map(p => p.accepted), pm.b.map(p => p.accepted)]);
      if(foundSoundFor !== pm.id){ foundSoundFor = pm.id; playFound(); }      // einmal pro gefundenem Match
      if(mmView !== 'found' || sig !== foundSig || force){ clear(); foundSig = sig; mmView = 'found'; ov.classList.add('open'); drawFound(pm); }
      return;
    }
    if(mmView === 'found'){
      // angenommen -> Match läuft: direkt in den Match-Raum; nicht angenommen -> zurück in die Suche (oder zu)
      if(state.match && !state.match.result){
        const o = state.match.opp[0], s = mm.querySelector('[data-seat="opp"]');
        if(s){ s.classList.add('reveal', 'ready'); s.querySelector('.ring').innerHTML = av(o.sp, 'xl') + `<span class="ok">${I.check}</span>`; s.querySelector('b').textContent = state.match.opp.map(p => p.sp).join(' · '); }
        const b = mm.querySelector('[data-go]'); if(b) b.innerHTML = `${I.swords}Match startet …`;
        clear(); timers.push(setTimeout(() => { closeMM(); showView('st-match'); }, 1100)); mmView = 'starting';
        return;
      }
      clear(); mmView = null;
      if(foundDeclined){ foundDeclined = false; }                                  // selbst abgelehnt: Hinweis kam schon
      else if(!foundMeOk){ closeMM(); stNote(L('Nicht rechtzeitig angenommen – das Match ist abgelehnt. 2 Minuten Suchpause.', "Not accepted in time – the match was declined. 2-minute search break.")); }
      else if(state.queue) stNote(L('Dein Gegner hat nicht angenommen – du bist wieder in der Suche.', "Your opponent didn't accept – you're back in the search."));
      else { closeMM(); stNote(L('Das Match wurde nicht von allen angenommen.', 'Not everyone accepted the match.')); }
    }
    if(state.queue && !mmHidden && mmView !== 'search' && mmView !== 'starting'){ clear(); mmView = 'search'; ov.classList.add('open'); drawSearch(); }
    if(!state.queue && mmView === 'search') closeMM();
  }

  // ---------- Match-Raum ----------
  const liveActive = () => !!document.querySelector('#view-st-match.active');
  let seenChat = 0;
  function refreshChat(){
    const el = document.querySelector('[data-chat]');
    if(el && state.match){ el.innerHTML = state.match.chat.map(msgHTML).join(''); el.scrollTop = el.scrollHeight; }
    const n = document.querySelector('[data-chat-n]'); if(n && state.match) n.textContent = msgCount(state.match);
  }
  function redraw(){
    navBadge();
    // Live-Liste zeigt oben den Hinweis „Du hast ein laufendes Match“ – mit aktualisieren
    if(document.querySelector('#view-st-live.active') && !state.spectate){ const keep = window.scrollY; render('st-live', true); window.scrollTo(0, keep); }
    if(!liveActive()) return;
    const inp = document.querySelector('[data-chat-in]'), focus = inp && document.activeElement === inp, val = inp ? inp.value : '';
    if(state.match && inp) (uiKeep[state.match.id] = uiKeep[state.match.id] || {}).draft = val;
    if(state.match) state.match.draft = val;
    render('st-match');
    const c = document.querySelector('[data-chat]'); if(c) c.scrollTop = c.scrollHeight;
    if(focus){ const n = document.querySelector('[data-chat-in]'); if(n){ n.focus(); n.setSelectionRange(n.value.length, n.value.length); } }
  }
  // ---------- Turnier-Leiste unter der Kopfzeile: immer da, solange du in einem Turnier angemeldet bist -- auf jeder Seite,
  // in beiden Bereichen. Rechts immer ein Knopf zu deinem Match bzw. Turnier. Dazu der Menüpunkt "Mein Turnier" unter Turniere.
  let tbarSig = '';
  function myTour(){
    return (state.tours || []).find(x => x.me && (x.status === 'running' ? x.me.status === 'in'
      : x.status === 'signup' && !['left', 'no_checkin'].includes(x.me.status)));
  }
  function tourGo(){                 // wohin "Mein Match" gerade führt
    if(state.pending && state.pending.tournament) return 'ready';
    if(state.match && state.match.tour && !state.match.result) return 'match';
    return 'tour';
  }
  function tourBar(){
    const tb = document.querySelector('.main > .topbar'); if(!tb) return;
    let bar = document.getElementById('st-tourbar');
    const now = Date.now(), pm = state.pending, m = state.match, t = myTour();
    let html = '', kind = '';
    const btn = (k, label, ghost, icon) => `<button class="st-btn sm ${ghost ? 'ghost' : ''}" data-tbar="${k}" ${t ? `data-tid="${t.id}"` : ''}>${icon || ''}${label}</button>`;
    if(pm && pm.tournament){
      kind = 'alert';
      html = `<b>🏆 ${L(`Dein Turnier-Match ist da (Runde ${pm.tournament.round})`, `Your tournament match is ready (round ${pm.tournament.round})`)}</b><span>${L('Drück jetzt auf „Bereit“ – du hast 1 Minute.', 'Press “Ready” now – you have 1 minute.')}</span>${btn('ready', L('Bereit', 'Ready'), false, I.check)}`;
    } else if(m && m.tour && !m.result){
      kind = 'live';
      const opp = (m.opp || []).map(p => p.sp).filter(Boolean).join(' · ');
      html = `<b><i class="dot"></i>${L(`Turnier · Runde ${m.tour.round} läuft`, `Tournament · round ${m.tour.round} live`)}</b><span>${opp ? L(`Du gegen ${esc(opp)} · Map-Code <em class="st-num">${esc(MAPCODE)}</em>`, `You vs ${esc(opp)} · map code <em class="st-num">${esc(MAPCODE)}</em>`) : ''}</span>${btn('match', L('Mein Match', 'My match'), false, I.swords)}`;
    } else if(t && t.status === 'running'){
      kind = 'wait';
      html = `<b>🏆 ${L('Du bist weiter!', "You're through!")}</b><span>${L(`${esc(t.title)} · deine nächste Runde wird ausgelost, sobald alle Matches fertig sind – bleib online.`, `${esc(t.title)} · your next round is drawn once all matches are done – stay online.`)}</span>${btn('tour', L('Mein Turnier', 'My tournament'), true)}`;
    } else if(t){
      const start = utc(t.startsAt), ci = utc(t.checkinOpensAt), today = new Date(start).toDateString() === new Date().toDateString();
      const when = today ? L(`heute um ${tClock(t.startsAt)} Uhr`, `today at ${tClock(t.startsAt)}`) : `${tDate(t.startsAt)} · ${tClock(t.startsAt)}`;
      const code = `${L('Map-Code', 'Map code')} <em class="st-num">${esc(t.mapCode || MAPCODE)}</em>`;
      if(!t.me.checkedIn && now >= ci){
        kind = 'alert';
        html = `<b>✅ ${L('Check-in offen', 'Check-in open')}: ${esc(t.title)}</b><span>${L(`Start ${when} – ohne Check-in spielst du nicht mit.`, `Starts ${when} – no check-in, no play.`)}</span>${btn('checkin', L('Jetzt einchecken', 'Check in now'), false, I.check)}`;
      } else if(!t.me.checkedIn){
        kind = 'soon';
        html = `<b>🏆 ${L('Du bist angemeldet', "You're signed up")}: ${esc(t.title)}</b><span>${L(`Start ${when} · Check-in ab ${tClock(t.checkinOpensAt)} Uhr · ${code}`, `Starts ${when} · check-in from ${tClock(t.checkinOpensAt)} · ${code}`)}</span>${btn('tour', L('Mein Turnier', 'My tournament'), true)}`;
      } else {
        kind = 'soon';
        const o = t.drawn && state.tour && state.tour.id === t.id ? drawOpp(state.tour) : undefined;
        html = `<b>🏆 ${L(`${esc(t.title)} · Start ${when}`, `${esc(t.title)} · starts ${when}`)}</b><span>${t.drawn
            ? (o ? L(`Ausgelost: du spielst gegen ${esc(o.name)}`, `Drawn: you play ${esc(o.name)}`) : o === null ? L('Ausgelost: Freilos in Runde 1', 'Drawn: bye in round 1') : L('Die Paarungen sind ausgelost', 'Pairings are drawn'))
            : L(`Eingecheckt ✓ · Auslosung um ${tClock(t.drawAt)} Uhr`, `Checked in ✓ · draw at ${tClock(t.drawAt)}`)} · ${code} · ${L('bleib online', 'stay online')}</span>${btn('tour', L('Mein Turnier', 'My tournament'), true)}`;
      }
    }
    // Menüpunkt "Mein Turnier" / "Mein Match" unter Turniere
    const go = tourGo(), navOn = !!(t || go !== 'tour');
    document.querySelectorAll('[data-st-mytour]').forEach(n => { n.hidden = !navOn; n.dataset.tid = t ? t.id : ''; });
    document.querySelectorAll('[data-st-mytour-l]').forEach(n => { n.textContent = go === 'tour' ? L('Mein Turnier', 'My tournament') : L('Mein Match', 'My match'); });
    document.querySelectorAll('[data-st-mytour-nb]').forEach(n => { n.hidden = go === 'tour'; });
    const sig = kind + html;
    if(sig === tbarSig && (!!bar === !!html)) return;
    tbarSig = sig;
    if(!html){ if(bar){ bar.remove(); setTopVar(); } return; }
    if(!bar){ bar = document.createElement('div'); bar.id = 'st-tourbar'; tb.after(bar); }
    bar.style.top = ((parseFloat(getComputedStyle(tb).top) || 0) + tb.offsetHeight) + 'px';          // klebt direkt unter der (ebenfalls klebenden) Kopfzeile
    bar.className = 'st-tourbar k-' + kind;
    bar.innerHTML = `<div class="st-tourbar-in">${html}</div>`;
    setTopVar();
  }
  function openMyTour(tid, focusMine){
    if(tid) state.tourId = +tid;
    showView('st-tourney');
    loadTours().then(() => {
      if(!document.querySelector('#view-st-tourney.active')) return;
      if(focusMine){ state.tourTab = 'ov'; render('st-tourney', true); const b = document.querySelector('#view-st-tourney .st-mytour'); if(b) b.scrollIntoView({block:'center'}); }
      else render('st-tourney', true);
    });
  }
  document.addEventListener('click', async e => {
    const b = e.target.closest('[data-tbar], [data-st-mytour]'); if(!b) return;
    e.preventDefault();
    const k = b.dataset.tbar || tourGo();
    if(k === 'ready'){ mmHidden = false; syncModal(true); }
    else if(k === 'match') showView('st-match');
    else if(k === 'checkin'){
      const j = await api(`/api/st/tournaments/${b.dataset.tid}/checkin`, {});
      if(j){ stNote(L('✅ Eingecheckt – bleib online', '✅ Checked in – stay online')); await loadTours(); }
    }
    else openMyTour(b.dataset.tid, true);
  });
  setInterval(tourBar, 15000);       // Zeiten (z. B. „startet bald“) auch ohne neue Daten aktuell halten
  function navBadge(){
    tourBar();
    const a = activeMatch();
    document.querySelectorAll('[data-st-mynav]').forEach(n => { n.hidden = !state.match; });
    document.querySelectorAll('[data-st-mynb]').forEach(n => { n.hidden = !a; });
    const b = document.querySelector('.world-nav[data-world-nav="tokens"] [data-view="st-live"] .st-nb');
    if(!b) return;
    b.textContent = state.queue && !a ? L('Suche', 'Search') : state.inplay;
    b.classList.toggle('mine', !!(state.queue && !a));
  }
  async function act(action, body){
    const m = state.match; if(!m) return;
    const j = await api(`/api/st/match/${m.id}/${action}`, body || {});
    if(j){ applyMe(Object.assign({loggedIn:true}, j)); lastSig = ''; redraw(); }
  }
  const REASON_KEY = Object.fromEntries(REASONS.map(([k, t]) => [t, k]));
  function roomAct(a, v, btn){
    const m = state.match; if(!m) return;
    const keep = uiKeep[m.id] = uiKeep[m.id] || {};
    switch(a){
      case 'copy':
        try { navigator.clipboard.writeText(v); } catch(e){}
        btn.classList.add('done'); const old = btn.innerHTML; btn.innerHTML = I.check + (btn.classList.contains('st-copy') ? '' : 'Kopiert');
        setTimeout(() => { btn.innerHTML = old; btn.classList.remove('done'); }, 1400); return;
      case 'added': act('added'); return;
      case 'win': act('report', {result:'win'}); return;
      case 'loss': act('report', {result:'loss'}); return;
      case 'undo': act('undo'); return;
      case 'problem': keep.problemOpen = !keep.problemOpen; m.problemOpen = keep.problemOpen; break;
      case 'rules': keep.rulesOpen = true; keep._scrollRules = true; m.rulesOpen = true; m._scrollRules = true; break;
      case 'reason': keep.problemOpen = false; act('problem', {reason:REASON_KEY[v] || 'other'}); return;
      case 'say': act('chat', {text:v}); return;
      case 'close': dismissed = m.id; state.match = null; break;
      case 'next': { const md = m.mode; dismissed = m.id; state.match = null; redraw(); openMM(md); return; }
    }
    lastSig = ''; redraw();
  }
  // Videoclip hochladen (Beweis) -- für Spieler im eigenen Match und für den Support
  function bindClip(root, getId, after){
    root.querySelectorAll('[data-clip-file]').forEach(inp => inp.addEventListener('change', async () => {
      const id = getId(), fl = inp.files && inp.files[0]; if(!id || !fl) return;
      if(fl.size > 300 * 1048576){ stNote(L('Das Video ist zu groß (max. 300 MB) – kürz es bitte.', 'The video is too big (max 300 MB) – please trim it.')); return; }
      const fd = new FormData(); fd.append('file', fl);
      stNote(L('🎬 Video wird hochgeladen …', '🎬 Uploading video …'));
      const r = await fetch(`/api/st/match/${encodeURIComponent(id)}/clip`, {method:'POST', body:fd}).catch(() => null);
      const j = r ? await r.json().catch(() => ({})) : {};
      if(!r || !r.ok){ stNote(j.error || L('Upload hat nicht geklappt.', 'Upload failed.')); return; }
      stNote(L('✅ Video ist im Chat – der Support sieht es.', '✅ Video is in the chat – support can see it.'));
      if(j.match !== undefined) applyMe(Object.assign({loggedIn:true}, j));
      lastSig = ''; after && after();
    }));
  }
  function bindSpectate(root){
    root.querySelectorAll('[data-spec-back]').forEach(b => b.onclick = () => { const back = state.watchFrom; closeSpectate(); if(back){ state.watchFrom = null; showView(back); } });
    root.querySelectorAll('[data-m]').forEach(b => b.addEventListener('click', e => {
      e.preventDefault(); const sp = state.spectate; if(!sp || !sp.room) return;
      if(b.dataset.m === 'copy'){ try { navigator.clipboard.writeText(b.dataset.v); } catch(x){} const o = b.innerHTML; b.innerHTML = I.check + 'Kopiert'; setTimeout(() => b.innerHTML = o, 1400); }
      if(b.dataset.m === 'rules'){ sp.room.rulesOpen = true; render('st-live', true); root.querySelector('.st-rulesbox')?.scrollIntoView({behavior:'smooth', block:'center'}); }
    }));
    const rb = root.querySelector('.st-rulesbox'); if(rb) rb.addEventListener('toggle', () => { if(state.spectate && state.spectate.room) state.spectate.room.rulesOpen = rb.open; });
    const af = root.querySelector('[data-admin-chat]');
    if(af) af.addEventListener('submit', async e => { e.preventDefault(); const inp = af.querySelector('input'), v = inp.value.trim(), sp = state.spectate; if(!v || !sp) return;
      inp.value = ''; if(await api(`/api/st/admin/match/${encodeURIComponent(sp.id)}/chat`, {text:v})) refreshSpectate(); });
    root.querySelectorAll('[data-adm-dec]').forEach(b => b.onclick = async () => { const sp = state.spectate; if(!sp) return;
      const w = b.dataset.admDec, names = sp.room ? {a:sp.room.me.map(p => p.sp).join(' · '), b:sp.room.opp.map(p => p.sp).join(' · ')} : {};
      if(!confirm(w === 'void' ? L('Match annullieren?', 'Void this match?') : L(`Sieg an ${names[w]} geben?`, `Give the win to ${names[w]}?`))) return;
      const note = prompt(L('Kurze Begründung für die Spieler (optional):', 'Short note for the players (optional):')) || '';
      if(await api(`/api/st/admin/match/${encodeURIComponent(sp.id)}/decide`, {winner:w, note})){ stNote(L('✅ Entschieden', '✅ Decided')); closeSpectate(); } });
    bindClip(root, () => state.spectate && state.spectate.id, () => refreshSpectate());
    const c = root.querySelector('[data-chat]'); if(c) c.scrollTop = c.scrollHeight;
    const fab = root.querySelector('[data-chat-fab]'), box = root.querySelector('.st-chat2');
    if(fab && box){ fab.onclick = () => box.scrollIntoView({behavior:'smooth', block:'end'});
      if(window.IntersectionObserver) new IntersectionObserver(es => fab.classList.toggle('away', es.some(x => x.isIntersecting))).observe(box); }
  }
  function bindRoom(root){
    root.querySelectorAll('[data-m]').forEach(b => b.addEventListener('click', e => { e.preventDefault(); roomAct(b.dataset.m, b.dataset.v, b); }));
    const f = root.querySelector('[data-chat-form]');
    if(f){
      const inp = f.querySelector('[data-chat-in]');
      inp.addEventListener('input', () => { if(state.match) (uiKeep[state.match.id] = uiKeep[state.match.id] || {}).draft = inp.value; });
      f.addEventListener('submit', async e => { e.preventDefault(); const v = inp.value.trim(); if(!v || !state.match) return; inp.value = ''; uiKeep[state.match.id].draft = ''; await act('chat', {text:v}); });
    }
    bindClip(root, () => state.match && state.match.id, () => sync());
    const file = root.querySelector('[data-m-file]');
    if(file) file.addEventListener('change', async () => {
      const m = state.match, fl = file.files && file.files[0]; if(!m || !fl) return;
      const fd = new FormData(); fd.append('file', fl);
      stNote(L('Replay wird hochgeladen …', 'Uploading replay …'));
      const r = await fetch(`/api/st/match/${m.id}/replay`, {method:'POST', body:fd}).catch(() => null);
      const j = r ? await r.json().catch(() => ({})) : {};
      if(!r || !r.ok){ stNote(j.error || L('Upload hat nicht geklappt.', 'Upload failed.')); return; }
      applyMe(Object.assign({loggedIn:true}, j)); lastSig = ''; redraw();
    });
    const c = root.querySelector('[data-chat]'); if(c) c.scrollTop = c.scrollHeight;
    const fab = root.querySelector('[data-chat-fab]'), chatBox = root.querySelector('.st-chat2');
    if(fab && chatBox){
      fab.onclick = () => { chatBox.scrollIntoView({behavior:'smooth', block:'end'}); seenChat = state.match ? state.match.chat.length : 0; };
      const unread = state.match ? state.match.chat.filter(x => x.from !== 'me').length - seenChat : 0, u = fab.querySelector('[data-chat-unread]');
      if(u){ u.hidden = !(unread > 0 && seenChat > 0); u.textContent = unread; }
      if(window.IntersectionObserver){ new IntersectionObserver(es => { const vis = es.some(e => e.isIntersecting); fab.classList.toggle('away', vis);
        if(vis && state.match){ seenChat = state.match.chat.filter(x => x.from !== 'me').length; if(u) u.hidden = true; } }).observe(chatBox); }
    }
    const rb = root.querySelector('.st-rulesbox'); if(rb) rb.addEventListener('toggle', () => { if(state.match) (uiKeep[state.match.id] = uiKeep[state.match.id] || {}).rulesOpen = rb.open; });
    if(state.match && state.match._scrollRules){ uiKeep[state.match.id]._scrollRules = false; rb && rb.scrollIntoView({behavior:'smooth', block:'center'}); }
  }
  // Uhren im Match-Raum laufen lassen (die Fristen löst der Server auf)
  let phSeen = null;
  function roomTick(){
    const m = state.match; if(!m || m.result) return;
    const now = Date.now(), ph = mPhase(m);
    if(phSeen && phSeen !== ph){ phSeen = ph; lastSig = ''; redraw(); return; }
    phSeen = ph;
    if((ph === 'wait' || ph === 'confirm') && m.deadline && now > m.deadline + 1500) sync();
    if(ph === 'settling' && now > m.undoUntil + 1200 && !roomTick.busy){ roomTick.busy = true; sync().finally(() => roomTick.busy = false); }
    if(m.undoUntil){ const sec = Math.max(0, Math.ceil((m.undoUntil - now) / 1000));
      document.querySelectorAll('[data-clock="undo"]').forEach(e => e.textContent = sec);
      document.querySelectorAll('[data-clock="undo-s"]').forEach(e => e.textContent = L(`${sec} ${sec === 1 ? 'Sekunde' : 'Sekunden'}`, `${sec} ${sec === 1 ? 'second' : 'seconds'}`));
      document.querySelectorAll('[data-ring-undo]').forEach(e => e.style.setProperty('--p', (1 - sec / RULES.undoSec) * 100)); }
    document.querySelectorAll('[data-clock="unlock"]').forEach(e => e.textContent = left(m.unlockAt - now));
    document.querySelectorAll('[data-clock="deadline"]').forEach(e => e.textContent = left(m.deadline - now));
    document.querySelectorAll('[data-clockbar]').forEach(e => e.style.width = Math.min(100, (now - m.start) / (m.unlockAt - m.start) * 100) + '%');
    document.querySelectorAll('[data-ring]').forEach(e => e.style.setProperty('--p', (1 - (m.deadline - now) / voteMs(m)) * 100));
  }

  // ---------- Hinweise zum Wegdrücken (wie bei ScrimPass): knapp vor dem nächsten Rang, Aufgaben, Saison, Auszahlen … ----------
  const nud = document.createElement('div');
  nud.className = 'st-nudge'; nud.setAttribute('role', 'status'); nud.hidden = true;
  document.body.appendChild(nud);
  const NUDGE_PAUSE = {invite:6, task:2, rank:12, rankup:999, season:8, streak:6, payout:24, twitch:72, start:24};   // Stunden bis zum nächsten Mal
  const nudgeStore = () => { try { return JSON.parse(localStorage.getItem('st_nudges') || '{}'); } catch(e){ return {}; } };
  const nudgePaused = k => (nudgeStore()[k] || 0) > Date.now();
  function pauseNudge(n, hours){
    const st = nudgeStore(); st[n.key] = Date.now() + (hours != null ? hours : NUDGE_PAUSE[n.kind] || 12) * 36e5;
    Object.keys(st).forEach(k => { if(st[k] < Date.now()) delete st[k]; });
    try { localStorage.setItem('st_nudges', JSON.stringify(st)); } catch(e){}
  }
  let nudgeShown = null, nudgeLast = 0, nudgeT = null;
  const busyScreen = () => !!document.querySelector('.modal-overlay.open, .st-ov.open') || (state.match && !state.match.result && document.querySelector('#view-st-match.active'));
  function hideNudge(store){
    if(!nudgeShown) return;
    if(store) pauseNudge(nudgeShown);
    nud.classList.remove('in'); const n = nudgeShown; nudgeShown = null;
    setTimeout(() => { if(!nudgeShown) nud.hidden = true; }, 300);
    clearTimeout(nudgeT);
    return n;
  }
  function showNudge(n){
    nudgeShown = n; nudgeLast = Date.now();
    nud.className = 'st-nudge k-' + n.kind;
    nud.innerHTML = `<span class="st-nudge-ic">${I[n.icon] || I.zap}</span><div class="st-nudge-tx"><b>${esc(n.title)}</b><small>${esc(n.text)}</small>
        ${n.cta ? `<button class="st-btn sm" data-nudge-go>${esc(n.cta)} ${I.arrow}</button>` : ''}</div>
      <button class="st-nudge-x" data-nudge-x aria-label="Schließen">${I.x}</button>`;
    nud.hidden = false; requestAnimationFrame(() => nud.classList.add('in'));
    nud.querySelector('[data-nudge-x]').onclick = () => hideNudge(true);
    const go = nud.querySelector('[data-nudge-go]');
    if(go) go.onclick = () => { const x = hideNudge(true); if(x && x.go) showView(x.go); };
    // ohne Klick nach 25 s wieder weg – dann erst in einer halben Stunde wieder
    nudgeT = setTimeout(() => { if(nudgeShown === n){ pauseNudge(n, 0.5); hideNudge(false); } }, 25000);
  }
  async function checkNudges(force){
    if(!state.loggedIn || !document.body.classList.contains('world-tokens') || document.hidden || nudgeShown || busyScreen()) return;
    if(!force && Date.now() - nudgeLast < 180000) return;           // höchstens alle 3 Minuten ein Hinweis
    // neuer Rang? (einmal feiern)
    try {
      const was = localStorage.getItem('st_rank'), now = state.rank;
      if(was && RANKS.findIndex(r => r.k === now) > RANKS.findIndex(r => r.k === was)){
        localStorage.setItem('st_rank', now);
        showNudge({key:'rankup:' + now, kind:'rankup', icon:'trophy', title:`🏅 Neuer Rang: ${now}`, text:`${state.rankWins} Siege in dieser Rang-Runde – die Rang-Belohnung ist schon auf deinem Token-Konto.`, cta:'Ränge', go:'st-ranks'});
        return;
      }
      if(now) localStorage.setItem('st_rank', now);
    } catch(e){}
    const j = await fetch('/api/st/nudges').then(r => r.ok ? r.json() : null).catch(() => null);
    if(!j || nudgeShown || busyScreen()) return;
    const here = (document.querySelector('.st-view.active') || {}).id;
    const n = j.nudges.find(x => !nudgePaused(x.key) && 'view-' + x.go !== here);
    if(n) showNudge(n);
  }
  setTimeout(() => checkNudges(true), 6000);
  setInterval(() => checkNudges(false), 45000);

  // Uhren und Saison-Countdown bewegen
  setInterval(() => {
    roomTick();
    document.querySelectorAll('[data-st-count]').forEach(e => { const n = document.createElement('div'); n.innerHTML = countdown(e.classList.contains('fill')); e.replaceWith(n.firstChild); });
  }, 1000);
  sync().then(() => { schedule(); if(state.loggedIn) loadTasks(); });

  // Beim Laden: zuletzt genutzte Welt
  let saved = 'pass';
  try { saved = localStorage.getItem('sp_world') || 'pass'; } catch(e){}
  if(location.hash === '#tokens') showView('st-home');
  else if(saved === 'tokens' && !location.hash) showView('st-home');
})();
