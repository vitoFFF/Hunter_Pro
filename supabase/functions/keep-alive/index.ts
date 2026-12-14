// WildTrack — Supabase free-project keep-alive.
//
// Free Supabase projects pause after 7 days without a request. A tiny external
// cron (cron-job.org, GitHub Actions, a phone shortcut — anything that can do
// HTTP) pings this function every day or two, which both runs a cheap SQL query
// and marks the project active.
//
// It needs no database table of its own and no extra paid service: the table it
// touches (keepalive) is created by the SQL in ./keepalive.sql.
//
// Deploy:
//   supabase functions deploy keep-alive --no-verify-jwt
// Then call, e.g.:
//   curl https://<project>.supabase.co/functions/v1/keep-alive
//
// No JWT is required so a plain cron can reach it. The function only ever
// increments a counter and returns it, so an open endpoint is harmless.

const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'authorization, x-client-info, apikey, content-type',
  'Access-Control-Allow-Methods': 'POST, OPTIONS',
};

Deno.serve(async (req: Request) => {
  // Answer preflight so a browser-based cron works too.
  if (req.method === 'OPTIONS') {
    return new Response('ok', { headers: CORS });
  }

  const started = Date.now();

  try {
    const supabaseUrl = Deno.env.get('SUPABASE_URL');
    const serviceKey = Deno.env.get('SUPABASE_SERVICE_ROLE_KEY');

    if (!supabaseUrl || !serviceKey) {
      return json({ ok: false, error: 'missing SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY' }, 500);
    }

    // `insert ... on conflict do update` keeps a single row that counts pings.
    const res = await fetch(`${supabaseUrl}/rest/v1/rpc/keepalive_ping`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'apikey': serviceKey,
        'Authorization': `Bearer ${serviceKey}`,
      },
      body: '{}',
    });

    const body = await res.text().catch(() => '');

    if (!res.ok) {
      // The RPC may not exist yet (SQL not applied). Report it clearly instead
      // of failing silently — a paused project is worse than a red cron.
      return json(
        { ok: false, status: res.status, detail: body.slice(0, 300), hint: 'run keepalive.sql in the SQL editor' },
        502
      );
    }

    return json({
      ok: true,
      pings: safeParse(body),
      ms: Date.now() - started,
      // Anything that hits the REST API counts as activity, which is the whole
      // point: the free project stays awake.
      note: 'request logged; project kept active',
    });
  } catch (err) {
    // Reachable Supabase is the precondition for staying awake, so a transport
    // failure is a distinct, louder signal than a bad SQL setup.
    return json({ ok: false, error: String(err), hint: 'could not reach Supabase REST API' }, 503);
  }
});

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { ...CORS, 'Content-Type': 'application/json' },
  });
}

function safeParse(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}
