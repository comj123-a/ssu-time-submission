const $ = (id) => document.getElementById(id);
const esc = (text) =>
  String(text ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const scales = {
  assignment: "낮음: 과제량 적음 · 높음: 과제량 많음",
  teamwork: "낮음: 팀플·발표 적음 · 높음: 팀플·발표 많음",
  exam: "낮음: 시험 부담 낮음 · 높음: 시험 부담 높음",
  difficulty: "낮음: 수업 내용 쉬움 · 높음: 수업 내용 어려움",
  grading: "낮음: 학점 부여 엄격함 · 높음: 학점 부여 후함",
  attendance: "낮음: 출석 자율적 · 높음: 출석 엄격함",
  atmosphere: "낮음: 차분함 · 높음: 활기참",
};
const names = {
  low: "낮음",
  medium: "보통",
  high: "높음",
  unknown: "판단 보류",
  automatic: "자동 분석으로 복원",
};
let view,
  session,
  analyzer = "rules",
  dirty = false,
  saving = false;
const pending = new Map();
let activeKey = "";
const showError = (message = "") => {
  $("audit-error").textContent = message;
  $("audit-error").hidden = !message;
};

async function api(path, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 120000);
  try {
    const r = await fetch(path, {
      method: body ? "PUT" : "GET",
      cache: "no-store",
      signal: controller.signal,
      headers: {
        "Content-Type": "application/json",
        ...(session?.csrf ? { "X-SSU-CSRF": session.csrf } : {}),
      },
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    if (r.status === 401) {
      location.replace("/login.html");
      throw new Error("로그인이 필요해요.");
    }
    const data = await r.json();
    if (!r.ok)
      throw new Error(data.detail?.message || "검수 결과를 확인하지 못했어요.");
    return data;
  } catch (e) {
    if (e.name === "AbortError")
      throw new Error(
        "응답이 늦어지고 있어요. 입력은 유지되니 잠시 후 다시 시도해 주세요.",
      );
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

function label(profile) {
  if (profile.status === "mixed") return "상반된 평가";
  if (profile.value === null)
    return profile.status === "missing" ? "근거 없음" : "판단 보류";
  return profile.value < 0.34 ? "낮음" : profile.value < 0.67 ? "보통" : "높음";
}

function sources() {
  return view.reviews.filter((r) => r.sectionId === $("audit-section").value);
}
function sourceLabel(review, index) {
  const term = review.term;
  return `강의평 ${index + 1}${term?.year && term?.semester ? ` · ${term.year}년 ${term.semester}학기` : ""}`;
}
function sourceChanged() {
  const r = sources().find((r) => r.id === $("audit-source").value);
  $("audit-source-text").textContent =
    r?.text || "이 수업에 연결된 원문이 없어요.";
  $("audit-quote").value = r?.text || "";
}

function modeChanged() {
  const mode = $("audit-level").value;
  const known = ["low", "medium", "high"].includes(mode);
  $("audit-source").disabled = !sources().length;
  $("audit-quote").disabled = !known;
  $("audit-quote").required = known;
  $("audit-reason").required = mode !== "automatic";
  $("audit-reason").minLength = mode === "automatic" ? 0 : 3;
}

function featureChanged() {
  const change = view.state.changes.find(
    (c) =>
      c.sectionId === $("audit-section").value &&
      c.feature === $("audit-feature").value,
  );
  $("audit-scale").textContent = scales[$("audit-feature").value];
  $("audit-level").querySelector('[value="automatic"]').textContent = change
    ? "자동 분석으로 되돌리기"
    : "자동 분석값 사용";
  $("audit-level").value = change?.level || "automatic";
  $("audit-reason").value = change?.reason || "";
  if (change?.reviewId) $("audit-source").value = change.reviewId;
  sourceChanged();
  if (change?.quote) $("audit-quote").value = change.quote;
  activeKey = $("audit-section").value + ":" + $("audit-feature").value;
  const draft = pending.get(activeKey);
  if (draft) {
    $("audit-level").value = draft.level;
    $("audit-source").value = draft.source;
    $("audit-quote").value = draft.quote;
    $("audit-reason").value = draft.reason;
    const source = sources().find((r) => r.id === draft.source);
    $("audit-source-text").textContent = source?.text || "";
  }
  modeChanged();
}

function renderSection() {
  const section = view.sections.find((s) => s.id === $("audit-section").value);
  if (!section) return;
  $("audit-values").innerHTML = Object.entries(view.labels)
    .map(
      ([key, name]) =>
        `<tr><th scope="row">${esc(name)}</th><td>${esc(label(section.automatic[key]))}</td><td>${esc(label(section.effective[key]))}</td><td>${section.effective[key].reviewStatus === "manual" ? "직접 검수" : "자동값"}</td></tr>`,
    )
    .join("");
  $("audit-source").innerHTML = sources()
    .map(
      (r, i) =>
        `<option value="${esc(r.id)}">${esc(sourceLabel(r, i))}</option>`,
    )
    .join("");
  featureChanged();
}

function render() {
  const section = $("audit-section").value;
  const feature = $("audit-feature").value;
  $("audit-notice").textContent = view.notice;
  $("audit-section").innerHTML = view.sections
    .map((s) => {
      const manualCount = Object.values(s.effective).filter(
        (profile) => profile.reviewStatus === "manual",
      ).length;
      const label = [
        s.courseName,
        s.professor,
        s.division ? `${s.division}분반` : "",
      ];
      if (manualCount) label.push(`직접 검수 ${manualCount}항목`);
      return `<option value="${esc(s.id)}">${esc(label.filter(Boolean).join(" · "))}</option>`;
    })
    .join("");
  if (view.sections.some((s) => s.id === section))
    $("audit-section").value = section;
  $("audit-feature").innerHTML = Object.entries(view.labels)
    .map(([key, name]) => `<option value="${key}">${esc(name)}</option>`)
    .join("");
  if (feature in view.labels) $("audit-feature").value = feature;
  const sections = new Map(view.sections.map((s) => [s.id, s]));
  $("audit-history").innerHTML = view.state.history.length
    ? view.state.history
        .map(
          (h) =>
            `<li><strong>${esc(sections.get(h.sectionId)?.courseName || "이전 수업")} · ${esc(view.labels[h.feature])} · ${esc(names[h.level])}</strong><p>${esc(h.reason)}</p><span class="small-note">수정 ${h.revision} · ${esc(new Date(h.updatedAt).toLocaleString("ko-KR"))}</span></li>`,
        )
        .join("")
    : "<li>아직 수정한 항목이 없어요.</li>";
  $("audit-content").hidden = !view.sections.length;
  $("audit-status").textContent = view.sections.length
    ? `분반 ${view.sections.length}개 · 직접 검수 ${view.state.changes.length}항목`
    : "검수할 수업이 없어요.";
  renderSection();
}

async function load() {
  showError();
  const data = await api(
    `/api/journey/review-audit?analyzer=${encodeURIComponent(analyzer)}`,
  );
  if (!data.ready) {
    $("audit-content").hidden = true;
    $("audit-status").textContent = data.message;
    return;
  }
  view = data;
  pending.clear();
  dirty = false;
  render();
}

$("audit-section").addEventListener("change", renderSection);
$("audit-feature").addEventListener("change", featureChanged);
$("audit-source").addEventListener("change", sourceChanged);
$("audit-level").addEventListener("change", modeChanged);
function remember(event) {
  if (
    event.target.id === "audit-feature" ||
    (event.target.id === "audit-source" && $("audit-quote").disabled)
  )
    return;
  pending.set(activeKey, {
    level: $("audit-level").value,
    source: $("audit-source").value,
    quote: $("audit-quote").value,
    reason: $("audit-reason").value,
  });
  dirty = true;
}
$("audit-form").addEventListener("input", remember);
$("audit-form").addEventListener("change", remember);
window.addEventListener("beforeunload", (e) => {
  if (dirty) {
    e.preventDefault();
    e.returnValue = "";
  }
});
$("audit-reload").addEventListener("click", async () => {
  if (
    dirty &&
    !window.confirm("작성 중인 수정 내용을 버리고 최신 값을 불러올까요?")
  )
    return;
  try {
    await load();
  } catch (e) {
    showError(e.message);
  }
});
$("audit-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (saving || !view) return;
  const body = {
    analyzer,
    baseVersion: view.state.baseVersion,
    expectedRevision: view.state.revision,
    sectionId: $("audit-section").value,
    feature: $("audit-feature").value,
    level: $("audit-level").value,
    reason: $("audit-reason").value,
    reviewId: $("audit-source").value || null,
    quote: $("audit-quote").value,
  };
  showError();
  saving = true;
  const form = $("audit-form");
  const controls = [...form.elements];
  const states = controls.map((c) => c.disabled);
  controls.forEach((c) => {
    c.disabled = true;
  });
  try {
    view = await api("/api/journey/review-audit", body);
    pending.delete(body.sectionId + ":" + body.feature);
    dirty = pending.size > 0;
    render();
    $("audit-status").textContent =
      "검수값을 적용했어요. 시간표 화면에서 다시 추천하면 반영됩니다.";
  } catch (e) {
    showError(e.message);
  } finally {
    saving = false;
    controls.forEach((c, i) => {
      c.disabled = states[i];
    });
    modeChanged();
  }
});

try {
  session = await api("/api/auth/me");
  if (!session.user) location.replace("/login.html");
  else {
    const boot = await api("/api/journey/bootstrap");
    const query = new URLSearchParams(location.search).get("analyzer");
    analyzer =
      boot.mode !== "usaint" && ["rules", "sbert-hybrid"].includes(query)
        ? query
        : boot.analyzer || "rules";
    await load();
  }
} catch (e) {
  $("audit-status").textContent = "분석을 불러오지 못했어요.";
  showError(e.message);
}
