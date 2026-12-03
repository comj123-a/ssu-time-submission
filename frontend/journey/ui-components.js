// Apply real Bootstrap/Minty components, without changing events, values or
// native <dialog> semantics. Repeated calls are safe for dynamic detail content.
export function enhanceControls(root) {
  for (const element of root.querySelectorAll(".primary:not(.btn)"))
    element.classList.add("btn", "btn-primary");
  for (const element of root.querySelectorAll(".secondary:not(.btn)"))
    element.classList.add("btn", "btn-outline-primary");
  for (const element of root.querySelectorAll(
    'input:not([type="radio"]):not([type="checkbox"]):not([type="hidden"]):not([type="search"]):not(.form-control)',
  ))
    element.classList.add("form-control");
  for (const element of root.querySelectorAll("select:not(.form-select)"))
    element.classList.add("form-select");
  for (const element of root.querySelectorAll(
    'input[type="checkbox"]:not(.btn-check):not(.form-check-input)',
  ))
    element.classList.add("form-check-input");
  for (const element of root.querySelectorAll(
    ".mode-chip:not(.badge), .result-badge:not(.badge)",
  ))
    element.classList.add("badge");
}
