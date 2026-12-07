// Cloudflare Worker (service-worker syntax): reverse proxy for XIVIVERITY.
// Also slows polling in the served HTML so the free Workers plan
// (100k requests/day) is not exceeded.
const ORIGIN = 'https://xiviverity.apps.bot-hosting.cloud';
const ORIGIN_HOST = 'xiviverity.apps.bot-hosting.cloud';

const REPLACEMENTS = [
  ['setInterval(tick, 320)', 'setInterval(tick, 1500)'],
  ['setInterval(pollAllUsers, 1000)', 'setInterval(pollAllUsers, 10000)'],
  ['setInterval(pollFriends, 1000)', 'setInterval(pollFriends, 10000)'],
  ['setInterval(fetchGroups, 2000)', 'setInterval(fetchGroups, 15000)'],
  ['setInterval(pollGroupState, 120)', 'setInterval(pollGroupState, 1000)'],
  ['setInterval(pollSignals, 120)', 'setInterval(pollSignals, 1000)'],
];

addEventListener('fetch', event => {
  event.respondWith(handle(event.request));
});

async function handle(request) {
  const url = new URL(request.url);
  const target = ORIGIN + url.pathname + url.search;
  const headers = new Headers(request.headers);
  headers.set('Host', ORIGIN_HOST);
  ['cf-connecting-ip', 'cf-ipcountry', 'cf-ray', 'cf-visitor'].forEach(h => headers.delete(h));

  const init = { method: request.method, headers, redirect: 'manual' };
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    init.body = request.body;
    init.duplex = 'half';
  }
  const upstream = await fetch(target, init);
  const ct = upstream.headers.get('content-type') || '';

  if (ct.includes('text/html') && upstream.status === 200) {
    let body = await upstream.text();
    for (const [from, to] of REPLACEMENTS) body = body.split(from).join(to);
    const outHeaders = new Headers(upstream.headers);
    outHeaders.delete('content-length');
    return new Response(body, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: outHeaders,
    });
  }

  return new Response(upstream.body, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: upstream.headers,
  });
}
