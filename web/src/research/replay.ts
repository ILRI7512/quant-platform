export const FRAMES = ["M1", "M5", "M15", "H1", "H4"] as const;
export type Frame = (typeof FRAMES)[number];
const MINUTE = 60_000;
export const SPAN: Record<Frame, number> = {
  M1: MINUTE, M5: 5 * MINUTE, M15: 15 * MINUTE, H1: 60 * MINUTE, H4: 240 * MINUTE,
};

export type Bar = {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  path: string;
  index: number;
};

export type Snapshot = {
  kind: "demo" | "snapshot";
  from: number;
  to: number;
  sha256: string;
  series: Record<Frame, { revision: number; rows: Bar[] }>;
};

function parse(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    throw new Error("快照 JSON 无法解析，请检查文件是否被截断。");
  }
}

function fields(value: unknown, keys: readonly string[]): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value) &&
    Object.keys(value).length === keys.length && keys.every((key) => Object.hasOwn(value, key));
}

function integer(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

async function verifyPayload(payload: string, sha256: string) {
  if (!globalThis.crypto?.subtle) {
    throw new Error("当前环境无法验证 SHA-256 摘要，请通过 localhost 或 HTTPS 打开。");
  }
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(payload));
  const hex = Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, "0")).join("");
  if (hex !== sha256) throw new Error("快照 SHA-256 摘要不一致，请重新导出。");
}

function decodeSeries(value: unknown, frame: Frame, from: number, to: number) {
  if (!fields(value, ["revision", "rows"]) || !integer(value.revision) || value.revision < 1 ||
      !Array.isArray(value.rows)) {
    throw new Error(`${frame} 的修订号或行情列表无效。`);
  }
  const span = SPAN[frame];
  if (frame === "M1" && value.rows.length === 0) throw new Error("M1 缺少已收盘的行情。");
  if (value.rows.length > (to - from) / span) throw new Error(`${frame} 行数超过时间窗口容量。`);

  const rows: Bar[] = [];
  for (const row of value.rows) {
    const label = `${frame} 第 ${rows.length + 1} 行`;
    if (!Array.isArray(row) || row.length !== 8) throw new Error(`${label}字段数量错误。`);
    const [time, open, high, low, close, volume, path, index] = row;
    const previous = rows.at(-1);
    if (!integer(time) || time % span !== 0 || time < from || time + span > to) {
      throw new Error(`${label}时间未对齐或超出窗口。`);
    }
    if (previous && time <= previous.time) throw new Error(`${label}时间重复或顺序错误。`);
    if (![open, high, low, close].every((price) => Number.isFinite(price) && price > 0) ||
        low > Math.min(open, close) || high < Math.max(open, close)) {
      throw new Error(`${label}开高低收价格无效。`);
    }
    if (!integer(volume)) throw new Error(`${label}报价次数无效。`);

    // A snapshot contains a contiguous slice of each monthly partition, even across clock gaps.
    const date = new Date(time);
    const month = date.toISOString().slice(0, 7);
    const base = `v1/${month.slice(0, 4)}/${month}.g`;
    const monthStart = Date.UTC(date.getUTCFullYear(), date.getUTCMonth());
    if (typeof path !== "string" || !path.startsWith(base) ||
        !/^(?!0000\.)(?:\d{4}|[1-9]\d{4,})\.parquet$/.test(path.slice(base.length))) {
      throw new Error(`${label}来源分区路径无效。`);
    }
    // Only slots opening before the selected window can precede the first exported row.
    const maxFirstIndex = Math.max(0, Math.ceil((from - monthStart) / span));
    if (!integer(index) || (previous && previous.time >= monthStart
      ? path !== previous.path || index !== previous.index + 1
      : index > maxFirstIndex)) {
      throw new Error(`${label}来源行号或分区版本不连续。`);
    }
    rows.push({ time, open, high, low, close, volume, path, index });
  }
  return { revision: value.revision, rows };
}

export async function decodeSnapshot(text: string): Promise<Snapshot> {
  const envelope = parse(text);
  if (!fields(envelope, ["sha256", "payload"]) || typeof envelope.payload !== "string" ||
      typeof envelope.sha256 !== "string" || !/^[a-f0-9]{64}$/.test(envelope.sha256)) {
    throw new Error("快照文件格式或 SHA-256 摘要无效。");
  }
  await verifyPayload(envelope.payload, envelope.sha256);
  const payload = parse(envelope.payload);
  if (!fields(payload, ["version", "symbol", "kind", "from", "to", "series"]) ||
      payload.version !== 1 || payload.symbol !== "XAUUSDm" ||
      (payload.kind !== "demo" && payload.kind !== "snapshot")) {
    throw new Error("仅支持 XAUUSDm 第 1 版离线快照或演示数据。");
  }
  const { from, to, kind } = payload;
  if (!integer(from) || !integer(to) || from % MINUTE !== 0 || to % MINUTE !== 0 ||
      from >= to || to > Date.UTC(10000, 0, 1) || to - from > 31 * 86_400_000) {
    throw new Error("快照时间范围无效，起止须按整分钟对齐，跨度最多 31 天。");
  }
  if (!fields(payload.series, FRAMES)) throw new Error("快照须包含 M1、M5、M15、H1、H4 五个周期。");
  const series = {} as Snapshot["series"];
  for (const frame of FRAMES) series[frame] = decodeSeries(payload.series[frame], frame, from, to);
  return { from, to, kind, series, sha256: envelope.sha256 };
}

function closedBoundary(data: Snapshot, span: number, asOf: number) {
  const clock = Number.isFinite(asOf) ? Math.min(asOf, data.to) : data.from;
  return Math.floor(clock / span) * span;
}

export function visibleBars(data: Snapshot, frame: Frame, asOf: number): Bar[] {
  const rows = data.series[frame].rows;
  const end = closedBoundary(data, SPAN[frame], asOf);
  // The first open at or after this boundary belongs to an unfinished bar.
  let left = 0;
  let right = rows.length;
  while (left < right) {
    const mid = Math.floor((left + right) / 2);
    if (rows[mid]!.time < end) left = mid + 1;
    else right = mid;
  }
  return rows.slice(0, left);
}

/** Missing complete time slots, without a trading calendar or any inference about market hours. */
export function gaps(data: Snapshot, frame: Frame, asOf: number) {
  const span = SPAN[frame];
  const end = closedBoundary(data, span, asOf);
  let from = Math.ceil(data.from / span) * span;
  const result: { from: number; to: number; count: number }[] = [];
  for (const { time } of data.series[frame].rows) {
    if (time >= end) break;
    if (time > from) result.push({ from, to: time, count: (time - from) / span });
    from = time + span;
  }
  if (end > from) result.push({ from, to: end, count: (end - from) / span });
  return result;
}
