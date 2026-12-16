// A tiny line chart with no labels, for price cards.
export default function Sparkline({ points = [], tone = 'flat', width = 120, height = 36 }) {
  if (points.length < 2) {
    return <svg className="spark" width={width} height={height} aria-hidden="true" />;
  }
  const xs = points.map((p) => p.t);
  const ys = points.map((p) => p.p);
  const minX = Math.min(...xs);
  const maxX = Math.max(...xs);
  const minY = Math.min(...ys);
  const maxY = Math.max(...ys);
  const pad = 2;
  const sx = (x) => pad + ((x - minX) / (maxX - minX || 1)) * (width - pad * 2);
  const sy = (y) => height - pad - ((y - minY) / (maxY - minY || 1)) * (height - pad * 2);
  const d = points.map((p, i) => `${i ? 'L' : 'M'}${sx(p.t).toFixed(1)},${sy(p.p).toFixed(1)}`).join(' ');
  const area = `${d} L${sx(maxX).toFixed(1)},${height} L${sx(minX).toFixed(1)},${height} Z`;
  return (
    <svg className={`spark spark-${tone}`} width={width} height={height} viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" aria-hidden="true">
      <path d={area} className="spark-area" />
      <path d={d} className="spark-line" />
    </svg>
  );
}
