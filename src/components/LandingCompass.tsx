import { useEffect, useMemo, useState } from 'react';
import { BriefcaseBusiness, CircleCheck, CircleDashed, MapPinned, TrendingUp } from 'lucide-react';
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

interface LandingSample {
  ts: number;
  range: string;
  center: number;
}

type LandingHistory = Record<string, LandingSample[]>;

const STORAGE_KEY = 'musk_landing_history_v2';
const SAMPLE_INTERVAL_MS = 30 * 60 * 1000;

function loadHistory(): LandingHistory {
  try {
    const parsed = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}');
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function saveHistory(history: LandingHistory) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(history));
  } catch {
    /* History collection must not break the dashboard. */
  }
}

function stageFor(remainingHours: number) {
  if (remainingHours > 72) return { label: '早期观察', detail: '落点仍可能多次迁移' };
  if (remainingHours > 36) return { label: '收敛阶段', detail: '开始关注高频落点' };
  if (remainingHours > 12) return { label: '核心锁定', detail: '重点核对持仓覆盖' };
  return { label: '终局确认', detail: '最终结果仍以结算为准' };
}

function formatTime(ts: number) {
  return new Date(ts).toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

export default function LandingCompass({
  marketSlug,
  marketStartDate,
  candidates,
  positions,
  remainingHours,
  currentTweetCount,
  predictedCenter,
  onOpenPositions,
}: LandingCompassProps) {
  const [history, setHistory] = useState<LandingHistory>(loadHistory);
  const current = useMemo(
    () => candidates.find((candidate) => candidate.isCenter)
      ?? [...candidates].sort(
        (a, b) => Math.abs((a.min + a.max) / 2 - predictedCenter)
          - Math.abs((b.min + b.max) / 2 - predictedCenter),
      )[0],
    [candidates, predictedCenter],
  );
  const marketHistory = history[marketSlug] ?? [];

  useEffect(() => {
    if (!current) return;
    setHistory((previous) => {
      const samples = previous[marketSlug] ?? [];
      const last = samples[samples.length - 1];
      const now = Date.now();
      if (last && last.range === current.range && now - last.ts < SAMPLE_INTERVAL_MS) {
        return previous;
      }
      const periodStart = marketStartDate ? new Date(marketStartDate).getTime() : 0;
      const nextSamples = [
        ...samples,
        { ts: now, range: current.range, center: predictedCenter },
      ]
        .filter((sample) => !periodStart || sample.ts >= periodStart)
        .slice(-2016);
      const next = { ...previous, [marketSlug]: nextSamples };
      saveHistory(next);
      return next;
    });
  }, [marketSlug, marketStartDate, current, predictedCenter]);

  const frequency = useMemo(() => {
    const counts = new Map<string, number>();
    for (const sample of marketHistory) {
      counts.set(sample.range, (counts.get(sample.range) || 0) + 1);
    }
    if (counts.size === 0 && current) counts.set(current.range, 1);
    return [...counts.entries()]
      .map(([range, count]) => ({ range, count }))
      .sort((a, b) => b.count - a.count || a.range.localeCompare(b.range));
  }, [marketHistory, current]);

  const maxCount = Math.max(...frequency.map((item) => item.count), 1);
  const totalSamples = Math.max(1, frequency.reduce((sum, item) => sum + item.count, 0));
  const topFrequency = frequency.slice(0, 6);
  const coveredRanges = new Set(
    positions
      .filter((position) => position.marketSlug === marketSlug)
      .map((position) => position.range),
  );
  const coreRanges = [...new Set([
    ...(current ? [current.range] : []),
    ...frequency.slice(0, 3).map((item) => item.range),
  ])];
  const uncovered = coreRanges.filter((range) => !coveredRanges.has(range));
  const stage = stageFor(remainingHours);

  const trendRows = useMemo(() => {
    return [...topFrequency]
      .sort((a, b) => {
        const rowA = candidates.find((candidate) => candidate.range === a.range);
        const rowB = candidates.find((candidate) => candidate.range === b.range);
        return (rowA?.min ?? 0) - (rowB?.min ?? 0);
      });
  }, [topFrequency, candidates]);

  const trendSlots = useMemo(() => {
    const now = Date.now();
    const bucketMs = 3 * 3600000;
    const endBucket = Math.floor(now / bucketMs);
    return Array.from({ length: 24 }, (_, index) => {
      const bucket = endBucket - 23 + index;
      return { start: bucket * bucketMs, end: (bucket + 1) * bucketMs };
    });
  }, [marketHistory.length]);

  const latestChange = useMemo(() => {
    for (let index = marketHistory.length - 1; index > 0; index--) {
      if (marketHistory[index].range !== marketHistory[index - 1].range) {
        return {
          from: marketHistory[index - 1].range,
          to: marketHistory[index].range,
          ts: marketHistory[index].ts,
        };
      }
    }
    return null;
  }, [marketHistory]);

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
              每个时间点只取一个模型落点；每30分钟采样，落点变化时立即记录
            </p>
          </div>
        </div>
        <span className="rounded-full bg-[#e8f6f3] px-3 py-1 text-[11px] font-semibold text-[#0e9486]">
          {stage.label}
        </span>
      </div>

      <div className="mt-4 grid grid-cols-1 lg:grid-cols-[1.25fr_1fr] gap-4">
        <div className="space-y-3">
          <div className="rounded-2xl border border-[#bfe7df] bg-[#f3fbf9] p-4">
            <div className="flex items-start justify-between gap-3">
              <div>
                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[#0e9486]">
                  当前落点区间
                </p>
                <p className="mt-1 text-3xl font-bold text-[#0e9486] font-mono">{current.range}</p>
                <p className="mt-1 text-[11px] text-[#6e6e73]">
                  中心值 ~{predictedCenter} 条 · 模型概率 {current.modelProb.toFixed(1)}%
                </p>
              </div>
              <div className="text-right">
                <p className="text-[10px] text-[#86868b]">剩余</p>
                <p className="mt-1 text-lg font-bold text-[#1d1d1f] font-mono">{remainingHours.toFixed(0)}h</p>
                <p className="mt-1 text-[10px] text-[#86868b]">{stage.detail}</p>
              </div>
            </div>
            <p className="mt-3 text-[10px] text-[#86868b]">
              当前累计 {currentTweetCount} 条。最终只会有一个结算落点，预测仍会随新推文变化。
            </p>
          </div>

          <div>
            <div className="flex items-center justify-between">
              <p className="text-[11px] font-semibold text-[#3a3a3c]">各落点出现频次</p>
              <span className="text-[10px] text-[#86868b]">共 {totalSamples} 次采样</span>
            </div>
            <div className="mt-2 space-y-1.5">
              {topFrequency.map((item) => {
                const share = item.count / totalSamples * 100;
                const opacity = 0.14 + (item.count / maxCount) * 0.7;
                return (
                  <div
                    key={item.range}
                    className={`relative overflow-hidden rounded-xl border px-3 py-2 ${
                      item.range === current.range ? 'border-[#0e9486]' : 'border-[#e5e5ea]'
                    }`}
                  >
                    <div
                      className="absolute inset-0"
                      style={{ background: `rgba(14,148,134,${opacity})` }}
                    />
                    <div className="relative flex items-center justify-between text-[11px]">
                      <span className={`font-mono font-bold ${
                        item.range === current.range ? 'text-[#075e56]' : 'text-[#3a3a3c]'
                      }`}>
                        {item.range}
                        {item.range === current.range && (
                          <span className="ml-2 rounded-full bg-white/80 px-1.5 py-0.5 text-[9px] text-[#0e9486]">当前</span>
                        )}
                      </span>
                      <span className="text-[#3a3a3c] font-semibold">
                        {item.count} 次 · {share.toFixed(0)}%
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </div>

        <aside className="rounded-2xl border border-[#e5e5ea] bg-[#fafafa] p-3.5">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold text-[#3a3a3c]">落点变化趋势</span>
            <span className="inline-flex items-center gap-1 text-[10px] text-[#86868b]">
              <TrendingUp className="w-3 h-3" /> 最近72h
            </span>
          </div>
          <div className="mt-2.5 space-y-1.5">
            {trendRows.map((item) => (
              <div key={item.range} className="flex items-center gap-2">
                <span className="w-[62px] shrink-0 font-mono text-[9px] text-[#6e6e73]">{item.range}</span>
                <div className="grid flex-1 gap-[2px]" style={{ gridTemplateColumns: 'repeat(24, minmax(0,1fr))' }}>
                  {trendSlots.map((slot, slotIndex) => {
                    const sample = [...marketHistory]
                      .reverse()
                      .find((point) => point.ts >= slot.start && point.ts < slot.end);
                    const active = sample?.range === item.range;
                    return (
                      <span
                        key={`${item.range}-${slotIndex}`}
                        className="h-2.5 rounded-[2px]"
                        style={{
                          background: active
                            ? item.range === current.range ? 'rgba(14,148,134,.95)' : 'rgba(14,148,134,.55)'
                            : '#ececf0',
                        }}
                      />
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
          <div className="mt-1 flex justify-between pl-[70px] text-[8px] text-[#a1a1a6]">
            <span>72h前</span><span>48h</span><span>24h</span><span>现在</span>
          </div>
          {latestChange && (
            <p className="mt-2 text-[10px] text-[#6e6e73]">
              最近变化：{latestChange.from} → {latestChange.to} · {formatTime(latestChange.ts)}
            </p>
          )}

          <div className="mt-3 border-t border-[#e5e5ea] pt-3">
            <div className="flex items-center justify-between">
              <span className="text-[11px] font-semibold text-[#3a3a3c]">核心区间持仓</span>
              <span className={`text-[10px] font-bold ${uncovered.length ? 'text-[#b45309]' : 'text-[#1e8e3e]'}`}>
                {coreRanges.length - uncovered.length}/{coreRanges.length}
              </span>
            </div>
            <div className="mt-2 space-y-1.5">
              {coreRanges.map((range) => {
                const held = coveredRanges.has(range);
                return (
                  <div key={range} className="flex items-center justify-between gap-2 text-[10px]">
                    <span className="font-mono text-[#3a3a3c]">{range}</span>
                    <span className={`inline-flex items-center gap-1 font-semibold ${held ? 'text-[#1e8e3e]' : 'text-[#86868b]'}`}>
                      {held ? <CircleCheck className="w-3 h-3" /> : <CircleDashed className="w-3 h-3" />}
                      {held ? '已覆盖' : '未覆盖'}
                    </span>
                  </div>
                );
              })}
            </div>
            <button
              type="button"
              onClick={onOpenPositions}
              className="mt-3 w-full inline-flex items-center justify-center gap-1.5 rounded-xl bg-white border border-[#d8d8dd] py-2 text-[11px] font-semibold text-[#3a3a3c] hover:border-[#0e9486] hover:text-[#0e9486]"
            >
              <BriefcaseBusiness className="w-3.5 h-3.5" />
              检查持仓
            </button>
            {remainingHours <= 24 && uncovered.length > 0 && (
              <p className="mt-2 text-[10px] leading-relaxed text-[#b45309]">
                终局阶段仍未覆盖：{uncovered.join('、')}
              </p>
            )}
          </div>
        </aside>
      </div>

      <p className="mt-3 text-[9px] leading-relaxed text-[#a1a1a6]">
        频次是每次采样时模型当时的单一落点，不是把概率重复计算；新版本上线前的历史不会回溯补造。
      </p>
    </section>
  );
}
