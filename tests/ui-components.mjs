import assert from "node:assert/strict";
import { enhanceControls } from "../frontend/journey/ui-components.js";
const element = (classes = [], extra = {}) => {
  const values = new Set(classes);
  return {
    value: "unchanged",
    ...extra,
    classList: {
      add: (...items) => items.forEach((x) => values.add(x)),
      contains: (x) => values.has(x),
    },
    values,
  };
};
const primary = element(["primary"], { disabled: true });
const secondary = element(["secondary"]);
const input = element([], { name: "student-id" });
const check = element([], { checked: true });
const select = element();
const badge = element(["mode-chip"]);
const root = {
  querySelectorAll(selector) {
    const [item, added] = selector.startsWith(".primary")
      ? [primary, "btn"]
      : selector.startsWith(".secondary")
        ? [secondary, "btn"]
        : selector.startsWith("select")
          ? [select, "form-select"]
          : selector.startsWith("input[type")
            ? [check, "form-check-input"]
            : selector.startsWith("input:not")
              ? [input, "form-control"]
              : [badge, "badge"];
    return item.classList.contains(added) ? [] : [item];
  },
};
enhanceControls(root);
enhanceControls(root);
assert(primary.classList.contains("btn-primary"));
assert(secondary.classList.contains("btn-outline-primary"));
assert(input.classList.contains("form-control"));
assert(select.classList.contains("form-select"));
assert(check.classList.contains("form-check-input"));
assert(badge.classList.contains("badge"));
assert.equal(primary.disabled, true);
assert.equal(input.name, "student-id");
assert.equal(check.checked, true);
for (const item of [primary, secondary, input, select, check, badge])
  assert.equal(item.value, "unchanged");
console.log(
  "Bootstrap enhancement: component classes, idempotence and input/state preservation passed.",
);
