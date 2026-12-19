import { createElement, type ComponentProps } from "react";

// Keep native keyboard and file-dialog behavior throughout the offline view.
export function Button({ type="button", ...props }: ComponentProps<"button">) {
  return createElement("button", {type, ...props});
}

export function Input(props: ComponentProps<"input">) {
  const defaults = props.type === "file" ? {accept:".json", multiple:false}
    : props.type === "datetime-local" ? {step:60, required:true} : {};
  return createElement("input",{...defaults,...props});
}

export function Select({options, onValue, ...props}: ComponentProps<"select"> & {
  options: number[]; onValue: (n:number)=>void;
}) {
  return createElement("select", {...props, onChange: (e: React.ChangeEvent<HTMLSelectElement>)=>onValue(Number(e.target.value))},
    options.map(value=>createElement("option", {key:value,value},value+"×")));
}
