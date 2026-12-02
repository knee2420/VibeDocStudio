import { create } from "zustand";

import type { AssetSource } from "./assetVariants";

/**
 * N6 넛지 (사회적 규범 · 기준점) 의 재료 — 템플릿(에셋)이 실제로 몇 번 쓰였는지.
 *
 * 세금 편지 실험("주민 90%가 이미 냈다")처럼 "남들은 이렇게 했다"가 고민을 줄인다.
 * 단, 선스타인의 조건: 지어낸 숫자는 넛지가 아니라 조작이다 → 이 작업 공간에서 실제로 넣은 횟수만 센다.
 */
const KEY = "vds.asset-usage.v1";

export const assetUsageKey = (source: AssetSource): string =>
  source.type === "block" ? `block:${source.blockKind}` : `section:${source.section.id}`;

function load(): Record<string, number> {
  try {
    return JSON.parse(localStorage.getItem(KEY) ?? "{}") as Record<string, number>;
  } catch {
    return {};
  }
}

interface AssetUsageState {
  counts: Record<string, number>;
  record: (source: AssetSource) => void;
}

export const useAssetUsageStore = create<AssetUsageState>((set, get) => ({
  counts: load(),
  record: (source) => {
    const k = assetUsageKey(source);
    const counts = { ...get().counts, [k]: (get().counts[k] ?? 0) + 1 };
    set({ counts });
    try {
      localStorage.setItem(KEY, JSON.stringify(counts));
    } catch {
      /* 저장 못 해도 이번 세션은 센다 */
    }
  },
}));
