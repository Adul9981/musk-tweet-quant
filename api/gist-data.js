const GIST_ID = 'd174b4498c408076ff218e164f24807e';
const LANDING_HISTORY_SOURCE =
  'http://158.247.214.175/musk-landing.json';

async function landingHistory(req, res) {
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET');
    return res.status(405).json({ error: 'method not allowed' });
  }

  const marketSlug = String(
    new URL(req.url || '/api/gist-data', 'https://musk.local')
      .searchParams.get('market') || '',
  ).trim();

  try {
    const response = await fetch(
      process.env.MUSK_LANDING_HISTORY_URL || LANDING_HISTORY_SOURCE,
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

export default async function handler(req, res) {
  const mode = new URL(req.url || '/api/gist-data', 'https://musk.local')
    .searchParams.get('mode');
  if (mode === 'landing-history') {
    return landingHistory(req, res);
  }

  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Cache-Control', 'public, max-age=300');

  try {
    const response = await fetch(`https://api.github.com/gists/${GIST_ID}`, {
      headers: {
        'Accept': 'application/vnd.github.v3+json',
        'User-Agent': 'MuskTweetPredictionApp'
      }
    });

    if (!response.ok) {
      return res.status(500).json({ error: 'Failed to fetch from Gist' });
    }

    const gist = await response.json();
    const content = gist.files['polymarket-data.json']?.content;

    if (!content) {
      return res.status(404).json({ error: 'No data found in Gist' });
    }

    const data = JSON.parse(content);
    return res.status(200).json(data);
  } catch (error) {
    console.error('Error fetching from Gist:', error);
    return res.status(500).json({ error: 'Internal server error' });
  }
}
