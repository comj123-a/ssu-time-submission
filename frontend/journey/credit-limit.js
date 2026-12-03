// Render the cap and explanations, never the private GPA/transcript.
const esc = (value) =>
  String(value).replace(
    /[&<>"']/g,
    (c) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      })[c],
  );

export function creditLimitNote(limit) {
  if (limit?.kind === "calculated-school-rules") {
    return `<p class="small-note">계산 한도 <strong>${esc(limit.cap)}학점</strong> · 학교 확정값 아님</p><details class="small-note"><summary>계산 근거</summary><ul>${(limit.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("")}</ul><p>${esc(limit.caveat || "")}</p><p>학교에서 확인한 한도가 다르면 입력란을 수정해 주세요. 비우면 계산값을 사용해요.</p></details>`;
  }
  if (limit?.kind === "user-confirmed-school") {
    return `<p class="small-note">직접 확인한 한도 ${esc(limit.cap)}학점 · 자동 조회값 아님</p>`;
  }
  return '<p class="small-note">학교에서 확인한 최대학점 · 비워두면 미확인</p>';
}
