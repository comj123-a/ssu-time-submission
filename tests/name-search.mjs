import assert from "node:assert/strict";
import { createNameSearch } from "../frontend/journey/name-search.js";
const flush = async () => {
  for (let i = 0; i < 8; i++) await Promise.resolve();
};
function fixture(run = async () => {}) {
  const timers = new Map(),
    states = [],
    calls = [];
  let next = 0,
    alive = true;
  const search = createNameSearch({
    schedule: (fn) => {
      timers.set(++next, fn);
      return next;
    },
    cancel: (id) => timers.delete(id),
    alive: () => alive,
    state: (s) => states.push(s),
    run: (q) => {
      calls.push(q);
      return run(q);
    },
  });
  return {
    search,
    timers,
    states,
    calls,
    stop: () => {
      alive = false;
    },
    async tick() {
      const pending = [...timers.values()];
      timers.clear();
      pending.forEach((fn) => fn());
      await flush();
    },
  };
}
{
  const f = fixture();
  f.search.input("독");
  await f.tick();
  assert.deepEqual(f.calls, []);
  f.search.input("독서");
  assert(f.states.at(-1).busy);
  await f.tick();
  assert.deepEqual(f.calls, ["독서"]);
  assert.equal(f.states.at(-1).phase, "complete");
  assert.equal(f.states.at(-1).busy, false);
}
{
  const f = fixture();
  f.search.input("독서");
  f.search.input("독서토론");
  await f.tick();
  assert.deepEqual(f.calls, ["독서토론"]);
  f.search.input("독서토론");
  await f.tick();
  assert.equal(f.calls.length, 1);
  f.search.submit();
  await flush();
  assert.equal(f.calls.length, 2); // deliberate retry
}
{
  const f = fixture();
  f.search.input("독서", true);
  f.search.submit();
  await f.tick();
  assert.equal(f.calls.length, 0);
  f.search.input("독서", false);
  await f.tick();
  assert.deepEqual(f.calls, ["독서"]);
}
{
  let resolve;
  const f = fixture(
    () =>
      new Promise((r) => {
        resolve = r;
      }),
  );
  f.search.input("독서");
  await f.tick();
  f.search.submit();
  assert.equal(f.calls.length, 1);
  f.search.input("영화");
  await f.tick();
  assert.equal(f.calls.length, 1);
  const first = resolve;
  first();
  await flush();
  assert.deepEqual(f.calls, ["독서", "영화"]);
  resolve();
  await flush();
  assert.equal(f.states.at(-1).query, "영화");
  assert.equal(f.states.at(-1).phase, "complete");
}
{
  let resolve;
  const f = fixture(
    () =>
      new Promise((r) => {
        resolve = r;
      }),
  );
  f.search.input("독서");
  await f.tick();
  f.search.input("");
  resolve();
  await flush();
  assert.deepEqual(f.calls, ["독서"]);
  assert.equal(f.states.at(-1).phase, "idle");
  assert.equal(f.states.at(-1).busy, false);
}
{
  let reject;
  const f = fixture(
    () =>
      new Promise((_, r) => {
        reject = r;
      }),
  );
  f.search.input("독서");
  await f.tick();
  f.search.input("영화");
  await f.tick();
  reject(new Error("old query failed"));
  await flush();
  assert.deepEqual(f.calls, ["독서", "영화"]);
  assert(!f.states.some((s) => s.phase === "error"));
  reject(new Error("current query failed"));
  await flush();
  assert.equal(f.states.at(-1).phase, "error");
  assert.equal(f.states.at(-1).busy, false);
}
{
  const f = fixture();
  f.search.input("독서");
  f.stop();
  await f.tick();
  assert.deepEqual(f.calls, []);
}
{
  const f = fixture();
  f.search.input(" ａｂ ");
  f.search.submit();
  await flush();
  await f.tick();
  assert.deepEqual(f.calls, ["ab"]); // Enter cancels pending debounce
}
console.log(
  "Name search: debounce, Korean IME, explicit retry, latest-query queue, stale errors, clear and detached page passed.",
);
