import { useEffect, useMemo, useState } from 'react';
import { BriefcaseBusiness, CircleCheck, CircleDashed, Compass, ScanSearch } from 'lucide-react';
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
  candidates: Candidate[];
  positions: Position[];
  remainingHours: number;
  currentTweetCount: number;
  predictedCenter: number;
  onOpenPositions: () => void;
}

function stageFor(remainingHours: number) {
  if (remainingHours > 72) {
    return { label: '扩散观察', detail: '保留较宽候选带', color: '#0071e3', soft: '#e8f1fd' };
  }
  if (remainingHours > 36) {
    return { label: '候选收窄', detail: '模型开始集中', color: '#0e9486', soft: '#e8f6f3' };
  }
  if (remainingHours > 12) {
    return { label: '核心锁定', detail: '重点核对持仓覆盖', color: '#b45309', soft: '#fdf3e3' };
  }
  return { label: '终局确认', detail: '只剩最后检查', color: '#c92a2a', soft: '#fdf0f0' };
}

export default function LandingCompass({
  candidates,
  positions,
  remainingHours,
  currentTweetCount,
  predictedCenter,
  onOpenPositions,
}: LandingCompassProps) {
  const stage = stageFor(remainingHours);
  const ranked = useMemo(
    () => [...candidates]
      .filter((candidate) => candidate.modelProb > 0)
      .sort((a, b) => b.modelProb - a.modelProb)
      .slice(0, remainingHours <= 24 ? 3 : 5),
    [candidates, remainingHours],
  );
  const display = useMemo(
    () => [...ranked].sort((a, b) => a.min - b.min),
    [ranked],
  );
  const [pulseIndex, setPulseIndex] = useState(0);

  useEffect(() => {
    if (display.length < 2) return;
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    if (reduced) return;
    const timer = window.setInterval(() => {
      setPulseIndex((index) => (index + 1) % display.length);
    }, 1900);
    return () => window.clearInterval(timer);
  }, [display.length]);

  useEffect(() => {
    if (pulseIndex >= display.length) setPulseIndex(0);
  }, [display.length, pulseIndex]);

  const heldRanges = new Set(positions.map((position) => position.range));
  const core = display.slice(0, 3);
  const covered = core.filter((candidate) => heldRanges.has(candidate.range));
  const uncovered = core.filter((candidate) => !heldRanges.has(candidate.range));
  const topCoverage = ranked.reduce((sum, candidate) => sum + candidate.modelProb, 0);

  if (display.length === 0) return null;

  return (
    <section className="rounded-3xl border border-[#e5e5ea] bg-white px-4 py-4 sm:px-5 sm:py-5 shadow-[0_2px_6px_rgba(0,0,0,0.04),0_12px_32px_rgba(0,0,0,0.055)]">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-center gap-3">
          <div
            className="w-10 h-10 rounded-2xl flex items-center justify-center"
            style={{ background: stage.soft }}
          >
            <Compass className="w-5 h-5" style={{ color: stage.color }} />
          </div>
          <div>
            <h2 className="text-sm font-bold text-[#1d1d1f]">最终落点罗盘</h2>
            <p className="text-[11px] text-[#86868b] mt-0.5">
              {stage.detail} · 候选区间按模型概率循环示意
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <span
            className="rounded-full px-3 py-1 text-[11px] font-semibold"
            style={{ color: stage.color, background: stage.soft }}
          >
            {stage.label}
          </span>
          <span className="rounded-full bg-[#f2f2f4] px-3 py-1 text-[11px] text-[#6e6e73]">
            前三覆盖 {topCoverage.toFixed(0)}%
          </span>
        </div>
      </div>

      <div className="mt-4 grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_230px] gap-4 items-stretch">
        <div>
          <div className="relative flex h-20 items-end gap-1 rounded-2xl bg-[#f7f8fa] border border-[#ececf0] px-2.5 pt-3 pb-2 overflow-hidden">
            <div className="absolute top-2 left-3 text-[9px] font-semibold uppercase tracking-[0.12em] text-[#a1a1a6]">
              概率浓度
            </div>
            {display.map((candidate, index) => {
              const active = index === pulseIndex;
              const height = Math.max(18, Math.min(92, candidate.modelProb * 2.4));
              return (
                <button
                  key={candidate.range}
                  type="button"
                  onClick={() => setPulseIndex(index)}
                  className="relative flex-1 min-w-0 h-full flex flex-col justify-end items-center group"
                  title={`${candidate.range} · 模型 ${candidate.modelProb.toFixed(1)}%`}
                >
                  <span
                    className={`absolute w-2.5 h-2.5 rounded-full border-2 border-white shadow-md transition-all duration-700 ${
                      active ? 'opacity-100 -translate-y-1' : 'opacity-0 translate-y-2'
                    }`}
                    style={{
                      bottom: `calc(${height}% + 5px)`,
                      background: candidate.isCenter ? '#1e8e3e' : '#0e9486',
                    }}
                  />
                  <span
                    className="w-full max-w-[54px] rounded-t-lg transition-all duration-700"
                    style={{
                      height: `${height}%`,
                      background: candidate.isCenter ? '#1e8e3e' : active ? '#0e9486' : '#a8ddd4',
                      opacity: active ? 1 : 0.72,
                    }}
                  />
                </button>
              );
            })}
          </div>
          <div className="grid gap-1 mt-2" style={{ gridTemplateColumns: `repeat(${display.length}, minmax(0,1fr))` }}>
            {display.map((candidate, index) => (
              <button
                type="button"
                key={candidate.range}
                onClick={() => setPulseIndex(index)}
                className={`rounded-xl px-1 py-1.5 text-center transition-colors ${
                  index === pulseIndex ? 'bg-[#e8f6f3]' : 'hover:bg-[#f7f8fa]'
                }`}
              >
                <span className={`block text-[10px] font-bold font-mono ${
                  candidate.isCenter ? 'text-[#1e8e3e]' : 'text-[#3a3a3c]'
                }`}>
                  {candidate.range}
                </span>
                <span className="block text-[9px] text-[#86868b] mt-0.5">
                  {candidate.modelProb.toFixed(1)}%
                </span>
              </button>
            ))}
          </div>
        </div>

        <aside className="rounded-2xl border border-[#e5e5ea] bg-[#fafafa] p-3.5">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold text-[#3a3a3c]">持仓覆盖检查</span>
            <span className={`text-[10px] font-bold ${uncovered.length ? 'text-[#b45309]' : 'text-[#1e8e3e]'}`}>
              {covered.length}/{core.length}
            </span>
          </div>
          <div className="mt-2.5 space-y-1.5">
            {core.map((candidate) => {
              const held = heldRanges.has(candidate.range);
              return (
                <div key={candidate.range} className="flex items-center justify-between gap-2 text-[11px]">
                  <span className="font-mono text-[#3a3a3c]">{candidate.range}</span>
                  <span className={`inline-flex items-center gap-1 font-semibold ${held ? 'text-[#1e8e3e]' : 'text-[#86868b]'}`}>
                    {held ? <CircleCheck className="w-3 h-3" /> : <CircleDashed className="w-3 h-3" />}
                    {held ? '已覆盖' : '未覆盖'}
                  </span>
                </div>
              );
            })}
          </div>
          <p className="mt-3 text-[10px] leading-relaxed text-[#86868b]">
            当前 {currentTweetCount} 条，落点中心 ~{predictedCenter}。覆盖只比较你手动登记的当前期持仓。
          </p>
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
              终局阶段仍有核心区间未覆盖：{uncovered.map((item) => item.range).join('、')}
            </p>
          )}
        </aside>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-[9px] text-[#a1a1a6]">
        <span className="inline-flex items-center gap-1"><ScanSearch className="w-3 h-3" />概率来自当前模型，不是未来实际路径</span>
        <span>绿柱 = 当前中心区间</span>
        <span>价格采用最新买价</span>
      </div>
    </section>
  );
}
