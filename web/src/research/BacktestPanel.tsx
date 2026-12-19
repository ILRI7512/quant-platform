import { useState } from "react";
import { formatUTC } from "./clock";
import { Button } from "./Controls";
import { Icon } from "./Icons";
import { percent } from "./Forecast";
import { report, type Study, type Series, type Backtest } from "./study";

const labels:Record<string,string> = {
  settled:"已结算", occupied:"已有仓位", blocked:"前笔未决", gap:"持有期缺口",
  missing_entry:"入场缺失", missing_exit:"退出缺失", pending_entry:"入场未到", pending_exit:"退出未到",
};
const amount=(n:number|null)=>n==null?"—":n.toFixed(2);
const color=(n:number|null)=>n==null||n===0?"":n>0?"rise":"fall";

function Curve({data}: {data:Backtest}) {
  const closed=data.events.filter(e=>e.status==="settled");
  if(!closed.length) return <p className="notes">没有已结算事件。</p>;
  const gross=[0], net=[0], stress=[0];
  for(const e of closed) {
    gross.push(gross.at(-1)!+e.gross!);
    net.push(net.at(-1)!+e.net!);
    stress.push(stress.at(-1)!+e.double_net!);
  }
  const high=Math.max(...gross,0);
  const low=Math.min(...stress,0);
  const y=(v:number)=>12+148*(high-v)/(high-low||1);
  const line=(values:number[])=>values.map((v,i)=>(i*600/closed.length)+","+y(v)).join(" ");
  return <div className="pnl">
    <div className="pnl-axis"><span>{amount(high)}</span><span>{amount(low)}</span></div>
    <svg viewBox="0 0 600 174" preserveAspectRatio="none" role="img" aria-label="按已结算事件顺序累计毛额、净额和双倍成本结果">
      {[0,1,2,3,4].map(i=><line key={i} x1="0" x2="600" y1={12+i*37} y2={12+i*37} stroke="var(--edge)"/>)}
      <line x1="0" x2="600" y1={y(0)} y2={y(0)} stroke="var(--dim)" strokeDasharray="4 4"/>
      <polyline points={line(gross)} stroke="var(--green)"/>
      <polyline points={line(net)} stroke="var(--gold)"/>
      <polyline points={line(stress)} stroke="var(--red)"/>
    </svg>
  </div>;
}

function Ledger({data}:{data: Backtest}) {
  const [page,go]=useState(0);
  const [all,setAll]=useState(false);
  const events=all?data.events:data.events.filter(e=>e.status!=="occupied"&&e.status!=="blocked");
  const pages=Math.max(1, Math.ceil(events.length/8));
  return <section className="panel ledger">
    <div className="qp-heading">
      <strong>逐笔核对 <small>{events.length} 条</small></strong>
      <Button className="text-button" onClick={()=>{go(0);setAll(!all);}}>
        {all?"隐藏占仓和阻断":"显示全部信号"}</Button>
    </div>
    <table><thead><tr>
      {["信号 UTC","上涨概率","计划退出 UTC","状态","入场价","退出价","毛额","净额","双倍成本净额"].map(k=><th key={k}>{k}</th>)}
    </tr></thead>
    <tbody>{events.slice(page*8,page*8+8).map(e=><tr key={e.time_ms}>
      <td>{formatUTC(e.time_ms).slice(5)}</td><td>{percent(e.p_up)}</td>
      <td>{formatUTC(e.exit_ms).slice(5)}</td><td>{labels[e.status]??e.status}</td>
      <td>{amount(e.entry_open)}</td><td>{amount(e.exit_open)}</td>
      <td>{amount(e.gross)}</td><td className={color(e.net)}>{amount(e.net)}</td><td>{amount(e.double_net)}</td>
    </tr>)}</tbody></table>
    <div className="pager">
      <Button disabled={!page} onClick={()=>go(page-1)}>上一页</Button>
      <small>{page+1} / {pages}</small>
      <Button disabled={page+1>=pages} onClick={()=>go(page+1)}>下一页</Button>
    </div>
  </section>;
}

export function BacktestPanel({study,selected,select,from,time,reveal}:{
  study:Study;selected:Series;select:(h:number)=>void;from:number;time:number;reveal:()=>void;
}) {
  if (from!==study.from || time!==study.to) return <section className="panel gated">
    <Icon name="shield" size={34}/>
    <h2>回测报告包含完整历史</h2>
    <p>回放时刻为 {formatUTC(time)} UTC。查看报告会暂停播放，并跳到内置样本末尾。</p>
    <Button className="primary" onClick={reveal}>查看完整样本与回测</Button>
  </section>;

  function save() {
    const text=JSON.stringify(report(study,from,time),null,2);
    const anchor=document.createElement("a");
    const url=URL.createObjectURL(new Blob([text],{type:"application/json"}));
    anchor.href=url;
    anchor.download="XAUUSDm-synthetic-"+study.sha256.slice(0,10)+".json";
    anchor.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }

  const bt=selected.backtest;
  const costs=bt.costs;
  return <div className="research-space">
    <div className="study-line">
      <h2>历史回测 <small>单单位 · 假设中间价 · 禁止交易准入</small></h2>
      <Button className="outline" onClick={save}>导出三期限报告</Button>
    </div>
    <div className="horizons">{study.series.map(s=>{
      const b=s.backtest;
      return <Button key={s.horizon} aria-pressed={s===selected} onClick={()=>select(s.horizon)}
        className={"panel bt-choice"+(s===selected?" chosen":"")}>
        <strong>{s.horizon} 分钟</strong><b className={color(b.net)}>{amount(b.net)}</b>
        <small>净额 · 已结算 {b.trade_n} 笔</small>
      </Button>;
    })}</div>
    <p className="notice"><Icon name="info"/>合成行情与假设费用，仅统计已结算事件。未决 {bt.unresolved_n} 笔，不作真实绩效结论。</p>
    <div className="study-grid">
      <section className="panel">
        <div className="qp-heading"><strong>累计盈亏 · {selected.horizon} 分钟</strong><small>按结算顺序 / 价格单位</small></div>
        <div className="pnl-legend"><span className="rise">毛额 {amount(bt.gross)}</span><span className="gold">净额 {amount(bt.net)}</span><span className="fall">双倍成本 {amount(bt.double_net)}</span></div>
        <Curve data={bt}/>
        <div className="notes">逐笔净额最大回撤 {amount(bt.max_drawdown)} · 双倍成本回撤 {amount(bt.double_max_drawdown)}</div>
      </section>
      <section className="panel">
        <div className="qp-heading"><strong>费用分解</strong><small>每单位往返费用</small></div>
        <table><thead><tr><th>项目</th><th>单笔假设</th><th>累计</th></tr></thead><tbody>
          {([["spread","点差"],["slippage","滑点"],["commission","佣金"],["swap","隔夜费假设"]] as const).map(([k,label])=>
            <tr key={k}><td>{label}</td><td>{amount(costs[k])}</td><td>{amount(bt.cost_totals[k])}</td></tr>)}
        </tbody></table>
        <div className="notes">固定假设用于离线压力测试，未使用经纪商报价。双倍成本将四项一同加倍。</div>
      </section>
    </div>
    <div className="notes">拟定规则为上涨概率 ≥ {percent(bt.threshold,0)}，下一根 M1 开盘计入，{selected.horizon} 分钟后按开盘价退出，
      不加仓。跨段剔除 {selected.predictions.length-bt.prediction_n}，无预测 {bt.unavailable_n}，未达阈值 {bt.below_threshold_n}。
      达标 {bt.signal_n}，占仓跳过 {bt.counts.occupied??0}，前笔未决阻断 {bt.counts.blocked??0}。</div>
    <Ledger key={selected.horizon} data={bt}/>
  </div>;
}
