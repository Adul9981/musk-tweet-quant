/**
 * Public, read-only landing history for the active Musk tweet market.
 *
 * The alert service owns the canonical observations. This function keeps the
 * browser on the same origin and avoids exposing the alert service directly.
 */
const DEFAULT_SOURCE =
  'http://158.247.214.175/musk-landing.json';

export default async function handler(req, res) {
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET');
    return res.status(405).json({ error: 'method not allowed' });
  }

  const marketSlug = String(
    new URL(req.url || '/api/landing-history', 'https://musk.local')
      .searchParams.get('market') || '',
  ).trim();

  try {
    const response = await fetch(
      process.env.MUSK_LANDING_HISTORY_URL || DEFAULT_SOURCE,
      {
        headers: {
          Accept: 'application/json',
          Host: 'danmupulse.com',
        },
        signal: AbortSignal.timeout(10000),
      },
    );
    if (!response.ok) {
      throw new Error(`landing history source returned ${response.status}`);
    }
    const payload = await response.json();
    const market = marketSlug
      ? payload?.markets?.[marketSlug]
      : Object.values(payload?.markets || {})
          .sort((a, b) => Number(b.coverageEnd || 0) - Number(a.coverageEnd || 0))[0];

    if (!market) {
      res.setHeader('Cache-Control', 'no-store');
      return res.status(404).json({
        error: '当前周期尚无服务器落点记录',
        market: marketSlug || null,
      });
    }

    res.setHeader('Access-Control-Allow-Origin', '*');
    res.setHeader('Cache-Control', 'public, s-maxage=30, stale-while-revalidate=120');
    return res.status(200).json({
      updatedAt: payload.updatedAt || null,
      sampleMinutes: payload.sampleMinutes || 30,
      source: payload.source || 'musk-alert-server',
      market,
    });
  } catch (error) {
    console.error('[landing-history] source failed', error);
    res.setHeader('Cache-Control', 'no-store');
    return res.status(502).json({
      error: '服务器落点记录暂时不可用',
    });
  }
}
