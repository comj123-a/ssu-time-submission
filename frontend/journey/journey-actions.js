// Explicit confirmation contracts. No storage, navigation or DOM side effects.
import { planMatchesPins, planMatchesTimes } from "./personal-constraints.js";

export const stable = (value) =>
  JSON.stringify(value, function (_key, item) {
    return item && typeof item === "object" && !Array.isArray(item)
      ? Object.fromEntries(
          Object.keys(item)
            .sort()
            .map((key) => [key, item[key]]),
        )
      : item;
  });
const same = (a, b) => stable(a) === stable(b);
const reject = () => {
  throw new Error(
    "제안된 변경 범위를 확인하지 못했어요. 기존 조건은 유지합니다.",
  );
};
const without = (value, keys) =>
  Object.fromEntries(
    Object.entries(value || {}).filter(([key]) => !keys.includes(key)),
  );

export function checkRecoveryRequest(before, after) {
  if (
    !after ||
    !same(
      without(before, ["preferences", "pins"]),
      without(after, ["preferences", "pins"]),
    )
  )
    reject();
  const old = before.preferences || {},
    next = after.preferences || {};
  if (
    !same(
      without(old, ["hardFreeDays", "blockedTimes", "earliestStart"]),
      without(next, ["hardFreeDays", "blockedTimes", "earliestStart"]),
    )
  )
    reject();
  if (
    !after.pins ||
    Object.entries(after.pins).some(([cid, sid]) => before.pins[cid] !== sid)
  )
    reject();
  if (
    !Array.isArray(next.hardFreeDays) ||
    ![stable(old.hardFreeDays || []), "[]"].includes(stable(next.hardFreeDays))
  )
    reject();
  const slots = next.blockedTimes || [];
  if (
    !Array.isArray(slots) ||
    slots.some(
      (slot) => !(old.blockedTimes || []).some((item) => same(item, slot)),
    )
  )
    reject();
  if (
    !Number.isInteger(next.earliestStart ?? 540) ||
    (next.earliestStart ?? 540) < 540 ||
    (next.earliestStart ?? 540) > (old.earliestStart ?? 540)
  )
    reject();
  if (same(before, after)) reject();
  return true;
}

export function checkReplacement(before, after, oldPlan, newPlan, targetId) {
  if (
    !after ||
    !same(without(before, ["general"]), without(after, ["general"])) ||
    !same(
      without(before.general, ["excludedCourseIds"]),
      without(after.general, ["excludedCourseIds"]),
    )
  )
    reject();
  const expected = [
    ...new Set([...(before.general.excludedCourseIds || []), targetId]),
  ].sort();
  if (
    !Array.isArray(after.general.excludedCourseIds) ||
    !same([...after.general.excludedCourseIds].sort(), expected) ||
    expected.length > 30
  )
    reject();
  if (
    !oldPlan.addedCourseIds.includes(targetId) ||
    before.courseIds.includes(targetId) ||
    before.pins[targetId]
  )
    reject();
  const removed = oldPlan.sections.find((s) => s.courseId === targetId);
  const retained = oldPlan.sections.filter((s) => s.courseId !== targetId);
  if (
    !removed ||
    newPlan.credits !== oldPlan.credits ||
    newPlan.sections.length !== oldPlan.sections.length ||
    newPlan.sections.some((s) => s.courseId === targetId)
  )
    reject();
  for (const old of retained) {
    const next = newPlan.sections.find((s) => s.id === old.id);
    if (
      !next ||
      !same(
        [old.courseId, old.professor, old.meetings, old.credits],
        [next.courseId, next.professor, next.meetings, next.credits],
      )
    )
      reject();
  }
  const added = newPlan.sections.filter(
    (s) => !retained.some((old) => old.id === s.id),
  );
  if (added.length !== 1 || added[0].credits !== removed.credits) reject();
  return true;
}

export function checkActionResult(answer, payload, bootstrap) {
  if (
    !answer ||
    !Array.isArray(answer.plans) ||
    !answer.plans.length ||
    answer.plans.length > 3 ||
    answer.meta?.dataVersion !== bootstrap.dataVersion ||
    answer.meta?.sample !== (bootstrap.mode === "sample") ||
    answer.meta?.academicConnected !== (bootstrap.mode === "usaint") ||
    !["complete", "limited"].includes(answer.meta?.status)
  )
    reject();
  for (const plan of answer.plans) {
    if (
      !Array.isArray(plan.sections) ||
      !plan.sections.length ||
      plan.sections.length > 10 ||
      !Array.isArray(plan.addedCourseIds) ||
      !Number.isFinite(plan.credits) ||
      plan.credits > payload.goalCredits ||
      new Set(plan.sections.map((s) => s.courseId)).size !==
        plan.sections.length ||
      !payload.courseIds.every((id) =>
        plan.sections.some((s) => s.courseId === id),
      ) ||
      !planMatchesPins(plan, payload.pins) ||
      !planMatchesTimes(
        plan,
        payload.preferences.blockedTimes || [],
        payload.preferences.earliestStart ?? 540,
      )
    )
      reject();
    const addedIds = plan.sections
      .filter((s) => !payload.courseIds.includes(s.courseId))
      .map((s) => s.courseId)
      .sort();
    if (
      !same([...plan.addedCourseIds].sort(), addedIds) ||
      addedIds.some(
        (id) =>
          bootstrap.catalog.find((c) => c.id === id)?.category !== "교양선택",
      ) ||
      (!payload.general.autoAdd && addedIds.length) ||
      plan.sections.some((s) =>
        payload.general.excludedCourseIds.includes(s.courseId),
      )
    )
      reject();
    if (
      plan.id !==
      plan.sections
        .map((s) => s.id)
        .sort()
        .join("|")
    )
      reject();
    for (const section of plan.sections) {
      const course = bootstrap.catalog.find(
        (c) => c.id === section.courseId && c.eligible,
      );
      if (
        plan.addedCourseIds.includes(section.courseId) &&
        ((Array.isArray(course?.automaticSectionIds) &&
          !course.automaticSectionIds.includes(section.id)) ||
          ((payload.general.fields || []).length &&
            !(course?.generalFields || []).some((f) =>
              payload.general.fields.includes(f),
            )))
      )
        reject();
      if (
        !course ||
        !course.sectionIds.includes(section.id) ||
        course.credits !== section.credits ||
        !Array.isArray(section.matches) ||
        !Array.isArray(section.meetings) ||
        !section.meetings.length ||
        section.meetings.some(
          (m) =>
            !Number.isInteger(m.day) ||
            m.day < 0 ||
            m.day > 4 ||
            !Number.isInteger(m.start) ||
            !Number.isInteger(m.end) ||
            m.start < 540 ||
            m.end > 1440 ||
            m.start >= m.end ||
            (payload.preferences.hardFreeDays || []).includes(m.day),
        )
      )
        reject();
    }
    const meetings = plan.sections.flatMap((s) => s.meetings);
    if (
      meetings.some((a, i) =>
        meetings
          .slice(i + 1)
          .some((b) => a.day === b.day && a.start < b.end && b.start < a.end),
      )
    )
      reject();
    if (
      Math.abs(
        plan.sections.reduce((sum, s) => sum + s.credits, 0) - plan.credits,
      ) > 1e-6
    )
      reject();
  }
  return true;
}
