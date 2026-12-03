// One bounded request at a time. IME composition is not a finished query.
// A new query waits behind an in-flight request; its debounce is not lost.
export function createNameSearch({
  run,
  state,
  alive = () => true,
  delay = 500,
  schedule = setTimeout,
  cancel = clearTimeout,
}) {
  let query = "",
    revision = 0,
    timer = null,
    due = false,
    running = false,
    composing = false,
    lastCompleted = null,
    phase = "idle",
    failure = null;
  const emit = () => {
    if (alive())
      state({
        query,
        phase,
        error: failure,
        busy: running || timer !== null || due || composing,
      });
  };
  const clear = () => {
    if (timer !== null) cancel(timer);
    timer = null;
    due = false;
  };
  async function start() {
    if (!alive() || composing || query.length < 2) return;
    if (running) {
      due = true;
      return;
    }
    clear();
    const submitted = query,
      stamp = revision;
    running = true;
    phase = "loading";
    failure = null;
    emit();
    try {
      await run(submitted);
      if (stamp === revision && alive()) {
        lastCompleted = submitted;
        phase = "complete";
      }
    } catch (error) {
      if (stamp === revision && alive()) {
        failure = error;
        phase = "error";
      }
    } finally {
      running = false;
      if (!alive()) {
        clear();
        return;
      }
      if (due && !composing && query.length >= 2) {
        due = false;
        void start();
      } else emit();
    }
  }
  return {
    input(value, isComposing = false) {
      clear();
      revision++;
      failure = null;
      query = value.normalize("NFKC").trim();
      composing = isComposing;
      if (composing || query.length < 2) phase = "idle";
      else if (query === lastCompleted) phase = "complete";
      else {
        phase = "waiting";
        timer = schedule(() => {
          timer = null;
          void start();
        }, delay);
      }
      emit();
    },
    submit() {
      if (composing) return;
      if (running && phase === "loading") return;
      clear();
      if (query.length < 2) {
        phase = "idle";
        emit();
        return;
      }
      void start();
    },
  };
}
