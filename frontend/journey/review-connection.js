// Existing local sources only; no review body/path is rendered or kept in browser storage.
export async function mountReviewConnection(root, request, esc) {
  let stopped = false,
    timer = null,
    job = null,
    revision = 0,
    pollPending = false,
    actionPending = false,
    recoverLatest = false,
    failedPolls = 0;
  const alive = () =>
    !stopped && root.isConnected && root.closest("dialog")?.open;
  const stop = () => {
    stopped = true;
    clearTimeout(timer);
  };
  window.addEventListener("pagehide", stop, { once: true });
  root.innerHTML =
    '<p role="status">현재 개설 목록과 기존 강의평을 확인하고 있어요.</p>';
  try {
    const preview = await request("/api/journey/local-reviews");
    if (!alive()) return;
    root.innerHTML = `<p class="small-note">${esc(preview.notice)}</p><fieldset class="review-source-options"><legend>기존 강의평 연결 대상</legend>${
      preview.sources.length
        ? preview.sources
            .map(
              (s) =>
                `<label class="review-source"><input type="checkbox" name="local-review-source" value="${esc(s.id)}" ${s.ready ? "checked" : "disabled"} /><span><strong>${esc(s.courseName)} · ${s.professors.map(esc).join(" / ")}</strong><span>${s.reviewCount}개 원문 · ${esc(s.message)}</span>${s.sections
                  .map(
                    (t) =>
                      `<small>${esc(t.division)}분반 · ${t.credits}학점 · ${t.meetings
                        .map(
                          (m) =>
                            `${["월", "화", "수", "목", "금"][m.day]} ${Math.floor(m.start / 60)}:${String(m.start % 60).padStart(2, "0")}–${Math.floor(m.end / 60)}:${String(m.end % 60).padStart(2, "0")}`,
                        )
                        .map(esc)
                        .join(" / ")}</small>`,
                  )
                  .join("")}</span></label>`,
            )
            .join("")
        : "<p>이 PC에 등록된 기존 강의평 입력이 없어요.</p>"
    }</fieldset><p>${preview.connected ? `현재 ${preview.connectedSections}개 분반에 연결되어 있어요.` : preview.staleBinding ? "과목 또는 계정 정보가 바뀌어 이전 연결을 사용하지 않아요." : "아직 이 계정에 연결되지 않았어요."}</p><div class="action-row"><button type="button" class="primary" id="start-review-analysis">선택한 기존 강의평 연결·분석</button>${preview.connected ? '<button type="button" class="quiet" id="unbind-local-reviews">연결 해제</button>' : ""}</div><section id="analysis-job" aria-label="분석 작업 상태"></section><p id="review-connection-error" role="alert"></p>`;
    const error = (e) => {
      if (alive())
        root.querySelector("#review-connection-error").textContent = e.message;
    };
    const refresh = document.createElement("button");
    refresh.type = "button";
    refresh.className = "secondary";
    refresh.id = "refresh-review-job";
    refresh.textContent = "작업 상태 다시 확인";
    refresh.hidden = true;
    root.append(refresh);
    const clearError = () => {
      failedPolls = 0;
      root.querySelector("#review-connection-error").textContent = "";
      refresh.hidden = true;
    };
    const start = root.querySelector("#start-review-analysis");
    start.disabled = true;
    const unbind = root.querySelector("#unbind-local-reviews");
    if (unbind) unbind.disabled = true;
    const paint = () => {
      if (!alive()) return;
      const active =
        job && ["queued", "running", "committing"].includes(job.state);
      start.disabled =
        actionPending ||
        recoverLatest ||
        active ||
        !preview.sources.some((s) => s.ready);
      if (unbind) unbind.disabled = actionPending || recoverLatest || active;
      refresh.disabled = actionPending || pollPending;
      const area = root.querySelector("#analysis-job");
      if (!job) {
        area.innerHTML = recoverLatest
          ? '<p role="status">분석 접수 여부를 확인해야 해요.</p>'
          : "";
        return;
      }
      area.innerHTML = `<p role="status">${esc(job.phase)}${job.total ? ` · ${job.completed}/${job.total}` : ""}${active && job.cancelRequested ? " · 현재 문장 처리가 끝나면 취소해요." : ""}</p>${active ? `<progress aria-label="${esc(job.phase)}" ${job.total ? `value="${job.completed}" max="${job.total}"` : ""}></progress>` : ""}${job.result ? `<p>${esc(job.result.message)}</p>` : ""}<div class="action-row">${["queued", "running"].includes(job.state) ? `<button type="button" class="secondary" id="cancel-review-job" ${job.cancelRequested ? "disabled" : ""}>분석 취소</button>` : ""}${["cancelled", "failed", "interrupted"].includes(job.state) ? '<button type="button" class="secondary" id="retry-review-job">완료한 항목을 재사용해 재시도</button>' : ""}${job.state === "completed" ? '<button type="button" class="primary" id="apply-review-result">연결 결과 불러오기</button>' : ""}</div><p class="small-note">다른 화면을 사용해도 분석은 계속돼요. 취소는 현재 모델 처리가 끝난 뒤 반영하며 완료한 항목은 재시도에 재사용해요.</p>`;
      area
        .querySelector("#apply-review-result")
        ?.addEventListener("click", () => location.reload());
      for (const [id, action] of [
        ["cancel-review-job", "cancel"],
        ["retry-review-job", "retry"],
      ])
        area.querySelector("#" + id)?.addEventListener("click", async () => {
          await changeJob(
            `/api/journey/analysis-jobs/${encodeURIComponent(job.id)}/${action}`,
            {},
          );
        });
      if (actionPending || recoverLatest)
        area.querySelectorAll("button").forEach((button) => {
          button.disabled = true;
        });
    };
    function schedule(delay = 1500) {
      clearTimeout(timer);
      if (
        !alive() ||
        (!job && !recoverLatest) ||
        actionPending ||
        failedPolls >= 3 ||
        (!recoverLatest &&
          !["queued", "running", "committing"].includes(job.state))
      )
        return;
      timer = setTimeout(refreshJob, delay);
    }
    async function refreshJob() {
      clearTimeout(timer);
      if (!alive() || (!job && !recoverLatest) || pollPending || actionPending)
        return;
      const latest = recoverLatest,
        previous = job,
        identifier = job?.id,
        expected = revision;
      pollPending = true;
      refresh.disabled = true;
      try {
        const value = await request(
          latest
            ? "/api/journey/analysis-jobs"
            : "/api/journey/analysis-jobs/" + encodeURIComponent(identifier),
        );
        if (
          !alive() ||
          expected !== revision ||
          (!latest && job?.id !== identifier)
        )
          return;
        if (latest) acceptLatest(value, previous);
        else {
          job = value;
          clearError();
        }
        paint();
      } catch (e) {
        if (
          !alive() ||
          expected !== revision ||
          (!latest && job?.id !== identifier)
        )
          return;
        failedPolls = [401, 403, 404].includes(e.status) ? 3 : failedPolls + 1;
        error(e);
        refresh.hidden = false;
      } finally {
        pollPending = false;
        if (alive()) {
          refresh.disabled = actionPending;
          schedule(
            failedPolls ? Math.min(1500 * 2 ** failedPolls, 15000) : 1500,
          );
        }
      }
    }
    function acceptLatest(value, previous) {
      job = value.job;
      recoverLatest = false;
      if (!job) {
        failedPolls = 0;
        refresh.hidden = true;
        if (!root.querySelector("#review-connection-error").textContent)
          error(
            new Error(
              "접수된 분석 작업이 없어요. 연결 대상을 확인한 뒤 다시 시작해 주세요.",
            ),
          );
      } else if (
        job.id !== previous?.id ||
        job.state !== previous?.state ||
        ["queued", "running", "committing"].includes(job.state)
      ) {
        clearError();
      } else refresh.hidden = true;
    }
    async function changeJob(path, body) {
      if (actionPending) return;
      actionPending = true;
      revision++;
      clearTimeout(timer);
      clearError();
      paint();
      const previous = job;
      try {
        const value = await request(path, body);
        if (!alive()) return;
        job = value;
        recoverLatest = false;
        clearError();
      } catch (e) {
        error(e);
        if (alive() && (!e.status || e.status >= 500 || e.status === 409)) {
          // The mutation may already have succeeded. Read owned status; never
          // repeat a POST just because its response was lost.
          recoverLatest = true;
          try {
            const value = await request("/api/journey/analysis-jobs");
            if (!alive()) return;
            acceptLatest(value, previous);
          } catch {
            if (alive()) {
              failedPolls = 1;
              refresh.hidden = false;
            }
          }
        }
      } finally {
        actionPending = false;
        if (alive()) {
          paint();
          schedule();
        }
      }
    }
    refresh.addEventListener("click", () => {
      failedPolls = 0;
      refreshJob();
    });
    start.addEventListener("click", async () => {
      start.disabled = true;
      try {
        const sourceIds = [
          ...root.querySelectorAll('[name="local-review-source"]:checked'),
        ].map((n) => n.value);
        if (!sourceIds.length)
          throw new Error("연결할 기존 강의평을 선택해 주세요.");
        await changeJob("/api/journey/analysis-jobs", {
          dataVersion: preview.dataVersion,
          sourceIds,
        });
      } catch (e) {
        error(e);
        start.disabled = false;
      }
    });
    root
      .querySelector("#unbind-local-reviews")
      ?.addEventListener("click", async () => {
        try {
          await request("/api/journey/local-reviews", {}, "DELETE");
          location.reload();
        } catch (e) {
          error(e);
        }
      });
    job = (await request("/api/journey/analysis-jobs")).job;
    paint();
    schedule();
  } catch (e) {
    if (alive()) root.textContent = e.message;
  }
  return stop;
}
