export const $ = (id) => document.getElementById(id);
export const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
export let session;
export async function api(
  path,
  body,
  method = body === undefined ? "GET" : "POST",
) {
  const controller = new AbortController(),
    timer = setTimeout(() => controller.abort(), 60000);
  try {
    const response = await fetch(path, {
      method,
      cache: "no-store",
      signal: controller.signal,
      headers: {
        "Content-Type": "application/json",
        ...(session?.csrf ? { "X-SSU-CSRF": session.csrf } : {}),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const value = await response.json();
    if (response.status === 401) {
      location.replace("/login.html");
      throw Error("로그인이 필요해요.");
    }
    if (!response.ok)
      throw Error(value.detail?.message || "요청을 처리하지 못했어요.");
    return value;
  } catch (error) {
    if (error.name === "AbortError")
      throw Error("응답이 늦어지고 있어요. 상태를 새로 확인해 주세요.");
    throw error;
  } finally {
    clearTimeout(timer);
  }
}
export function error(message = "") {
  $("tool-error").textContent = message;
  $("tool-error").hidden = !message;
}
export async function initialize() {
  session = await api("/api/auth/me");
  if (!session.authenticated) {
    location.replace("/login.html");
    throw Error("로그인이 필요해요.");
  }
}
export function download(value, name) {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export async function action(button, perform) {
  button.disabled = true;
  error();
  try {
    await perform();
  } catch (e) {
    error(e.message);
  } finally {
    button.disabled = false;
  }
}
