import { Button } from "./Controls";
import { useRef, useState, useLayoutEffect } from "react";
import { type Bar, type Frame, SPAN } from "./replay";
import { formatUTC, bounded } from "./clock";
import { price, tone } from "./format";

type Props = {
  bars: Bar[];
  hovered:Bar|undefined;
  frame: Frame;
  zoom: number;
  offset: number;
  grid: boolean;
  onZoom: (amount:number) => void;
  onPan: (offset:number) => void;
  onHover: (bar?:Bar) => void;
  inspect: (bar:Bar) => void;
};

export function Spark({ bars, span }: { bars: Bar[]; span:number }) {
  // Never draw a trend segment across a missing interval.
  let start=bars.length-1;
  while(start>0 && bars.length-start<24 && bars[start]!.time-bars[start-1]!.time===span) start--;
  const tail = bars.slice(start);
  if (tail.length < 2) return <span/>;
  const closes = tail.map(b => b.close);
  const lo = Math.min(...closes);
  const spread = Math.max(...closes) - lo || 1;
  const points = closes.map((v,i) => (i * 80 / (tail.length - 1)) + "," + (25 - 22 * (v-lo)/spread)).join(" ");
  return <svg viewBox="0 0 80 28" className={"spark " + tone(tail[tail.length - 1]!)} aria-hidden="true">
    <polygon fill="currentColor" opacity=".09" points={"0,28 " + points + " 80,28"}/>
    <polyline stroke="currentColor" strokeWidth="1.65" strokeLinejoin="round" fill="none" points={points}/>
  </svg>;
}

export function Plot({bars,hovered,frame,zoom,offset,grid,onZoom,onPan,onHover,inspect}: Props) {
  const box = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x:number; offset:number } | null>(null);
  const [{w,h}, resize] = useState({w:900,h:440});
  const [pointer, point] = useState<{ x:number; y:number }>();
  useLayoutEffect(() => {
    const el = box.current!;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) resize({w:Math.floor(entry.contentRect.width),h:Math.floor(entry.contentRect.height)});
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  useLayoutEffect(() => {
    const el = box.current!;
    const wheel = (ev: WheelEvent) => {
      if (ev.ctrlKey || ev.metaKey) return;
      ev.preventDefault();
      onZoom(ev.deltaY < 0 ? 1 : -1);
    };
    el.addEventListener("wheel", wheel, { passive:false });
    return () => el.removeEventListener("wheel",wheel);
  }, [onZoom]);

  const edge = Math.max(110,w - 76);
  const bottom = h - 30;
  const base = bottom - Math.round(h*.21);
  const top = 12;
  const end = Math.max(1, bars.length - offset);
  const count = Math.max(8, Math.floor((edge-24) / (8 * 1.3 ** zoom)));
  const data = bars.slice(Math.max(0,end-count),end);
  const dx = Math.min(34, (edge-20) / (Math.max(data.length, Math.min(count, 12)) + 1.5));
  const x = (i:number) => edge - 9 - dx * (data.length - i + .5);
  const width = Math.max(1, Math.min(dx - .8, dx * .72));
  const last = data[data.length-1];
  const high = Math.max(...data.map(b=>b.high));
  const low = Math.min(...data.map(b=>b.low));
  const range = Math.max(.04, high - low);
  const ceiling = high + range * .09;
  const floor = low - range * .09;
  const y = (v:number) => top + (base-top) * (ceiling-v) / (ceiling-floor);
  const maxVolume = Math.max(1,...data.map(b=>b.volume));
  const rowCount = Math.max(3,Math.floor((base-top)/58));
  const tick = (ceiling-floor) / rowCount;
  const stride = Math.max(1,Math.ceil((SPAN[frame] >= 3600000 ? 112 : 86)/dx));
  const at = (px:number) => Math.round((px-x(0))/dx);
  const active = pointer ? at(pointer.x) : -1;
  const target = data[active] === hovered ? hovered : undefined;
  const clear = () => { point(undefined); onHover(); };

  return <div className="qp-plot" ref={box}>
    {!last ? <div className="qp-empty">此时尚无已收盘的 {frame} K 线</div> :
    <svg width="100%" height="100%" aria-label={frame+" K 线和 Tick 成交量"} role="img"
      onPointerDown={ev=>{
        if(ev.button !== 0) return;
        ev.currentTarget.setPointerCapture(ev.pointerId);
        drag.current={x:ev.clientX,offset};
      }}
      onPointerMove={ev=>{
        if(drag.current) {
          const shift = Math.round((ev.clientX-drag.current.x)/dx);
          onPan(bounded(drag.current.offset+shift,0,Math.max(0,bars.length-count)));
          clear();
          return;
        }
        const rect = ev.currentTarget.getBoundingClientRect();
        const px = ev.clientX-rect.left;
        const py = ev.clientY-rect.top;
        const bar = data[at(px)];
        if(!bar || py > bottom) { clear(); return; }
        point({x:px,y:py}); onHover(bar);
      }}
      onPointerUp={ev=>{
        if (drag.current && Math.abs(drag.current.x-ev.clientX) < 4) {
          const bar = data[at(ev.clientX - ev.currentTarget.getBoundingClientRect().left)];
          if (bar) inspect(bar);
        }
        drag.current=null;clear();
      }}
      onPointerCancel={()=>{drag.current=null;clear();}} onPointerLeave={clear}>
      {Array.from({length:rowCount+1},(_,i)=>{
        const v = ceiling-i*tick;
        return <g key={i}>
          {grid && <path d={"M0 "+y(v)+"H"+edge} className="gridline"/>}
          {Math.abs(y(v)-y(last.close))>19 && <text x={edge+10} y={y(v)+4}>{v.toFixed(range<.1 ? 3 : 2)}</text>}
        </g>;
      })}
      <path className="axis" d={"M"+edge+" 0V"+bottom+"H0 M0 "+base+"H"+edge}/>
      {data.map((bar,i)=>{
        const cx = x(i);
        const gap = i>0 ? (bar.time-data[i-1]!.time) / SPAN[frame]-1 : 0;
        const volume = (bottom-base-29)*bar.volume/maxVolume;
        const date = formatUTC(bar.time);
        return <g key={bar.time} className={tone(bar)}>
          {(data.length-i-1)%stride===0 && cx > 40 && cx < edge-24 && <g>
            {grid && <line x1={cx} y1={0} x2={cx} y2={bottom} className="gridline"/>}
            <text x={cx} y={bottom+20} textAnchor="middle">{SPAN[frame]>=3600000 || date.endsWith("00:00") ? date.slice(5,16) : date.slice(11)}</text>
          </g>}
          {gap>0 && <g><title>缺少 {gap} 根</title>
            <line x1={cx-dx/2} x2={cx-dx/2} y1={top} y2={bottom} stroke="var(--gold)" strokeDasharray="3 4"/>
            <circle cx={cx-dx/2} cy={7} r="3" fill="var(--gold)"/></g>}
          <line x1={cx} x2={cx} y1={y(bar.high)} y2={y(bar.low)} stroke="currentColor" strokeWidth={dx>6?1.25:1}/>
          <rect x={cx-width/2} y={y(Math.max(bar.open,bar.close))} width={width} height={Math.max(1,Math.abs(y(bar.open)-y(bar.close)))} fill="currentColor" rx=".4"/>
          <rect x={cx-width/2} y={bottom-volume} width={width} height={volume} fill="currentColor" opacity=".55" />
        </g>;
      })}
      <text x="16" y={base+18}>Tick 量 <tspan fill="var(--text)">{(target??last).volume.toLocaleString("en-US")}</tspan></text>
      <text x={edge+10} y={base+21}>{maxVolume.toLocaleString("en-US")}</text>
      <g className={tone(last)}>
        <line x1={0} y1={y(last.close)} x2={edge} y2={y(last.close)} stroke="currentColor" opacity=".76" strokeDasharray="4 4"/>
        <rect x={edge} y={y(last.close)-11} width="74" height="22" rx="3" fill="currentColor"/>
        <text x={edge+37} y={y(last.close)+4} textAnchor="middle" className="label">{price(last.close)}</text>
      </g>
      {pointer && target && <g>
        <path d={"M"+x(active)+" 0V"+bottom+"M0 "+pointer.y+"H"+edge} stroke="#9aa7b9" strokeDasharray="4 3"/>
        <g transform={"translate("+bounded(x(active),77,edge-77)+","+bottom+")"}>
          <rect x="-73" width="146" height="26" rx="3" fill="#d5dce6"/>
          <text textAnchor="middle" y="17" className="label">{formatUTC(target.time)}</text>
        </g>
        {pointer.y<=base && <g transform={"translate("+edge+","+pointer.y+")"}>
          <rect y="-11" width="74" height="22" fill="#d5dce6" rx="3"/>
          <text x="37" y="4" className="label" textAnchor="middle">{(ceiling-(pointer.y-top)/(base-top)*(ceiling-floor)).toFixed(range<.1 ? 3 : 2)}</text>
        </g>}
      </g>}
    </svg>}
    {offset>0 && <Button className="qp-return" onClick={()=>onPan(0)}>回到当前时刻 →</Button>}
  </div>;
}
