const paths = {
  folder: "M3 18V6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v1M3 19l2-8h17l-2 8a1 1 0 0 1-1 1H4Z",
  chart: "M5 3v3m0 10v4m-2-14h4v10H3zM12 6v4m0 9v2m-2-11h4v9h-4zM19 2v3m0 8v5m-2-13h4v8h-4z",
  db: "M4 6c0-5 16-5 16 0s-16 5-16 0v12c0 5 16 5 16 0V6M4 12c0 5 16 5 16 0",
  time: "M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0M12 6.5V12l3.5 2",
  calendar:"M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2M7 3v4m10-4v4M3 10h18m-13 5h1m3 0h1m3 0h1",
  layers:"m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5",
  prev:"M5 5v14M19 5 8 12l11 7z",
  next:"M19 5v14M5 5l11 7-11 7z",
  play:"M6 4v16l13-8z",pause:"M6 5h3v14H6zm9 0h3v14h-3z",
  reset:"M3.5 10a8.5 8.5 0 1 1 1 7M3 4v6h6",
  expand:"M3 9V4h6M15 4h6v5M21 15v5h-6M9 20H3v-5",
  shrink:"M9 4v5H3M15 4v5h6M15 20v-5h6M9 20v-5H3",
  plus:"M5 12h14M12 5v14",minus:"M5 12h14",
  left:"m14 6-6 6 6 6",right:"m10 6 6 6-6 6",
  down:"m6 9 6 6 6-6", close:"M6 6l12 12M18 6 6 18",
  help:"M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0M9 9a3 3 0 1 1 4 2.8Q12 12 12 14m0 3h.01",
  cross:"M12 2v5m0 10v5M2 12h5m10 0h5M19 12a7 7 0 1 1-14 0 7 7 0 1 1 14 0",
  grid:"M4 4h16v16H4zM4 12h16M12 4v16",
  line:"m3 17 6-7 4 4 8-9",
  shield:"M12 2 4 5v6q0 7 8 11 8-4 8-11V5ZM9 12l2 2 4-4",
  info:"M21.5 12a9.5 9.5 0 1 1-19 0 9.5 9.5 0 1 1 19 0M12 11v5m0-9v.1",
};

export type SymbolName = keyof typeof paths;
export function Icon({ name, size = 17 }: { name: SymbolName; size?:number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" stroke="currentColor"
    strokeWidth="1.75" strokeLinejoin="round" strokeLinecap="round"
    fill={name === "play" || name === "pause" ? "currentColor" : "none"}><path d={paths[name]}/></svg>;
}

export function Gold() {
  return <svg viewBox="0 0 46 46" width="46" height="46" aria-hidden="true">
    <defs>
      <linearGradient id="nugget" x1="0" y1="0" x2="1" y2="1">
        <stop stopColor="#604821"/><stop offset="1" stopColor="#27221c"/>
      </linearGradient>
      <linearGradient id="shine"><stop stopColor="#fff2ad"/><stop offset="1" stopColor="#edb748"/></linearGradient>
      <g id="ingot"><path d="M1 12 3 5l8-4 7 2 1 6-10 5z" fill="#bc7a1f"/>
        <path d="m3 5 8-4 7 2-9 5z" fill="url(#shine)"/><path d="M1 12 3 5l6 3v6z" fill="#e8a836"/></g>
    </defs>
    <circle cx="23" cy="23" r="22" fill="url(#nugget)" stroke="#87652e"/>
    <use href="#ingot" x="6" y="19"/><use href="#ingot" x="19" y="22"/><use href="#ingot" x="12" y="10"/>
  </svg>;
}
