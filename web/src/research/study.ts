import { score, type Prediction } from "./prediction";

type Costs = Record<"spread" | "slippage" | "commission" | "swap", number>;
type Event = {
  time_ms: number;
  exit_ms: number;
  p_up: number;
  status: string;
  entry_open: number | null;
  exit_open: number | null;
  gross: number | null;
  net: number | null;
  double_net: number | null;
};
export type Backtest = {
  events: Event[];
  counts: Record<string, number>;
  costs: Costs;
  cost_totals: Costs;
  threshold: number;
  gross: number | null;
  net: number | null;
  double_net: number | null;
  max_drawdown: number | null;
  double_max_drawdown: number | null;
  signal_n: number;
  trade_n: number;
  unresolved_n: number;
  unavailable_n: number;
  below_threshold_n: number;
  prediction_n: number;
};
export type Series = {
  horizon: number;
  predictions: Prediction[];
  folds: {
    start_ms: number; end_ms: number;
    train_n: number; calibration_n: number;
    calibration_start_ms: number; holdout: boolean;
  }[];
  backtest: Backtest;
};
export type Study = {
  version: string; model: string; source_sha256: string; sha256: string;
  from: number; to: number; synthetic: boolean; series: Series[];
};

export function availableStudy(study: Study, digest: string, demo: boolean) {
  return demo && study.synthetic && study.sha256 === digest ? study : null;
}

export function report(study: Study, from: number, time: number) {
  if (from !== study.from || time !== study.to) {
    throw Error("查看完整样本后才能导出回测。");
  }
  return {
    ...study,
    assumptions: {
      data: "synthetic M1, known fixture intervals only",
      units: "one unit, hypothetical midpoint; costs in round-trip price units",
      outcome: "close(t+h)/close(t)-1; unchanged counts as non-up",
      fills: "open(t) and open(t+h), confirmed after close; no overlap",
      evaluation: "36h initial fit, 12h calibration, four 12h rolling tests, last held out",
      admission: false,
    },
    series: study.series.map(s => ({
      ...s,
      scores: score(s.predictions),
      foldScores: s.folds.map((_, i) => score(s.predictions.filter(p => p.fold === i))),
    })),
  };
}
