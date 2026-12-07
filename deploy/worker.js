// Cloudflare Worker: reverse proxy for XIVIVERITY.
// Traffic goes Cloudflare -> Worker -> bot-hosting origin, so the user's
// network only talks to Cloudflare (works without VPN).

const ORIGIN = 'https://xiviverity.apps.bot-hosting.cloud';
const ORIGIN_HOST = new URL(ORIGIN).host;

export default {
  async fetch(request) {
    const url = new URL(request.url);
    const target = ORIGIN + url.pathname + url.search;

    const headers = new Headers(request.headers);
    headers.set('Host', ORIGIN_HOST);
    // Cloudflare-specific headers are meaningless to the origin.
    for (const h of ['cf-connecting-ip', 'cf-ipcountry', 'cf-ray', 'cf-visitor']) {
      headers.delete(h);
    }

    const init = {
      method: request.method,
      headers,
      redirect: 'manual',
    };
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      init.body = request.body;
      init.duplex = 'half';
    }

    const upstream = await fetch(target, init);
    return new Response(upstream.body, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: upstream.headers,
    });
  },
};
