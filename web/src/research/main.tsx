import { Forecast, QuickView } from "./Forecast";
import { BacktestPanel } from "./BacktestPanel";
import { availableStudy, type Study } from "./study";
import { Button, Input, Select } from "./Controls";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { FRAMES, SPAN, decodeSnapshot, gaps, visibleBars, type Frame, type Snapshot, type Bar } from "./replay";
import { step, MINUTE, parseUTC, formatUTC, bounded } from "./clock";
import { change, signed, price, tone } from "./format";
import { Gold, Icon, type SymbolName } from "./Icons";
import { Plot, Spark } from "./Plot";
import "../styles.css";
import "./research.css";
import "./study.css";

function Tool({icon, label, onClick, active, disabled}:{
  icon:SymbolName; label:string; onClick:()=>void; active?:boolean; disabled?:boolean;
}) {
  return <Button className="tool" type="button" title={label} aria-label={label}
    aria-pressed={active} disabled={disabled} onClick={onClick}><Icon name={icon}/></Button>;
}

function Modal({title,children,close}:{title:string;children:ReactNode;close:()=>void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(()=>{
    const el=dialog.current!;
    el.showModal();
    return ()=>el.close();
  },[]);
  return <dialog ref={dialog} aria-label={title} onCancel={close}
    onClick={ev=>{if(ev.target===ev.currentTarget)close();}}>
    <article><div className="qp-heading"><strong>{title}</strong><Tool icon="close" label="关闭" onClick={close}/></div>
      {children}</article>
  </dialog>;
}

function TimePicker({data,min,max,now,onSeek,close}:{
  data:Snapshot; min:number;max:number;now:number;
  onSeek:(time:number,start:number,end:number)=>void;close:()=>void;
}) {
  const utc=(t:number)=>formatUTC(t).replace(" ","T");
  const [value,setValue]=useState(utc(now));
  const [left,setLeft]=useState(utc(min));
  const [right,setRight]=useState(utc(max));
  const t=parseUTC(value);
  const start=parseUTC(left);
  const end=parseUTC(right);
  const valid=start!==null && end!==null && t!==null && start>=data.from && end<=data.to && end>start
    && data.series.M1.rows.some(b=>b.time>=start && b.time<end);
  return <Modal title="定位回放时间" close={close}>
    <form onSubmit={e=>{e.preventDefault(); if(valid)onSeek(bounded(t,start,end),start,end);}}>
      <label>回放时刻 · UTC<Input type="datetime-local" value={value} onChange={e=>setValue(e.target.value)}/></label>
      <details><summary>调整回放区间</summary>
        <label>区间起点<Input type="datetime-local" value={left} onChange={e=>setLeft(e.target.value)}/></label>
        <label>区间终点<Input type="datetime-local" value={right} onChange={e=>setRight(e.target.value)}/></label>
        <Button type="button" className="outline" onClick={()=>{setLeft(utc(data.from));setRight(utc(data.to));}}>使用完整区间</Button>
      </details>
      <p>快照范围 {formatUTC(data.from)} 至 {formatUTC(data.to)}</p>
      {!valid && <p role="alert">请在快照范围内选择包含完整 M1 的有效区间。</p>}
      {valid && (t<start || t>end) && <p>所选时刻超出区间，将定位至 {formatUTC(bounded(t,start,end))} UTC。</p>}
      <Button type="submit" className="primary" disabled={!valid}>定位到此时刻</Button>
    </form></Modal>;
}

type Panel = "help" | "time" | "quality" | "source";

function Workspace({data:source,openFile,restore}:{data:Snapshot;openFile:()=>void;restore:()=>void}) {
  const [[from,to],windowBounds]=useState([source.from,source.to] as const);
  const data=useMemo(()=>{
    const series={...source.series};
    for(const f of FRAMES) {
      const dataset=source.series[f];
      series[f]={...dataset,rows:dataset.rows.filter(b=>b.time>=from && b.time+SPAN[f]<=to)};
    }
    return {...source,from,to,series};
  },[source,from,to]);
  const {series}=data;
  const [view,setView]=useState<"market"|"forecast"|"backtest">("market");
  const [horizon,selectHorizon]=useState(5);
  const study=availableStudy(packagedStudy,source.sha256,source.kind==="demo");
  const selected=study?.series.find(s=>s.horizon===horizon);
  function visit(target: typeof view) {
    play(false); expand(false); onHover(undefined); setView(target);
  }
  const [chartFrame,setFrame] = useState<Frame>("M1");
  const frame=view==="market"?chartFrame:"M1";
  const [time,setTime] = useState(data.kind==="demo" ? from+Math.floor((to-from)*.61/MINUTE)*MINUTE : to);
  const [playing,play] = useState(false);
  const [speed,setSpeed] = useState(1);
  const [panel,setPanel] = useState<Panel>();
  const [zoom,setZoom] = useState(0);
  const [offset,pan] = useState(0);
  const [grid,setGrid] = useState(true);
  const [expanded,expand] = useState(false);
  const [hover,onHover] = useState<Bar>();
  const [chosen,setChosen] = useState<Bar>();
  const span=SPAN[frame];
  const history = time===to;
  const rows=visibleBars(data,frame,time);
  const last = rows.at(-1);
  const missing = gaps(data,frame,time);
  const missingCount = missing.reduce((n,g)=>n+g.count,0);
  const pct=(time-from)/(to-from)*100;
  const inspected=hover??rows.at(-1-offset);
  const stale=last && last.time+span*2<=time;
  const closePanel=()=>setPanel(undefined);
  function seek(t:number,lower=from,upper=to) {
    play(false); pan(0); onHover(undefined); closePanel();
    setTime(bounded(t,lower,upper));
  }
  function toggle() {
    if(history) seek(from);
    onHover(undefined); pan(0); play(!playing);
  }
  function switchFrame(value:Frame) {
    setFrame(value);pan(0);onHover(undefined);setZoom(0);
  }
  function show(which:Panel,bar?:Bar) {
    play(false); setChosen(bar); setPanel(which);
  }
  function magnify(n:number) {
    onHover(undefined);
    setZoom(z=>bounded(z+n,-4,5));
  }
  useEffect(()=>{
    if(!playing || history) return;
    let previous = performance.now();
    const stopIfHidden = () => { if(document.hidden) play(false); };
    const id=window.setInterval(()=> {
      if (document.hidden) {play(false);return;}
      const elapsed = Math.floor((performance.now()-previous) * speed / 1000);
      if (elapsed < 1) return;
      previous += elapsed*1000/speed;
      pan(0);onHover(undefined);setTime(t=>step(t,elapsed,from,to));
    },Math.min(100,1000/speed));
    document.addEventListener("visibilitychange",stopIfHidden);
    return ()=>{clearInterval(id);document.removeEventListener("visibilitychange",stopIfHidden);};
  },[playing,history,speed,from,to]);
  useEffect(()=>{ if(history)play(false); },[history]);
  useEffect(()=>{
    const handle=(e:KeyboardEvent)=>{
      if(panel || e.ctrlKey || e.metaKey || e.altKey) return;
      if(e.key==="Escape"){expand(false);return;}
      if((e.target as HTMLElement)?.closest("input, select") || (e.code==="Space" && (e.target as HTMLElement)?.closest("button,summary"))) return;
      if(e.code==="Space") toggle();
      else if(e.key==="ArrowRight") seek(time+MINUTE);
      else if(e.key==="ArrowLeft") seek(time-MINUTE);
      else return;
      e.preventDefault();
    };
    window.addEventListener("keydown",handle);
    return ()=>window.removeEventListener("keydown",handle);
  });

  return <main className={"qp view-"+view+(expanded?" focus":"")}>
    <header className="top">
      <div className="wordmark">
        <svg width="31" height="31" viewBox="0 0 32 32" aria-hidden="true">
          <path fill="currentColor" fillRule="evenodd" d="M16 1 30 9v14l-5 3-4-4 4-2V12l-9-5-9 5v8l9 5 3-2 4 4-7 4-14-8V9Z"/>
          <path fill="currentColor" d="m11 17 5-5 15 16h-8z"/>
        </svg>Quant Platform
      </div>
      <nav aria-label="工作台">
        {([["market","chart","行情回放"],["forecast","line","预测研究"],["backtest","layers","历史回测"]] as const).map(([key,icon,name])=>
          <Button key={key} className={view===key?"active":""} aria-pressed={view===key}
            onClick={()=>visit(key)}><Icon name={icon}/>{name}</Button>)}
        <Button onClick={()=>show("quality")}><Icon name="db"/>数据检查</Button></nav>
      <div className="top-actions">
        <span className="offline"><i/>离线模式</span>
        <Tool icon="help" label="使用说明" onClick={()=>show("help")}/>
        <Button className="outline" onClick={()=>{play(false);openFile();}}><Icon name="folder"/>打开快照</Button>
      </div>
    </header>
    <div className="desk">
      <section className="instrument">
        <Gold/>
        <div className="symbol"><h1>XAUUSDm</h1><span>黄金 / 美元</span></div>
        <span className="badge">{data.kind==="demo"?"合成样本":"离线快照"}</span>
        <div className="quote">
          {view!=="market" && <small>M1 收盘</small>}
          {last ? <><strong>{price(last.close)}</strong>
            <span className={tone(last)} title={frame+" 最近收盘相对开盘的变动"}>{signed(last.close-last.open)} · {change(last)}</span></> : <strong>—</strong>}
          {stale && <small className="warn">最近一根缺失</small>}
        </div>
        {view==="market" && study && <QuickView study={study} time={time} open={()=>visit("forecast")}/>}
        <div className="mode">
          <span className={history?"":"gold"}><Icon name="time"/>{history?"完整历史":playing?"正在回放":"回放已暂停"}</span>
          <Button className="outline" onClick={()=>seek(history?from:to)}>{history?"回到起点":"查看完整历史"}<Icon name="right" size={14}/></Button>
        </div>
      </section>
      {view==="market" ? <div className="canvas-row">
        <section className="chart panel">
          <div className="toolbar">
            <div className="frames">{FRAMES.map(f=><Button key={f} onClick={()=>switchFrame(f)} aria-pressed={frame===f}>{f}</Button>)}</div>
            <div className="chart-tools">
              <Tool icon="grid" label="网格" active={grid} onClick={()=>setGrid(!grid)}/>
              <span className="divider"/>
              <Tool icon="minus" label="缩小" disabled={zoom<=-4} onClick={()=>magnify(-1)}/>
              <Tool icon="plus" label="放大" disabled={zoom>=5} onClick={()=>magnify(1)}/>
              <Tool icon="cross" label="恢复视图" onClick={()=>{setZoom(0);pan(0);onHover(undefined);}}/>
              <Tool icon={expanded?"shrink":"expand"} label={expanded?"退出专注":"专注看图"} onClick={()=>expand(!expanded)}/>
            </div>
          </div>
          <div className="ohlc">
            {inspected ? <>
              <Button className="bar-link" title="查看数据出处" onClick={()=>show("source",inspected)}>{formatUTC(inspected.time).slice(5)} <span>UTC</span></Button>
              {([["开",inspected.open],["高",inspected.high],["低",inspected.low],["收",inspected.close]] as const).map(([key,value])=>
                <span key={key}>{key} <b className={tone(inspected)}>{price(value)}</b></span>)}
            </> : "等待首根完整 K 线收盘"}
          </div>
          <Plot key={frame} hovered={hover} bars={rows} frame={frame} offset={offset} zoom={zoom} grid={grid}
            onZoom={magnify} onPan={n=>{play(false);pan(n);}} onHover={onHover} inspect={b=>show("source",b)}/>
        </section>
        <aside>
          <section className="panel multiples">
            <div className="qp-heading"><strong><Icon name="layers"/>周期概览</strong><small>最近收盘</small></div>
            <div className="periods">
              {FRAMES.map(f=>{
                const closed=visibleBars(data,f,time);
                const b=closed.at(-1);
                return <Button key={f} className="period" aria-pressed={f===frame} onClick={()=>switchFrame(f)}
                  title={b?formatUTC(b.time+SPAN[f])+" UTC 收盘":"暂无已收盘数据"}>
                  <b>{f}</b><Spark bars={closed} span={SPAN[f]}/>
                  <span>{b?price(b.close):"—"}</span><span className={b?tone(b):""}>{b?change(b):"—"}</span>
                </Button>;
              })}
            </div>
          </section>
          <section className="panel audit">
            <div className="qp-heading"><strong><Icon name="shield"/>数据状态</strong>
              <Button className="text-button" onClick={()=>show("quality")}>详情 <Icon name="right" size={14}/></Button></div>
            <dl>
              <dt>已收盘 · {frame}</dt><dd>{rows.length.toLocaleString("en-US")} 根</dd>
              <dt>缺失时段</dt><dd className={missingCount?"warn":""}>{missing.length} 处 · {missingCount} 根</dd>
              <dt>交易日历</dt><dd className="warn">未核验</dd>
            </dl>
            <Button className="origin" disabled={!last} onClick={()=>show("source",last)}><Icon name="cross" size={16}/>定位最新 K 线来源</Button>
          </section>
        </aside>
      </div> : !study || !selected ?
        <section className="panel gated">
          <Icon name="shield" size={34}/><h2>当前文件仅供行情回放</h2>
          <p>预测与回测绑定内置合成样本的完整摘要，不会套用在其他文件上。</p>
          <Button className="primary" onClick={restore}>重新打开内置样本</Button>
        </section> :
        view==="forecast" ? <Forecast study={study} time={time} from={from} to={to} seek={seek}
          selected={selected} select={selectHorizon}/> :
        <BacktestPanel study={study} time={time} from={from} selected={selected} select={selectHorizon}
          reveal={()=>{windowBounds([source.from,source.to]);seek(source.to,source.from,source.to);}}/>}
      <section className="panel player" aria-label="历史回放控制">
        <div className="player-controls">
          <Tool icon="reset" label="回到起点" onClick={()=>seek(from)}/>
          <Tool icon="prev" label="上一分钟" disabled={time===from} onClick={()=>seek(time-MINUTE)}/>
          <Button className="play" title={playing?"暂停":history?"从头播放":"播放"} aria-label={playing?"暂停":history?"从头播放":"播放"}
            onClick={toggle}><Icon name={playing?"pause":"play"} size={21}/></Button>
          <Tool icon="next" label="下一分钟" disabled={history} onClick={()=>seek(time+MINUTE)}/>
          <label className="speed">
            <Select aria-label="播放速度" title="1× 每秒推进一分钟" value={speed} onValue={setSpeed} options={[1,2,5,10,30]} /><Icon name="down" size={14}/>
          </label>
        </div>
        <div className="track">
          <Input aria-label="回放时间" aria-valuetext={formatUTC(time)+" UTC"} type="range" min={from} max={to} step={MINUTE} value={time}
            style={{background:"linear-gradient(to right,var(--gold) "+pct+"%, #36404a "+pct+"%)"}}
            onChange={e=>seek(Number(e.target.value))}/>
          <div><span>{formatUTC(from)}</span><span>{formatUTC(to)}</span></div>
        </div>
        <Button className="seek" onClick={()=>show("time")} title="定位回放时间" aria-label="定位回放时间">
          <Icon name="calendar" size={18}/><span data-testid="time">{formatUTC(time)}</span><small>UTC</small><Icon name="down" size={14}/>
        </Button>
      </section>
      <footer><span>仅展示已收盘 K 线 · 时间为 UTC</span><span>{view==="market"?"滚轮缩放 · 拖动平移 · 点击 K 线查看来源":"离线实验 · 无交易功能"}</span><span>Quant Platform · V0.2</span></footer>
    </div>

    {panel==="time" && <TimePicker data={source} min={from} max={to} now={time}
      onSeek={(t,l,r)=>{windowBounds([l,r]);seek(t,l,r);}} close={closePanel}/>}
    {panel==="source" && chosen && <Modal title={frame+" · K 线来源"} close={closePanel}>
      <dl>{([["开盘时间",formatUTC(chosen.time)],["收盘时间",formatUTC(chosen.time+span)],["开盘",String(chosen.open)],["最高",String(chosen.high)],["最低",String(chosen.low)],["收盘",String(chosen.close)],["Tick 量",chosen.volume],["数据分区",chosen.path],["行号（从 0 开始）",chosen.index],["清单版本",series[frame].revision]] as const).map(([name,val])=><div key={name}><dt>{name}</dt><dd>{val}</dd></div>)}</dl>
      <p>时间均为 UTC。{data.kind==="demo"?"行号指向隔离生成的合成分区。":"请核对原始快照版本。"}</p>
      <Button className="primary" onClick={()=>seek(chosen.time+span)}>回放至本根收盘</Button>
    </Modal>}
    {panel==="quality" && <Modal title="数据检查" close={closePanel}>
      <div className="notice"><Icon name="info"/>交易日历未核验，时间缺口可能包含休市。</div>
      <dl><dt>样本类型</dt><dd>{data.kind==="demo"?"隔离合成行情":"本地快照"}</dd>
        <dt>区间起点</dt><dd>{formatUTC(from)} UTC</dd>
        <dt>检查截止</dt><dd>{formatUTC(time)} UTC</dd>
        <dt>周期 / 清单版本</dt><dd>{frame} / {series[frame].revision}</dd>
        <dt>已收盘</dt><dd>{rows.length} 根</dd>
        <dt>缺失</dt><dd>{missing.length} 处 · {missingCount} 根</dd>
      </dl>
      {missing.length>0 && <div className="gaps">{missing.slice(0,50).map(g=>
        <Button key={g.from} onClick={()=>seek(g.to)}>{formatUTC(g.from)} — {formatUTC(g.to)} <b>{g.count} 根</b><Icon name="right"/></Button>)}
        {missing.length>50 && <small>仅列出前 50 处，统计包含全部缺口。</small>}</div>}
      <h3>快照摘要 · SHA-256</h3><code>{data.sha256}</code>
      <p>内容与文件内摘要一致。摘要不验证来源或行情完整性。</p>
      <Button className="outline" onClick={()=>{closePanel();restore();}}>重新打开内置样本</Button>
    </Modal>}
    {panel==="help" && <Modal title="使用说明" close={closePanel}>
      <h3>历史回放</h3><p>点击时间可精确定位到 UTC 分钟。播放速度 1× 表示每秒前进一个行情分钟。高周期只在收盘后出现。</p>
      <h3>图表操作</h3><p>滚轮缩放，拖动查看更早的行情。点击 K 线查看原始行号。金色虚线标记时间缺口。涨跌按本根收盘与开盘比较。</p>
      <h3>键盘</h3><p>图表区域使用空格播放或暂停，左右方向键步进一分钟，Esc 退出专注模式。</p>
      <h3>预测与回测</h3><p>在预测研究中，点击期限切换评估，选择“回放至到期”比较同一时点的预测和实际值。历史回测仅向完整内置样本开放，导出含假设和逐笔明细。</p>
      <h3>离线快照</h3><p>仅打开由本地导出器生成的 XAUUSDm JSON 文件。内置样本为合成行情，仅用于验证操作和程序逻辑。</p>
    </Modal>}
  </main>;
}

const packagedStudy: Study=JSON.parse(document.getElementById("study")!.textContent!);
const sample=document.getElementById("sample")!.textContent!;
function ResearchApp() {
  const file=useRef<HTMLInputElement>(null);
  const [data,setData]=useState<Snapshot>();
  const [revision,refresh]=useState(0);
  const pending=useRef(false);
  const [error,setError]=useState("");
  async function load(selected?:File) {
    if(pending.current)return;
    pending.current=true;
    setError("");
    try {
      if(selected && selected.size>32*1024*1024) throw Error("快照超过 32 MiB，请缩小导出区间。");
      const raw=selected?new TextDecoder("utf-8",{fatal:true}).decode(await selected.arrayBuffer()):sample;
      const next=await decodeSnapshot(raw);
      setData(next);refresh(r=>r+1);
    } catch(e) {
      setError(e instanceof Error?e.message:"文件读取失败，请重新选择。");
    } finally { pending.current=false; }
  }
  useEffect(()=>{void load();},[]);
  const openFile=()=>file.current?.click();
  return <>
    <Input hidden ref={file} type="file" aria-label="选择离线快照"
      onChange={event=>{const f=event.target.files?.[0];event.target.value="";if(f) void load(f);}}/>
    {data && error && <div role="alert" className="import-alert">{error} 已保留原快照和回放位置。
      <Button onClick={()=>setError("")} aria-label="关闭提示"><Icon name="close"/></Button>
    </div>}
    {data ? <Workspace key={revision} data={data} openFile={openFile} restore={()=>void load()}/> :
      <main className="qp loading"><section className="panel">
        <h2>{error?"无法打开快照":"正在核验本地快照…"}</h2>
        {error && <><p role="alert">{error}</p><Button className="outline" onClick={openFile}>重新选择文件</Button>
          <Button className="primary" onClick={()=>void load()}>打开内置样本</Button></>}
      </section></main>}
  </>;
}
createRoot(document.getElementById("root")!).render(<ResearchApp/>);
