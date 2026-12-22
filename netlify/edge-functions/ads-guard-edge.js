// Getpin Ads Guard v7.0 — Server-Side (Edge) Ghost Click Shield for Gebze Çekici (gebzecekici.tr)
// Fail-open (750ms timeout): NEVER slows down or breaks organic/real customer page loads!

const EDGE_ENDPOINT = 'https://getpin-ads-guard.getpindijital.workers.dev/api/edge-hit';
const SITE_ID = 'gebze';
const STATIC_EXT_RE = /\.(?:css|js|mjs|png|jpe?g|webp|gif|svg|ico|woff2?|ttf|eot|xml|txt|json|webmanifest|map|pdf|mp4|webm)$/i;

export default async (request, context) => {
  try {
    if (request.method !== 'GET') return context.next();

    const url = new URL(request.url);
    if (STATIC_EXT_RE.test(url.pathname) || url.pathname.startsWith('/.netlify/')) {
      return context.next();
    }

    const gclid = url.searchParams.get('gclid') || '';
    const wbraid = url.searchParams.get('wbraid') || '';
    const gbraid = url.searchParams.get('gbraid') || '';
    if (!gclid && !wbraid && !gbraid) {
      return context.next();
    }

    const secret = (typeof Netlify !== 'undefined' && Netlify.env?.get('EDGE_SHIELD_SECRET'))
      || 'gp_edge_7f3a9c4e2b8d1056a4f9c2e8b1d37a64';

    const ip = context.ip
      || request.headers.get('x-nf-client-connection-ip')
      || (request.headers.get('x-forwarded-for') || '').split(',')[0].trim()
      || '';

    const payload = {
      site: SITE_ID,
      ip,
      ua: request.headers.get('user-agent') || '',
      country: context.geo?.country?.code || '',
      city: context.geo?.city || '',
      region: context.geo?.subdivision?.name || '',
      asn: 0,
      asOrg: '',
      path: url.pathname,
      gclid,
      wbraid,
      gbraid,
      term: url.searchParams.get('utm_term') || ''
    };

    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 750);
    try {
      const resp = await fetch(EDGE_ENDPOINT, {
        method: 'POST',
        headers: {
          'content-type': 'application/json',
          'x-edge-secret': secret
        },
        body: JSON.stringify(payload),
        signal: ctrl.signal
      });
      clearTimeout(timer);
      if (resp.ok) {
        const data = await resp.json();
        if (data && data.block && data.blockHtml) {
          return new Response(data.blockHtml, {
            status: 403,
            headers: {
              'content-type': 'text/html; charset=utf-8',
              'cache-control': 'no-store, no-cache, must-revalidate',
              'x-robots-tag': 'noindex, nofollow, noarchive'
            }
          });
        }
      }
    } catch {
      clearTimeout(timer);
    }
  } catch {
    // Fail-open: never block normal site rendering on edge error
  }
  return context.next();
};
