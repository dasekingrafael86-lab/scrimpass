// ScrimPass Service Worker -- macht nur eines: Ist der Server gerade nicht erreichbar
// (Update/Neustart, Render "Bad Gateway"), zeigt ein frischer Seitenaufruf statt der
// Fehlerseite die Karte "Kurze Wartung", die sich nach dem Update selbst neu lädt.
// Alle anderen Anfragen laufen unverändert direkt zum Server.
const CACHE = 'sp-maint-v2';
const PAGE = '/wartung';
const DOWN = new Set([502, 503, 504, 520, 521, 522, 523, 524, 530]);

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.add(new Request(PAGE, {cache: 'reload'}))));
  self.skipWaiting();
});

self.addEventListener('activate', e => {
  e.waitUntil((async () => {
    for(const k of await caches.keys()) if(k !== CACHE) await caches.delete(k);
    // KEIN Navigation-Preload: damit schickt Chrome jeden Seitenaufruf doppelt an den Server --
    // beim Login (Discord/Google) wurde so der einmalige Code zweimal eingelöst und die
    // Anmeldung schlug fehl. Bei bestehenden Installationen wieder ausschalten.
    if(self.registration.navigationPreload) await self.registration.navigationPreload.disable();
    await self.clients.claim();
  })());
});

async function maintenancePage(){
  const hit = await (await caches.open(CACHE)).match(PAGE);
  if(!hit) return null;
  return new Response(await hit.blob(), {status: 503, headers: {'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store'}});
}

self.addEventListener('fetch', e => {
  const req = e.request;
  if(req.mode !== 'navigate' || req.method !== 'GET') return;
  const url = new URL(req.url);
  if(url.origin !== self.location.origin || /^\/(auth|webhook|client|api)\//.test(url.pathname)) return;
  e.respondWith((async () => {
    try {
      const res = await fetch(req);
      if(!DOWN.has(res.status)) return res;
      return (await maintenancePage()) || res;
    } catch(err){
      if(self.navigator && self.navigator.onLine === false) throw err;   // Gerät offline: keine "Wartung"
      const page = await maintenancePage();
      if(page) return page;
      throw err;
    }
  })());
});
