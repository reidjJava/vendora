let credential = "";
export function configureAuth(value) { credential = value; }
export class ApiError extends Error {
  constructor(message, status = 0) { super(message); this.status = status; }
}
export async function api(path, options = {}) {
  const headers = { Authorization: "tma " + credential };
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  const controller = new AbortController();
  const abort = () => controller.abort();
  options.signal?.addEventListener("abort", abort, { once: true });
  if (options.signal?.aborted) abort();
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; controller.abort(); }, options.timeout || 45000);
  let response, value;
  try {
    response = await fetch("/api" + path, {
      ...options, headers, cache: "no-store", signal: controller.signal,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });
    if (response.status === 413) {
      throw new ApiError("Сервер отклонил слишком большой запрос. Загрузите изображение заново.", 413);
    }
    try { value = await response.json(); }
    catch (error) {
      if (error.name === "AbortError") throw error;
      throw new ApiError("Сервер временно недоступен. Попробуйте открыть панель позже.", response.status);
    }
  } catch (error) {
    if (error.name === "AbortError" && !timedOut) throw error;
    if (error instanceof ApiError) throw error;
    throw new ApiError(timedOut
      ? "Сервер долго не отвечает. Проверьте результат перед повторным действием."
      : "Нет связи с сервером. Проверьте результат перед повторным действием.");
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort", abort);
  }
  if (!response.ok) {
    if (response.status === 401) {
      credential = "";
      window.dispatchEvent(new Event("vendora:authlost"));
    }
    throw new ApiError(value.error || "Не удалось выполнить действие.", response.status);
  }
  return value;
}
