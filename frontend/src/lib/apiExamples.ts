import { readFileSync } from "node:fs";

/** A stage 2 example payload, shared with the backend and the iPhone app. For tests only. */
export function apiExample<T = unknown>(name: string): T {
  return JSON.parse(readFileSync(
    new URL(`../../../ios/AutoCoachTests/Fixtures/api-stage2/${name}.json`, import.meta.url), "utf8",
  )) as T;
}
