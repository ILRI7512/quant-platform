import { expect, it } from "vitest";
import { availableStudy, report, type Study } from "./study";

const study:Study = {version:"1", model:"demo", source_sha256:"abc", sha256:"def",
  synthetic:true, from:0, to:60000, series:[]};

it("never binds the packaged predictions to a different snapshot", () => {
  expect(availableStudy(study,"def",true)).toBe(study);
  expect(availableStudy(study,"abc",true)).toBeNull();
  expect(availableStudy(study,"def",false)).toBeNull();
});

it("keeps future results out of time-limited reports", () => {
  expect(()=>report(study,0,59999)).toThrow();
  expect(()=>report(study,1,60000)).toThrow();
  expect(report(study,0,60000).assumptions.admission).toBe(false);
});
