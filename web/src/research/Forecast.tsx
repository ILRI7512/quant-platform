import { useEffect, useState } from "react";
import { Button } from "./Controls";
import { Icon } from "./Icons";
import { formatUTC } from "./clock";
import { asOf, score, type Prediction } from "./prediction";
import type { Series, Study } from "./study";

export const percent = (x: number | null, digits=1) =>
  x == null ? "—" : (100*x).toFixed(digits)+"%";
const rate = (n: number | null) => n == null ? "—" : (n>0?"+":"")+percent(n,3);
const short = (time: number) => formatUTC(time).slice(5);

function result(p: Prediction) {
  if (p.status==="unavailable") return "样本不足";
  if (p.status==="gap") return "跨越缺口";
  return p.status==="settled" ? rate(p.actual) : "待到期";
}

export function QuickView({study,time,open}: {study:Study;time:number;open:()=>void}) {
  return <Button className="forecast-quick" onClick={open} aria-label="查看三期限预测">
    <Icon name="line"/>上涨概率
    {study.series.map(s=>{
      const p=s.predictions.find(r=>r.time_ms===time);
      return <span key={s.horizon}>{s.horizon} 分<b>{percent(p?.p_up??null)}</b></span>;
    })}<Icon name="right" size={13}/>
  </Button>;
}

function Horizon({horizon, row, chosen, onSelect, time, until, focus}:{
  horizon:number;row:Prediction|undefined;chosen:boolean;onSelect:()=>void;
  time:number;until:number;focus:(t:number)=>void;
}) {
  const value = row?.p_up ?? null;
  return <section className={"panel horizon"+(chosen?" chosen":"")}>
    <Button className="horizon-pick" onClick={onSelect} aria-pressed={chosen}>
      <strong>{horizon} 分钟</strong>
      <small>{row ? "到期 "+short(row.due_ms) : "暂无预测"}</small>
    </Button>
    <div className="prob"><div><b>{percent(value)}</b><small>上涨概率</small></div>
      <div><small>训练基准</small><span>{percent(row?.base_p??null)}</span></div>
    </div>
    <div className="meter"><span style={{width:percent(value??0,3)}}/></div>
    <div className="quantiles">
      {(["p10","p50","p90"] as const).map(k=>
        <span key={k}><small>{k.toUpperCase()}</small>{rate(row?.[k]??null)}</span>)}
    </div>
    <div className="outcome"><small>实际收益</small>
      {row && row.due_ms>time && row.due_ms<=until && value!=null ?
        <Button className="text-button" onClick={()=>focus(row.due_ms)}>回放至到期 <Icon name="right" size={14}/></Button>
        : <strong>{row ? result(row) : "—"}</strong>}
    </div>
    <small className="method">{value==null ? "尚无可用特征或模型" :
      row?.fallback?"样本稀疏 · 使用训练基准":row?.calibrated?"独立校准 · 原始 "+percent(row.raw_p):"校准样本不足 · 使用原始概率"}
      {row?.purged && " · 跨段不评分"}</small>
  </section>;
}

function Scorecard({rows,horizon}: {rows:Prediction[];horizon:number}) {
  const s=score(rows);
  return <section className="panel scores">
    <div className="qp-heading"><strong>样本外评估 · {horizon} 分钟</strong><small>已评分 {s.scored} / {s.total}</small></div>
    <table><thead><tr><th>评估指标</th><th>分组模型</th><th>训练基准</th></tr></thead>
      <tbody>
        <tr><td>Brier 分数 ↓</td><td>{s.model.brier?.toFixed(4)??"—"}</td><td>{s.baseline.brier?.toFixed(4)??"—"}</td></tr>
        <tr><td>方向准确率</td><td>{percent(s.model.accuracy)}</td><td>{percent(s.baseline.accuracy)}</td></tr>
        <tr><td>80% 区间覆盖率</td><td>{percent(s.model.coverage)}</td><td>{percent(s.baseline.coverage)}</td></tr>
        <tr><td>区间平均宽度</td><td>{percent(s.model.width,3)}</td><td>{percent(s.baseline.width,3)}</td></tr>
      </tbody>
    </table>
    <div className="notes">待到期 {s.pending} · 缺口 {s.gap} · 样本不足 {s.unavailable} · 跨段剔除 {s.purged} · 异常 {s.invalid}
      <br/>有效项中平价 {s.flat} · 回退基准 {s.fallback}。平价计为未上涨。</div>
    <details><summary>概率校准对照</summary>
      <table><thead><tr><th>预测分组</th><th>样本</th><th>均值</th><th>实际上涨率</th></tr></thead>
      <tbody>{s.model.bins.map(b=><tr key={b.lo}><td>{percent(b.lo,0)}–{percent(b.hi,0)}</td>
        <td>{b.count}</td><td>{percent(b.meanP)}</td><td>{percent(b.frequency)}</td></tr>)}</tbody></table>
    </details>
  </section>;
}

type ForecastProps = {
  study: Study; time:number; from:number; to:number;
  selected:Series; select:(h:number)=>void; seek:(time:number)=>void;
};

export function Forecast({study,time,from,to,selected,select,seek}: ForecastProps) {
  const [pin, hold]=useState<number>();
  const [fold, setFold]=useState(-1);
  const fixed=pin!==undefined && pin<=time && pin>=from;
  const at=fixed?pin:time;
  const rows=asOf(selected.predictions,time,from);
  const choices=selected.folds.filter(f=>f.start_ms<=time && (f.holdout ? f.end_ms>=from : f.end_ms>from));
  const slice = fold>=0 && choices.includes(selected.folds[fold]!) ? fold : -1;
  // A scrub outside the selection releases it, even if playback later returns.
  useEffect(()=>{
    if (!fixed) hold(undefined);
    if (slice===-1) setFold(-1);
  },[fixed,slice]);
  const scored=slice===-1?rows:rows.filter(p=>p.fold===slice);
  const ready=study.series[0]!.folds[0]!.start_ms;
  const currentFold=selected.folds.filter(f=>f.start_ms<=at).length-1;
  const model=selected.folds[currentFold];
  return <div className="research-space">
    <div className="study-line">
      <h2>三期限预测 <small>{formatUTC(at)} UTC</small></h2>
      <Button className="outline" disabled={!fixed && !rows.some(p=>p.time_ms===time && p.p_up!=null)} onClick={()=>hold(fixed?undefined:time)}>
        <Icon name="cross"/>{fixed?"跟随回放":"固定此刻"}</Button>
    </div>
    {time<ready && <div className="notice">当前为拟合或校准时段，首个样本外时点为 {formatUTC(ready)} UTC。
      {ready<=to && <Button onClick={()=>seek(ready)}>前往首个预测</Button>}</div>}
    <div className="horizons">{study.series.map(s=>{
      const match=s.predictions.find(r=>r.time_ms===at);
      const projected=match ? asOf([match],time,from)[0] : undefined;
      return <Horizon key={s.horizon} horizon={s.horizon} row={projected} time={time} until={to}
        chosen={s===selected} onSelect={()=>select(s.horizon)}
        focus={t=>{select(s.horizon);hold(at);seek(t);}}/>;
    })}</div>
    <div className="study-line">
      <div className="frames">
        <Button aria-pressed={slice===-1} onClick={()=>setFold(-1)}>当前区间</Button>
        {choices.map(f=>{
          const i=selected.folds.indexOf(f);
          return <Button key={i} title={formatUTC(f.start_ms)+" 至 "+formatUTC(f.end_ms)} aria-pressed={slice===i}
            onClick={()=>setFold(i)}>{f.holdout?"最终保留段":"第 "+(i+1)+" 段"}</Button>;
        })}
      </div>
      <small>训练收益分位数 P10 / P50 / P90 · 截至 {short(time)} UTC</small>
    </div>
    <div className="study-grid">
      <Scorecard rows={scored} horizon={selected.horizon}/>
      <section className="panel predictions">
        <div className="qp-heading"><strong>预测与实际 · {selected.horizon} 分钟</strong>
          <Button className="text-button" onClick={()=>{
            const p=scored.filter(p=>p.status==="settled"&&!p.purged).at(-1);
            if(p)hold(p.time_ms);
          }} disabled={!scored.some(p=>p.status==="settled"&&!p.purged)}>查看最近到期</Button></div>
        <table>
          <thead><tr><th>预测时刻</th><th>上涨概率</th><th>实际收益</th><th>80% 区间</th></tr></thead>
          <tbody>{scored.filter(p=>p.status!=="pending").slice(-6).reverse().map(p=>
            <tr key={p.time_ms}><td><Button className="text-button" onClick={()=>hold(p.time_ms)}>{short(p.time_ms)}</Button></td>
              <td>{percent(p.p_up)}</td><td>{result(p)}</td>
              <td>{p.purged?"跨段":p.actual==null||p.p10==null||p.p90==null?"—":
                p.actual>=p.p10&&p.actual<=p.p90?"区间内":"区间外"}</td></tr>)}</tbody>
        </table>
        {!scored.some(p=>p.status!=="pending") && <div className="notes">此区间暂未产生到期结果。</div>}
      </section>
    </div>
    <details className="panel guide">
      <summary>研究口径与时间边界</summary>
      {model && <p>当前预测使用第 {currentFold+1} 段模型 · 训练 {model.train_n} 条 · 校准 {model.calibration_n} 条。
        自 {formatUTC(model.start_ms)} UTC 起对该段预测。</p>}
      <p>在已收盘 M1 上提取五分钟收益、波动和完整 M5 方向。训练从 36 小时起，每 12 小时向前滚动，使用独立的 12 小时校准段。最后一段保留检验。切换区间仅过滤预测和统计，模型沿用此前固定的训练历史。</p>
      <p>仅对方向概率单独校准，收益分位数来自原始训练分布。上涨指到期收盘价高于决策时收盘价，预测概率大于 50% 算上涨。Brier 分数越低越好。合成样本仅用于验证计算，不能据此评判真实市场效果。</p>
    </details>
  </div>;
}
