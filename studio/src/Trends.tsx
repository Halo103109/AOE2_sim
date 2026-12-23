import * as React from "react";
import "./trends.css";

export interface TrendStat {
  owner: string;
  forces: number;
  workers: number;
  fallen: number;
  fleet: number;
  /** 食物、木材、黄金、石料 */
  stock: number[];
  age: number;
  pop: number;
  cap: number;
}

export interface TrendSample {
  tick: number;
  stats: TrendStat[];
}

export interface TrendsProps {
  samples: TrendSample[];
  hz: number;
  colors: Record<string, string>;
  names: Record<string, string>;
  onSeek?: (tick: number) => void;
}

interface Metric {
  id: string;
  label: string;
  note: string;
  get: (stat: TrendStat) => number;
}

interface Track {
  owner: string;
  /** Flat (tick, value, startsSegment) triplets, already reduced for drawing. */
  points: number[];
  peak: number;
}

interface Seat {
  owner: string;
  name: string;
  ink: string;
}

interface Sort {
  key: string;
  descending: boolean;
}

/** Time buckets per line. Each keeps at most first/low/high/last, so peaks survive. */
const BUCKETS = 300;
const MAX_LINES = 12;
/** At or below this many samples every observation gets its own dot. */
const DOTTED = 40;
const OWNER = "owner";

// Used only for seats absent from `colors`; checked for contrast on the panel color.
const FALLBACK = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767"];
const AGES = ["", "黑暗", "封建", "城堡", "帝王"];

const stockOf = (index: number) => (stat: TrendStat) => stat.stock?.[index] ?? NaN;

const FORCES: Metric = { id: "forces", label: "兵力", note: "在场作战单位，含战船", get: (s) => s.forces };
const METRICS: readonly Metric[] = [
  FORCES,
  { id: "workers", label: "采集", note: "村民与渔船数量", get: (s) => s.workers },
  { id: "fleet", label: "战船", note: "兵力中的水上单位", get: (s) => s.fleet },
  { id: "fallen", label: "战损", note: "累计损失的作战单位", get: (s) => s.fallen },
  { id: "food", label: "食物", note: "当前库存", get: stockOf(0) },
  { id: "wood", label: "木材", note: "当前库存", get: stockOf(1) },
  { id: "gold", label: "黄金", note: "当前库存", get: stockOf(2) },
  { id: "stone", label: "石料", note: "当前库存", get: stockOf(3) },
  { id: "pop", label: "人口", note: "当前人口占用", get: (s) => s.pop },
  { id: "age", label: "时代", note: "所处时代", get: (s) => s.age },
];

const integer = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 });
const collator = new Intl.Collator("zh-CN", { numeric: true });

function show(metric: Metric, value: number, stat?: TrendStat): string {
  if (!Number.isFinite(value)) return "—";
  if (metric.id === "age") return AGES[value] || `时代 ${value}`;
  const text = integer.format(value);
  return metric.id === "pop" && stat && Number.isFinite(stat.cap) && stat.cap > 0 ? `${text}/${integer.format(stat.cap)}` : text;
}

function clock(tick: number, hz: number, fine: boolean): string {
  if (!(hz > 0)) return `${integer.format(tick)} 拍`;
  const tenths = Math.round((tick / hz) * 10);
  const total = Math.floor(tenths / 10);
  const pad = (n: number) => String(n).padStart(2, "0");
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor(total / 60) % 60;
  const head = hours ? `${hours}:${pad(minutes)}` : pad(minutes);
  return `${head}:${pad(total % 60)}${fine ? `.${tenths % 10}` : ""}`;
}

/** Ascending, unique, finite ticks. Returns the input untouched when it is already clean. */
function tidy(samples: readonly TrendSample[] | undefined): readonly TrendSample[] {
  if (!samples) return [];
  let previous = -Infinity;
  let clean = true;
  for (const sample of samples) {
    if (!sample || !Number.isFinite(sample.tick) || !Array.isArray(sample.stats) || sample.tick <= previous) {
      clean = false;
      break;
    }
    previous = sample.tick;
  }
  if (clean) return samples;
  const byTick = new Map<number, TrendSample>();
  for (const sample of samples) {
    if (sample && Number.isFinite(sample.tick) && Array.isArray(sample.stats)) byTick.set(sample.tick, sample);
  }
  return [...byTick.values()].sort((a, b) => a.tick - b.tick);
}

function nearest(samples: readonly TrendSample[], tick: number): number {
  let low = 0;
  let high = samples.length - 1;
  while (low < high) {
    const middle = (low + high) >> 1;
    if ((samples[middle]?.tick ?? 0) < tick) low = middle + 1;
    else high = middle;
  }
  const after = samples[low]?.tick ?? 0;
  const before = samples[low - 1]?.tick;
  return before !== undefined && tick - before <= after - tick ? low - 1 : low;
}

/** One linear pass: discovers seats and reduces each line to a bounded number of points. */
function trace(samples: readonly TrendSample[], metric: Metric): Track[] {
  interface Work extends Track {
    seen: number;
    bucket: number;
    held: number[];
    starts: boolean;
  }
  const works = new Map<string, Work>();
  const start = samples[0]?.tick ?? 0;
  const span = (samples[samples.length - 1]?.tick ?? 0) - start;
  const reduce = samples.length > BUCKETS;

  const flush = (work: Work) => {
    const held = work.held;
    if (!held.length) return;
    // held = first, low, high, last as (tick, value) pairs
    const order = held[2]! <= held[4]! ? [0, 2, 4, 6] : [0, 4, 2, 6];
    let last = -Infinity;
    for (const at of order) {
      const tick = held[at]!;
      if (tick <= last) continue;
      work.points.push(tick, held[at + 1]!, work.starts ? 1 : 0);
      work.starts = false;
      last = tick;
    }
    work.held = [];
  };

  samples.forEach((sample, index) => {
    const bucket = reduce ? Math.min(BUCKETS - 1, Math.floor(((sample.tick - start) / span) * BUCKETS)) : index;
    for (const stat of sample.stats) {
      if (!stat) continue;
      const owner = String(stat.owner);
      let work = works.get(owner);
      if (!work) {
        work = { owner, points: [], peak: 0, seen: -1, bucket: -1, held: [], starts: true };
        works.set(owner, work);
      }
      const value = metric.get(stat);
      if (!Number.isFinite(value) || work.seen === index) continue;
      if (value > work.peak) work.peak = value;
      const absent = work.seen >= 0 && work.seen < index - 1;
      const { tick } = sample;
      if (work.held.length && work.bucket !== bucket) {
        const wide = bucket - work.bucket > 1;
        flush(work);
        // Reduced lines only break where the hole is wide enough to be visible.
        if (absent && wide) work.starts = true;
      }
      const held = work.held;
      if (!held.length) {
        work.held = [tick, value, tick, value, tick, value, tick, value];
      } else {
        if (value < held[3]!) { held[2] = tick; held[3] = value; }
        if (value > held[5]!) { held[4] = tick; held[5] = value; }
        held[6] = tick;
        held[7] = value;
      }
      work.bucket = bucket;
      work.seen = index;
    }
  });
  works.forEach(flush);
  return [...works.values()].map(({ owner, points, peak }) => ({ owner, points, peak }));
}

function niceStep(minimum: number): number {
  const scale = 10 ** Math.floor(Math.log10(minimum));
  return ([1, 2, 5, 10].find((n) => n * scale >= minimum) ?? 10) * scale;
}

function timeTicks(start: number, stop: number, hz: number, slots: number): number[] {
  const span = stop - start;
  if (!(span > 0)) return [start];
  const unit = hz > 0 ? hz : 1;
  const minimum = span / unit / Math.max(1, slots);
  const steps = hz > 0 ? [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600] : [];
  const step = (minimum < 1 && hz > 0 ? niceStep(Math.max(0.1, minimum)) : steps.find((n) => n >= minimum) ?? niceStep(minimum)) * unit;
  const ticks: number[] = [];
  for (let n = Math.ceil(start / step); n * step <= stop && ticks.length < 24; n++) ticks.push(n * step);
  return ticks.length ? ticks : [start];
}

function axisLabel(value: number): string {
  return value >= 10000 ? `${Number((value / 10000).toFixed(2))}万` : String(value);
}

interface Shape {
  owner: string;
  ink: string;
  line: string;
  dots: string;
  endX: number;
  endY: number;
}

const Lines = React.memo(function Lines({ shapes }: { shapes: Shape[] }) {
  return (
    <g>
      {shapes.map((shape) => (
        <g key={shape.owner} stroke={shape.ink}>
          <path className="aoe-trends-line" d={shape.line} />
          {shape.dots && <path className="aoe-trends-dots" d={shape.dots} />}
          <circle className="aoe-trends-end" cx={shape.endX} cy={shape.endY} r={4} fill={shape.ink} />
        </g>
      ))}
    </g>
  );
});

interface TableProps {
  seats: Seat[];
  sample: TrendSample | undefined;
  metricId: string;
}

const SeatTable = React.memo(function SeatTable({ seats, sample, metricId }: TableProps) {
  const [sort, setSort] = React.useState<Sort>({ key: OWNER, descending: false });
  const stats = new Map((sample?.stats ?? []).filter(Boolean).map((stat) => [String(stat.owner), stat]));
  const sorted = METRICS.find((m) => m.id === sort.key);
  const rows = [...seats].sort((a, b) => {
    const sign = sort.descending ? -1 : 1;
    const byOwner = collator.compare(a.owner, b.owner);
    if (!sorted) return sign * byOwner;
    const left = stats.get(a.owner);
    const right = stats.get(b.owner);
    const x = left ? sorted.get(left) : NaN;
    const y = right ? sorted.get(right) : NaN;
    // Missing values stay at the bottom in both directions.
    if (!Number.isFinite(x) || !Number.isFinite(y)) return Number(Number.isFinite(y)) - Number(Number.isFinite(x)) || byOwner;
    return sign * (x - y) || byOwner;
  });

  const header = (key: string, label: string) => {
    const active = sort.key === key;
    return (
      <th
        key={key}
        scope="col"
        aria-sort={active ? (sort.descending ? "descending" : "ascending") : "none"}
        className={key === metricId ? "aoe-trends-current" : undefined}
      >
        <button
          type="button"
          className="aoe-trends-sort"
          onClick={() => setSort({ key, descending: active ? !sort.descending : key !== OWNER })}
        >
          {label}
          <span className="aoe-trends-arrow" aria-hidden="true">{active ? (sort.descending ? "↓" : "↑") : ""}</span>
        </button>
      </th>
    );
  };

  return (
    <div className="aoe-trends-scroll" tabIndex={0} role="region" aria-label="各席位数据表">
      <table className="aoe-trends-table">
        <thead>
          <tr>
            {header(OWNER, "席位")}
            {METRICS.map((metric) => header(metric.id, metric.label))}
          </tr>
        </thead>
        <tbody>
          {rows.map((seat) => {
            const stat = stats.get(seat.owner);
            return (
              <tr key={seat.owner} className={stat ? undefined : "aoe-trends-absent"}>
                <th scope="row">
                  <span className="aoe-trends-seat" title={seat.name}>
                    <i className="aoe-trends-key" style={{ background: seat.ink }} />
                    <span className="aoe-trends-name">{seat.name}</span>
                  </span>
                </th>
                {METRICS.map((metric) => (
                  <td key={metric.id} className={metric.id === metricId ? "aoe-trends-current" : undefined}>
                    {stat ? show(metric, metric.get(stat), stat) : "—"}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
});

export default function Trends({ samples, hz, colors, names, onSeek }: TrendsProps) {
  const [metricId, setMetricId] = React.useState(FORCES.id);
  const [hidden, setHidden] = React.useState<ReadonlySet<string>>(() => new Set<string>());
  const [hoverTick, setHoverTick] = React.useState<number | null>(null);
  const [pinTick, setPinTick] = React.useState<number | null>(null);
  const [width, setWidth] = React.useState(800);
  const plot = React.useRef<HTMLDivElement>(null);
  const metric = METRICS.find((m) => m.id === metricId) ?? FORCES;

  // Length and last tick also cover a live buffer that is appended to in place.
  const count = samples?.length ?? 0;
  const newest = samples?.[count - 1]?.tick;
  const data = React.useMemo(() => {
    const clean = tidy(samples);
    // Snapshot the array so later in-place appends cannot disagree with the drawn lines.
    return clean === samples ? clean.slice() : clean;
  }, [samples, count, newest]);
  const tracks = React.useMemo(() => trace(data, metric), [data, metric]);

  const filled = data.length > 0;
  React.useEffect(() => {
    const element = plot.current;
    if (!element) return;
    const measure = () => {
      const next = Math.round(element.clientWidth);
      if (next > 0) setWidth(next);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [filled]);

  const seats = React.useMemo(
    () => tracks.map(({ owner }, index): Seat => ({
      owner,
      name: names?.[owner] || `席位 ${owner}`,
      ink: colors?.[owner] || FALLBACK[index % FALLBACK.length] || "#93a5ad",
    })),
    [tracks, colors, names],
  );
  const drawn = seats.filter((seat) => !hidden.has(seat.owner)).slice(0, MAX_LINES);
  const drawnKey = JSON.stringify(drawn.map((seat) => [seat.owner, seat.ink]));

  const first = data[0]?.tick ?? 0;
  const last = data[data.length - 1]?.tick ?? 0;
  const span = last - first;
  const fine = hz > 0 && span / hz < 20;
  const height = width < 520 ? 196 : 248;

  const chart = React.useMemo(() => {
    const visible = new Map(JSON.parse(drawnKey) as [string, string][]);
    const lines = tracks.filter((track) => visible.has(track.owner) && track.points.length > 0);
    const aged = metric.id === "age";
    const peak = lines.reduce((top, track) => Math.max(top, track.peak), 0);
    const step = aged ? 1 : Math.max(1, niceStep(Math.max(1, peak) / 4));
    const floor = aged ? 1 : 0;
    const ceiling = aged ? Math.max(4, Math.ceil(peak)) : Math.max(1, Math.ceil(peak / step)) * step;
    const levels: { value: number; label: string }[] = [];
    for (let value = floor; value <= ceiling && levels.length < 12; value += step) {
      levels.push({ value, label: aged ? show(metric, value) : axisLabel(value) });
    }
    const left = aged ? 44 : 18 + 7 * Math.max(...levels.map((level) => level.label.length));
    const right = width - 14;
    const top = 14;
    const bottom = height - 28;
    const x = (tick: number) => (span > 0 ? left + ((right - left) * (tick - first)) / span : (left + right) / 2);
    const y = (value: number) => bottom - ((bottom - top) * (Math.max(floor, value) - floor)) / (ceiling - floor);

    const shapes = lines.map((track): Shape => {
      const { points } = track;
      let line = "";
      let dots = "";
      let endX = 0;
      let endY = 0;
      for (let i = 0; i < points.length; i += 3) {
        endX = Number(x(points[i]!).toFixed(1));
        endY = Number(y(points[i + 1]!).toFixed(1));
        const starts = points[i + 2] === 1;
        const alone = starts && (i + 3 >= points.length || points[i + 5] === 1);
        line += starts ? `M${endX} ${endY}` : aged ? `H${endX}V${endY}` : `L${endX} ${endY}`;
        // Zero-length round-capped strokes: any number of dots in one element.
        if (alone || data.length <= DOTTED) dots += `M${endX} ${endY}h0`;
      }
      return { owner: track.owner, ink: visible.get(track.owner) ?? "", line, dots, endX, endY };
    });
    return { shapes, levels, left, right, top, bottom, x, y };
  }, [tracks, drawnKey, metric, width, height, first, span, data.length]);

  const newestIndex = data.length - 1;
  const pinned = pinTick !== null && filled && pinTick >= first && pinTick < last;
  const active = data[pinned && pinTick !== null ? nearest(data, pinTick) : newestIndex];
  const hovered = hoverTick !== null && filled ? data[nearest(data, hoverTick)] : undefined;

  const statsIn = (sample: TrendSample | undefined) =>
    new Map((sample?.stats ?? []).filter(Boolean).map((stat) => [String(stat.owner), stat]));
  const activeStats = statsIn(active);
  const hoverRows = hovered
    ? (() => {
        const stats = statsIn(hovered);
        return drawn
          .map((seat) => {
            const stat = stats.get(seat.owner);
            return { seat, stat, value: stat ? metric.get(stat) : NaN };
          })
          .sort((a, b) => (Number.isFinite(b.value) ? b.value : -Infinity) - (Number.isFinite(a.value) ? a.value : -Infinity) || 0);
      })()
    : [];

  const tickAt = (event: React.MouseEvent<HTMLDivElement>): number | undefined => {
    const box = event.currentTarget.getBoundingClientRect();
    if (!(box.width > 0)) return undefined;
    const at = ((event.clientX - box.left) * width) / box.width;
    const ratio = Math.min(1, Math.max(0, (at - chart.left) / Math.max(1, chart.right - chart.left)));
    return data[nearest(data, first + ratio * span)]?.tick;
  };
  const point = (event: React.PointerEvent<HTMLDivElement>) => {
    const tick = tickAt(event);
    if (tick !== undefined) setHoverTick(tick);
  };
  const commit = (tick: number | undefined) => {
    if (tick === undefined) return;
    setPinTick(tick === last ? null : tick);
    onSeek?.(tick);
  };
  const press = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const current = hovered ?? active;
    if (!current || event.altKey || event.ctrlKey || event.metaKey) return;
    const index = nearest(data, current.tick);
    const stride = Math.max(1, Math.round(data.length / 200));
    const targets: Record<string, number> = {
      ArrowLeft: index - stride,
      ArrowDown: index - stride,
      ArrowRight: index + stride,
      ArrowUp: index + stride,
      PageDown: index - stride * 10,
      PageUp: index + stride * 10,
      Home: 0,
      End: newestIndex,
    };
    const target = targets[event.key];
    if (target !== undefined) setHoverTick(data[Math.min(newestIndex, Math.max(0, target))]?.tick ?? null);
    else if (event.key === "Enter" || event.key === " ") commit(current.tick);
    else return;
    event.preventDefault();
    event.stopPropagation();
  };

  const toggle = (owner: string) => {
    const next = new Set(hidden);
    if (!next.delete(owner)) next.add(owner);
    setHidden(next);
  };

  const cursor = hovered ?? active;
  // Tooltip rows that fit the plot; the overflow line takes one of them.
  const room = Math.floor((height - 52) / 18);
  const tipRows = hoverRows.length > room ? hoverRows.slice(0, room - 1) : hoverRows;
  const hoverX = hovered ? chart.x(hovered.tick) : 0;
  const omitted = seats.filter((seat) => !hidden.has(seat.owner)).length - drawn.length;

  return (
    <section className="aoe-trends-root" aria-label="局势走势">
      <header className="aoe-trends-head">
        <h2 className="aoe-trends-title">局势走势</h2>
        {active && (
          <div className="aoe-trends-status">
            <span className={pinned ? "aoe-trends-pinned" : "aoe-trends-live"}>{pinned ? "定位" : "最新"}</span>
            <time className="aoe-trends-clock">{clock(active.tick, hz, fine)}</time>
            {pinned && (
              <button type="button" className="aoe-trends-follow" onClick={() => setPinTick(null)}>跟随最新</button>
            )}
          </div>
        )}
      </header>

      <div className="aoe-trends-metrics" role="group" aria-label="选择指标">
        {METRICS.map((item) => (
          <button
            key={item.id}
            type="button"
            className="aoe-trends-metric"
            aria-pressed={item.id === metric.id}
            title={item.note}
            onClick={() => setMetricId(item.id)}
          >
            {item.label}
          </button>
        ))}
      </div>

      {!filled ? (
        <p className="aoe-trends-empty">暂无采样数据，对局开始后将在此显示走势。</p>
      ) : !seats.length ? (
        <p className="aoe-trends-empty">已有 {integer.format(data.length)} 次采样，但其中没有席位数据。</p>
      ) : (
        <>
          <div className="aoe-trends-legend" role="group" aria-label="显示或隐藏席位">
            {seats.map((seat) => {
              const stat = activeStats.get(seat.owner);
              return (
                <button
                  key={seat.owner}
                  type="button"
                  className="aoe-trends-chip"
                  aria-pressed={!hidden.has(seat.owner)}
                  title={seat.name}
                  onClick={() => toggle(seat.owner)}
                >
                  <i className="aoe-trends-key" style={{ background: seat.ink }} />
                  <span className="aoe-trends-name">{seat.name}</span>
                  <b>{stat ? show(metric, metric.get(stat), stat) : "—"}</b>
                </button>
              );
            })}
            {seats.some((seat) => hidden.has(seat.owner)) && (
              <button type="button" className="aoe-trends-follow" onClick={() => setHidden(new Set<string>())}>全部显示</button>
            )}
          </div>

          <div
            ref={plot}
            className="aoe-trends-plot"
            style={{ height }}
            tabIndex={0}
            role="slider"
            aria-label={`${metric.label}走势时间轴`}
            aria-valuemin={first}
            aria-valuemax={last}
            aria-valuenow={cursor?.tick ?? last}
            aria-valuetext={cursor && `${clock(cursor.tick, hz, fine)}，${(hovered ? hoverRows : drawn.map((seat) => {
              const stat = activeStats.get(seat.owner);
              return { seat, stat, value: stat ? metric.get(stat) : NaN };
            })).map((row) => `${row.seat.name} ${show(metric, row.value, row.stat)}`).join("，")}`}
            onPointerDown={point}
            onPointerMove={point}
            onPointerLeave={() => setHoverTick(null)}
            onPointerCancel={() => setHoverTick(null)}
            onBlur={() => setHoverTick(null)}
            onClick={(event) => commit(tickAt(event))}
            onKeyDown={press}
          >
            <svg className="aoe-trends-svg" width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
              {chart.levels.map(({ value, label }) => (
                <g key={value}>
                  <line className="aoe-trends-grid" x1={chart.left} x2={chart.right} y1={chart.y(value)} y2={chart.y(value)} />
                  <text className="aoe-trends-axis" x={chart.left - 9} y={chart.y(value) + 4} textAnchor="end">{label}</text>
                </g>
              ))}
              {timeTicks(first, last, hz, Math.floor((chart.right - chart.left) / 84)).map((tick) => {
                const at = chart.x(tick);
                const edge = at > chart.right - 22 ? "end" : at < chart.left + 22 ? "start" : "middle";
                return (
                  <text key={tick} className="aoe-trends-axis" x={at} y={chart.bottom + 19} textAnchor={span > 0 ? edge : "middle"}>
                    {clock(tick, hz, fine)}
                  </text>
                );
              })}
              {pinned && active && (
                <line className="aoe-trends-pin" x1={chart.x(active.tick)} x2={chart.x(active.tick)} y1={chart.top - 6} y2={chart.bottom} />
              )}
              {hovered && <line className="aoe-trends-cross" x1={hoverX} x2={hoverX} y1={chart.top} y2={chart.bottom} />}
              <Lines shapes={chart.shapes} />
              {hoverRows.map(({ seat, value }) => Number.isFinite(value) && (
                <circle key={seat.owner} className="aoe-trends-mark" cx={hoverX} cy={chart.y(value)} r={4.5} fill={seat.ink} />
              ))}
            </svg>
            {!drawn.length && <p className="aoe-trends-over">已隐藏全部席位</p>}
            {drawn.length > 0 && !chart.shapes.length && <p className="aoe-trends-over">该指标暂无数据</p>}
            {hovered && hoverRows.length > 0 && (
              <div
                className="aoe-trends-tip"
                aria-hidden="true"
                style={hoverX > width / 2 ? { right: width - hoverX + 12 } : { left: hoverX + 12 }}
              >
                <div className="aoe-trends-when">{clock(hovered.tick, hz, fine)}<span>{metric.label}</span></div>
                {tipRows.map(({ seat, stat, value }) => (
                  <div key={seat.owner} className="aoe-trends-row">
                    <i className="aoe-trends-key" style={{ background: seat.ink }} />
                    <b>{show(metric, value, stat)}</b>
                    <span className="aoe-trends-name">{seat.name}</span>
                  </div>
                ))}
                {tipRows.length < hoverRows.length && (
                  <div className="aoe-trends-more">另有 {hoverRows.length - tipRows.length} 席</div>
                )}
              </div>
            )}
          </div>

          <p className="aoe-trends-note">
            {metric.note}
            {` · ${integer.format(data.length)} 次采样`}
            {onSeek ? " · 点击图表跳转到该时刻" : " · 点击图表查看该时刻"}
            {omitted > 0 && ` · 仅绘制前 ${MAX_LINES} 席，隐藏部分席位可查看其余`}
          </p>

          <SeatTable seats={seats} sample={active} metricId={metric.id} />
        </>
      )}
    </section>
  );
}
