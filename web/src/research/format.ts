import type { Bar } from "./replay";

export function price(value: number) {
  return Number(value.toFixed(2)) === value ? value.toFixed(2) : value.toFixed(3);
}
export function signed(value: number) {
  return (value > 0 ? "+" : "") + price(Number(value.toFixed(6)));
}
export function change(bar: Bar) {
  const pct = (bar.close - bar.open) * 100 / bar.open;
  if (pct !== 0 && Math.abs(pct)<0.001) return pct>0 ? "+<0.001%" : "−<0.001%";
  return (pct > 0 ? "+" : "") + pct.toFixed(Math.abs(pct)<.01 ? 3 : 2) + "%";
}
export function tone(bar: Bar) {
  return bar.close >= bar.open ? "rise" : "fall";
}
