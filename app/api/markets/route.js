// JSON version of the live prices: /api/markets
// Handy for your bots or for checking the data sources are working.
import { getMarketSnapshot } from '@/lib/markets';

export const revalidate = 60;

export async function GET() {
  const snap = await getMarketSnapshot();
  const slim = (a) => ({
    key: a.key,
    symbol: a.symbol,
    name: a.name,
    kind: a.kind,
    ok: a.ok,
    price: a.price,
    changeDay: a.changeDay,
    changeWeek: a.changeWeek,
    source: a.source,
    error: a.ok ? undefined : a.error,
  });
  return Response.json({
    generatedAt: snap.generatedAt,
    demo: snap.demo,
    crypto: snap.crypto.map(slim),
    indexes: snap.indexes.map(slim),
    stocks: snap.stocks.map(slim),
  });
}
