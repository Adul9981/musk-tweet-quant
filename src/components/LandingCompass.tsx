import { useEffect, useMemo, useState } from 'react';
import {
  BellRing,
  BriefcaseBusiness,
  CircleCheck,
  CircleDashed,
  Clock,
  Info,
  MapPinned,
  RefreshCw,
  TrendingUp,
} from 'lucide-react';
import type { Position } from './PositionManager';

interface Candidate {
  range: string;
  min: number;
  max: number;
  price: number;
  modelProb: number;
  vr: number;
  isCenter: boolean;
}

interface LandingCompassProps {
  marketSlug: string;
  marketStartDate?: string;
  candidates: Candidate[];
  positions: Position[];
  remainingHours: number;
  currentTweetCount: number;
  predictedCenter: number;
  onOpenPositions: () => void;
}

interface HistorySample {
  ts: number;
  range: string;
  center: number | null;
  hoursRemaining?: number | null;
}

interface HistoryTransition {
  ts: number;
  from: string;
  to: string;
  fromCenter: number | null;
  toCenter: number | null;
  hoursRemaining?: number | null;
  gapMinutes?: number;
  alerted?: boolean;
}

interface HistoryRange {
  range: string;
  sampleCount: number;
  sampleShare: number;
  dwellMs: number;
  dwellShare: number;
  episodes: number;
  longestStayMs: number;
  firstSeen: number;
  lastSeen: number;
}

interface ServerMarketHistory {
  slug: string;
  title?: string;
  coverageStart: number;
  coverageEnd: number;
  samples: HistorySample[];
  transitions: HistoryTransition[];
  ranges: HistoryRange[];
  latest?: HistorySample;
  summary: {
    totalSamples: number;
    totalTransitions: number;
    coverageMs: number;
    coverageRatio?: number;
  };
}

interface LandingHistoryResponse {
  updatedAt: number | null;
  sampleMinutes: number;
  market: ServerMarketHistory;
}

const ZONE_WIDTH = 20;

function rangeMidpoint(range: string) {
  const match = range.match(/^(\d+)-(\d+)$/);
  if (!match) return null;
  return (Number(match[1]) + Number(match[2])) / 2;
}

function stageFor(remainingHours: number) {
  if (remainingHours > 72) return { label: '早期观察', detail: '落点仍可能多次迁移' };
  if (remainingHours > 36) return { label: '收敛阶段', detail: '开始关注高频落点' };
  if (remainingHours > 12) return { label: '核心锁定', detail: '重点核对持仓覆盖' };
  return { label: '终局确认', detail: '最终结果仍以结算为准' };
}

function formatDateTime(ts: number) {
  return new Date(ts).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

function formatTime(ts: number) {
  return new Date(ts).toLocaleTimeString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

function formatDuration(ms: number) {
  const minutes = Math.max(0, Math.round(ms / 60_000));
  if (minutes < 60) return `${minutes}分钟`;
  const hours = Math.floor(minutes / 60);
  const restMinutes = minutes % 60;
  if (hours < 24) return restMinutes ? `${hours}小时${restMinutes}分` : `${hours}小时`;
  const days = Math.floor(hours / 24);
  const restHours = hours % 24;
  return restHours ? `${days}天${restHours}小时` : `${days}天`;
}

function rangeColor(share: number) {
  return `rgba(14,148,134,${0.12 + Math.min(1, share / 100) * 0.68})`;
}

export default function LandingCompass({
  marketSlug,
  candidates,
  positions,
  remainingHours,
  currentTweetCount,
  predictedCenter,
  onOpenPositions,
}: LandingCompassProps) {
  const [history, setHistory] = useState<LandingHistoryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastRequestAt, setLastRequestAt] = useState(0);

  const current = useMemo(
    () => candidates.find((candidate) => candidate.isCenter)
      ?? [...candidates].sort(
        (a, b) => Math.abs((a.min + a.max) / 2 - predictedCenter)
          - Math.abs((b.min + b.max) / 2 - predictedCenter),
      )[0],
    [candidates, predictedCenter],
  );

  const loadHistory = async (showLoading: boolean) => {
    if (showLoading) setLoading(true);
    try {
      const response = await fetch(
        `/api/gist-data?mode=landing-history&market=${encodeURIComponent(marketSlug)}&t=${Date.now()}`,
        { cache: 'no-store', signal: AbortSignal.timeout(10000) },
      );
      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload?.error || '无法读取服务器落点记录');
      }
      setHistory(payload);
      setError(null);
      setLastRequestAt(Date.now());
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '无法读取服务器落点记录');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    let cancelled = false;

    const load = async (showLoading: boolean) => {
      if (showLoading) setLoading(true);
      try {
        const response = await fetch(
            `/api/gist-data?mode=landing-history&market=${encodeURIComponent(marketSlug)}&t=${Date.now()}`,
          { cache: 'no-store', signal: AbortSignal.timeout(10000) },
        );
        const payload = await response.json();
        if (!response.ok) {
          throw new Error(payload?.error || '无法读取服务器落点记录');
        }
        if (!cancelled) {
          setHistory(payload);
          setError(null);
          setLastRequestAt(Date.now());
        }
      } catch (caught) {
        if (!cancelled) {
          setError(caught instanceof Error ? caught.message : '无法读取服务器落点记录');
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    void load(true);
    const timer = window.setInterval(() => void load(false), 60_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [marketSlug]);

  const remote = history?.market;
  const rangeRows = remote?.ranges ?? [];
  const transitions = useMemo(
    () => [...(remote?.transitions ?? [])].sort((a, b) => b.ts - a.ts),
    [remote?.transitions],
  );
  const topRanges = rangeRows.slice(0, 8);
  const totalSamples = remote?.summary.totalSamples ?? 0;
  const totalTransitions = remote?.summary.totalTransitions ?? 0;
  const coveredRanges = new Set(positions.map((position) => position.range));
  const coreRanges = [...new Set([
    ...(current ? [current.range] : []),
    ...rangeRows.slice(0, 3).map((item) => item.range),
  ])];
  const uncovered = coreRanges.filter((range) => !coveredRanges.has(range));
  const stage = stageFor(remainingHours);
  const latestAlert = transitions.find((transition) => transition.alerted);

  const trend = useMemo(() => {
    const samples = remote?.samples ?? [];
    const observedPoints = [
      ...samples.map((sample) => ({
        ts: sample.ts,
        range: sample.range,
        center: sample.center,
      })),
      ...(remote?.transitions ?? []).map((transition) => ({
        ts: transition.ts,
        range: transition.to,
        center: transition.toCenter,
      })),
    ]
      .sort((a, b) => a.ts - b.ts)
      .filter((point, index, points) => (
        index === 0
        || point.range !== points[index - 1].range
        || point.ts - points[index - 1].ts >= 29 * 60_000
      ));
    if (observedPoints.length < 2) return null;

    const width = 640;
    const height = 178;
    const padding = { left: 42, right: 14, top: 18, bottom: 28 };
    const centers = observedPoints.map(
      (point) => point.center ?? rangeMidpoint(point.range) ?? 0,
    );
    const rawMin = Math.min(...centers);
    const rawMax = Math.max(...centers);
    const yMin = Math.floor((rawMin - 8) / ZONE_WIDTH) * ZONE_WIDTH;
    const yMax = Math.ceil((rawMax + 8) / ZONE_WIDTH) * ZONE_WIDTH;
    const spanY = Math.max(ZONE_WIDTH, yMax - yMin);
    const start = observedPoints[0].ts;
    const end = observedPoints[observedPoints.length - 1].ts;
    const spanX = Math.max(1, end - start);
    const x = (ts: number) => padding.left
      + ((ts - start) / spanX) * (width - padding.left - padding.right);
    const y = (center: number) => padding.top
      + ((yMax - center) / spanY) * (height - padding.top - padding.bottom);

    let path = `M ${x(observedPoints[0].ts).toFixed(1)} ${y(centers[0]).toFixed(1)}`;
    for (let index = 1; index < observedPoints.length; index++) {
      path += ` H ${x(observedPoints[index].ts).toFixed(1)} V ${y(centers[index]).toFixed(1)}`;
    }

    const markers = (remote?.transitions ?? []).map((transition) => {
      const center = transition.toCenter ?? rangeMidpoint(transition.to) ?? 0;
      return {
        ...transition,
        x: x(transition.ts),
        y: y(center),
      };
    });

    return { width, height, path, markers, start, end, yMin, yMax };
  }, [remote?.samples, remote?.transitions]);

  if (!current) return null;

  return (
    <section className="rounded-3xl border border-[#e5e5ea] bg-white px-4 py-4 sm:px-5 sm:py-5 shadow-[0_2px_6px_rgba(0,0,0,0.04),0_12px_32px_rgba(0,0,0,0.055)]">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-2xl bg-[#e8f6f3] flex items-center justify-center">
            <MapPinned className="w-5 h-5 text-[#0e9486]" />
          </div>
          <div>
            <h2 className="text-sm font-bold text-[#1d1d1f]">落点变化地图</h2>
            <p className="text-[11px] text-[#86868b] mt-0.5">
              服务器每{history?.sampleMinutes ?? 30}分钟采样，换档立即记录；不依赖当前浏览器是否打开
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void loadHistory(true)}
            className="inline-flex items-center gap-1.5 rounded-full border border-[#d8d8dd] bg-white px-3 py-1.5 text-[10px] font-semibold text-[#6e6e73] hover:border-[#0e9486] hover:text-[#0e9486]"
          >
            <RefreshCw className={`w-3 h-3 ${loading ? 'animate-spin' : ''}`} />
            刷新
          </button>
          <span className="rounded-full bg-[#e8f6f3] px-3 py-1 text-[11px] font-semibold text-[#0e9486]">
            {stage.label}
          </span>
        </div>
      </div>

      <div className="mt-4 rounded-2xl border border-[#bfe7df] bg-[#f3fbf9] p-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[#0e9486]">
              当前模型落点
            </p>
            <div className="mt-1 flex items-baseline gap-3 flex-wrap">
              <p className="text-3xl font-bold text-[#0e9486] font-mono">{current.range}</p>
              <p className="text-[11px] text-[#6e6e73]">
                中心值 ~{predictedCenter} 条 · 模型概率 {current.modelProb.toFixed(1)}%
              </p>
            </div>
            <p className="mt-2 text-[10px] text-[#86868b]">
              当前累计 {currentTweetCount} 条 · 剩余 {remainingHours.toFixed(0)} 小时 · {stage.detail}
            </p>
          </div>
          <div className="grid grid-cols-3 gap-2 min-w-[300px] flex-1 sm:flex-none">
            <div className="rounded-xl bg-white/85 px-3 py-2">
              <p className="text-[9px] text-[#86868b]">已观测覆盖</p>
              <p className="mt-1 text-sm font-bold text-[#1d1d1f] font-mono">
                {remote ? formatDuration(remote.summary.coverageMs) : '—'}
              </p>
            </div>
            <div className="rounded-xl bg-white/85 px-3 py-2">
              <p className="text-[9px] text-[#86868b]">30m采样</p>
              <p className="mt-1 text-sm font-bold text-[#1d1d1f] font-mono">
                {remote ? `${totalSamples}次` : '—'}
              </p>
            </div>
            <div className="rounded-xl bg-white/85 px-3 py-2">
              <p className="text-[9px] text-[#86868b]">实际换档</p>
              <p className="mt-1 text-sm font-bold text-[#1d1d1f] font-mono">
                {remote ? `${totalTransitions}次` : '—'}
              </p>
            </div>
          </div>
        </div>
      </div>

      {error && (
        <div className="mt-3 flex items-start gap-2 rounded-2xl border border-[#f3d7a5] bg-[#fffaf0] px-3 py-2.5 text-[11px] text-[#8a4b0f]">
          <Info className="mt-0.5 w-3.5 h-3.5 shrink-0" />
          <span>
            当前无法读取服务器落点台账：{error}。为避免显示错误统计，浏览器本地记录不会混入频次。
          </span>
        </div>
      )}

      {remote && (
        <>
          <div className="mt-4 grid grid-cols-1 lg:grid-cols-[1.08fr_0.92fr] gap-4">
            <div className="rounded-2xl border border-[#e5e5ea] p-3.5">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <div>
                  <p className="text-xs font-bold text-[#1d1d1f]">各落点真实统计</p>
                  <p className="mt-0.5 text-[10px] text-[#86868b]">
                    采样频次看状态分布，停留时长看实际影响，入选轮次看被模型切换进该区间的次数
                  </p>
                </div>
                <span className="text-[10px] text-[#86868b]">按停留时长排序</span>
              </div>

              <div className="mt-3 hidden sm:grid grid-cols-[82px_1fr_88px_86px] gap-3 px-1 text-[9px] text-[#86868b]">
                <span>落点区间</span>
                <span>30分钟采样频次</span>
                <span className="text-right">实际停留</span>
                <span className="text-right">入选轮次</span>
              </div>
              <div className="mt-1.5 space-y-2">
                {topRanges.map((row) => (
                  <div
                    key={row.range}
                    className={`rounded-xl border px-3 py-2.5 ${
                      row.range === current.range
                        ? 'border-[#8bd0c5] bg-[#f4fbf9]'
                        : 'border-[#ececf0] bg-white'
                    }`}
                  >
                    <div className="grid grid-cols-1 sm:grid-cols-[82px_1fr_88px_86px] gap-2 sm:gap-3 sm:items-center">
                      <div className="flex items-center gap-1.5">
                        <span className="font-mono text-[11px] font-bold text-[#1d1d1f]">{row.range}</span>
                        {row.range === current.range && (
                          <span className="rounded-full bg-[#0e9486] px-1.5 py-0.5 text-[8px] font-bold text-white">
                            当前
                          </span>
                        )}
                      </div>
                      <div>
                        <div className="h-5 overflow-hidden rounded-lg bg-[#f2f2f4]">
                          <div
                            className="flex h-full min-w-[68px] items-center justify-end rounded-lg px-2 text-[9px] font-bold text-[#073f3a] whitespace-nowrap"
                            style={{
                              width: `${Math.max(row.sampleShare, 8)}%`,
                              background: rangeColor(row.sampleShare),
                            }}
                            title={`${row.range}: ${row.sampleCount} 次样本，占 ${row.sampleShare}%`}
                          >
                            {row.sampleCount} 次 · {row.sampleShare.toFixed(1)}%
                          </div>
                        </div>
                      </div>
                      <div className="flex items-baseline justify-between sm:block sm:text-right">
                        <span className="text-[9px] text-[#86868b] sm:hidden">实际停留</span>
                        <span className="font-mono text-[10px] font-semibold text-[#3a3a3c]">
                          {formatDuration(row.dwellMs)}
                        </span>
                        <span className="ml-1 text-[9px] text-[#86868b]">{row.dwellShare.toFixed(0)}%</span>
                      </div>
                      <div className="flex items-baseline justify-between sm:block sm:text-right">
                        <span className="text-[9px] text-[#86868b] sm:hidden">入选轮次</span>
                        <span className="font-mono text-[10px] font-semibold text-[#3a3a3c]">
                          {row.episodes} 轮
                        </span>
                        <span className="ml-1 block text-[9px] text-[#86868b]">
                          最长 {formatDuration(row.longestStayMs)}
                        </span>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <aside className="space-y-3">
              <div className="rounded-2xl border border-[#e5e5ea] bg-[#fafafa] p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-bold text-[#1d1d1f]">落点变化趋势</span>
                  <span className="inline-flex items-center gap-1 text-[9px] text-[#86868b]">
                    <TrendingUp className="w-3 h-3" />
                    服务器真实序列
                  </span>
                </div>

                {trend ? (
                  <div className="mt-3">
                    <svg
                      viewBox={`0 0 ${trend.width} ${trend.height}`}
                      className="w-full h-44"
                      role="img"
                      aria-label="模型落点随时间的阶梯变化趋势"
                    >
                      <line x1="42" x2="626" y1="18" y2="18" stroke="#e5e5ea" strokeDasharray="3 4" />
                      <line x1="42" x2="626" y1="89" y2="89" stroke="#e5e5ea" strokeDasharray="3 4" />
                      <line x1="42" x2="626" y1="160" y2="160" stroke="#e5e5ea" strokeDasharray="3 4" />
                      <text x="34" y="22" textAnchor="end" fontSize="9" fill="#86868b">{trend.yMax}</text>
                      <text x="34" y="93" textAnchor="end" fontSize="9" fill="#86868b">
                        {Math.round((trend.yMax + trend.yMin) / 2)}
                      </text>
                      <text x="34" y="163" textAnchor="end" fontSize="9" fill="#86868b">{trend.yMin}</text>
                      <path
                        d={trend.path}
                        fill="none"
                        stroke="#0e9486"
                        strokeWidth="3"
                        strokeLinejoin="round"
                        strokeLinecap="round"
                      />
                      {trend.markers.map((marker, index) => (
                        <circle
                          key={`${marker.ts}-${marker.to}-${index}`}
                          cx={marker.x}
                          cy={marker.y}
                          r="3"
                          fill={marker.alerted ? '#f59e0b' : '#ffffff'}
                          stroke={marker.alerted ? '#b45309' : '#0e9486'}
                          strokeWidth="2"
                        >
                          <title>
                            {formatDateTime(marker.ts)} {marker.from} → {marker.to}
                          </title>
                        </circle>
                      ))}
                      <text x="42" y="176" fontSize="8" fill="#a1a1a6">{formatDateTime(trend.start)}</text>
                      <text x="626" y="176" fontSize="8" fill="#a1a1a6" textAnchor="end">
                        {formatDateTime(trend.end)}
                      </text>
                    </svg>
                    <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-[9px] text-[#86868b]">
                      <span>纵轴为模型中心值（推文数）</span>
                      <span className="inline-flex items-center gap-1">
                        <span className="h-2 w-2 rounded-full border-2 border-[#0e9486] bg-white" />
                        实际换档
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <span className="h-2 w-2 rounded-full border-2 border-[#b45309] bg-[#f59e0b]" />
                        同时发出TG提醒
                      </span>
                    </div>
                  </div>
                ) : (
                  <div className="mt-3 rounded-xl border border-dashed border-[#d8d8dd] px-3 py-8 text-center text-[11px] text-[#86868b]">
                    {loading ? '正在读取服务器落点序列…' : '样本不足，等待下一轮采样'}
                  </div>
                )}
              </div>

              <div className="rounded-2xl border border-[#e5e5ea] p-3.5">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold text-[#1d1d1f]">最近落点变化</span>
                  <span className="text-[9px] text-[#86868b]">分钟级观测 · 最近 {Math.min(6, transitions.length)} 条</span>
                </div>
                <div className="mt-2 divide-y divide-[#ececf0]">
                  {transitions.slice(0, 6).map((transition, index) => (
                    <div
                      key={`${transition.ts}-${transition.from}-${transition.to}-${index}`}
                      className="flex items-center gap-2 py-2"
                    >
                      <span className="w-[70px] shrink-0 text-[9px] text-[#86868b]">
                        {formatDateTime(transition.ts)}
                      </span>
                      <div className="flex min-w-0 flex-1 items-center gap-1.5 font-mono text-[10px]">
                        <span className="text-[#86868b]">{transition.from}</span>
                        <span className="text-[#c7c7cc]">→</span>
                        <span className="font-bold text-[#0e9486]">{transition.to}</span>
                      </div>
                      {transition.alerted && (
                        <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-[#fff5df] px-1.5 py-0.5 text-[8px] font-semibold text-[#9a570b]">
                          <BellRing className="w-2.5 h-2.5" /> 已提醒
                        </span>
                      )}
                    </div>
                  ))}
                  {transitions.length === 0 && (
                    <p className="py-4 text-center text-[10px] text-[#86868b]">已观测时段内落点尚未换档</p>
                  )}
                </div>
              </div>
            </aside>
          </div>

          <div className="mt-4 grid grid-cols-1 lg:grid-cols-[1fr_auto] gap-3 rounded-2xl border border-[#e5e5ea] p-3.5">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <p className="text-xs font-bold text-[#1d1d1f]">核心区间持仓核对</p>
                <span className="text-[9px] text-[#86868b]">
                  当前落点 + 实际停留时间前三区间
                </span>
                <span className={`ml-auto text-[10px] font-bold ${
                  uncovered.length ? 'text-[#b45309]' : 'text-[#1e8e3e]'
                }`}>
                  已覆盖 {coreRanges.length - uncovered.length}/{coreRanges.length}
                </span>
              </div>
              <div className="mt-2.5 flex flex-wrap gap-2">
                {coreRanges.map((range) => {
                  const held = coveredRanges.has(range);
                  return (
                    <span
                      key={range}
                      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[10px] ${
                        held
                          ? 'border-[#b9dfcf] bg-[#f3fbf7] text-[#176f4b]'
                          : 'border-[#f0d5aa] bg-[#fffaf0] text-[#9a570b]'
                      }`}
                    >
                      {held ? <CircleCheck className="w-3 h-3" /> : <CircleDashed className="w-3 h-3" />}
                      <span className="font-mono font-semibold">{range}</span>
                      {held ? '已覆盖' : '未覆盖'}
                    </span>
                  );
                })}
              </div>
              {remainingHours <= 24 && uncovered.length > 0 && (
                <p className="mt-2 text-[10px] text-[#9a570b]">
                  终局阶段仍未覆盖：{uncovered.join('、')}
                </p>
              )}
            </div>
            <button
              type="button"
              onClick={onOpenPositions}
              className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-[#d8d8dd] bg-white px-4 py-2 text-[11px] font-semibold text-[#3a3a3c] hover:border-[#0e9486] hover:text-[#0e9486]"
            >
              <BriefcaseBusiness className="w-3.5 h-3.5" />
              检查持仓
            </button>
          </div>

          <div className="mt-3 flex flex-wrap items-start justify-between gap-2 border-t border-[#ececf0] pt-2.5 text-[9px] leading-relaxed text-[#86868b]">
            <p className="max-w-4xl">
              真实统计仅覆盖服务器有操作日志的时段：{formatDateTime(remote.coverageStart)} 起。
              一次样本对应当前单一落点；“停留”按连续状态时长计算，“入选轮次”按落点实际切入该区间计数。
              最终只会有一个结算落点。
            </p>
            <span className="inline-flex shrink-0 items-center gap-1">
              <Clock className="w-3 h-3" />
              {lastRequestAt ? `上次刷新 ${formatTime(lastRequestAt)}` : '正在同步'}
            </span>
          </div>
        </>
      )}

      {!remote && loading && !error && (
        <div className="mt-4 rounded-2xl border border-dashed border-[#d8d8dd] px-4 py-10 text-center text-xs text-[#86868b]">
          正在读取服务器落点台账…
        </div>
      )}

      {!remote && !loading && error && (
        <div className="mt-4 rounded-2xl border border-dashed border-[#f0d5aa] bg-[#fffaf0] px-4 py-6 text-center text-[11px] text-[#8a4b0f]">
          服务器历史尚未接通；当前实时落点仍可使用，但不能据此计算准确频次。
        </div>
      )}

      {latestAlert && (
        <p className="mt-2 text-[9px] text-[#9a570b]">
          最近一次已触发中心落点 Telegram 提醒：{formatDateTime(latestAlert.ts)} · {latestAlert.to}
        </p>
      )}
    </section>
  );
}
