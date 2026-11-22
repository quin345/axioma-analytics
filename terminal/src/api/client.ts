// One place for HTTP. Every request goes through getJson().

export class ApiError extends Error {}

// The server answers { "na": reason } (HTTP 200) when the data a panel needs does
// not exist for the selected instrument (e.g. Binance history that needs Fabric,
// or a comparison with no mapped pair). Panels show it as an N/A state, not an
// error: String(err) is "NotAvailable: <reason>" (see ChartCard's emptyReason).
export class NotAvailableError extends ApiError {
  constructor(reason: string) {
    super(reason);
    this.name = "NotAvailable";
  }
}

function notAvailable(body: unknown): string | null {
  if (body === null || typeof body !== "object" || Array.isArray(body)) return null;
  const na = (body as { na?: unknown }).na;
  return typeof na === "string" ? na : null;
}

// The terminal sits behind the pilot login. If the session lapses mid-use the
// API answers 401; send the user to the login page, returning here afterwards.
function checkSession(res: Response): void {
  if (res.status === 401) {
    window.location.assign(
      "/login?next=" + encodeURIComponent(window.location.pathname + window.location.search),
    );
  }
}

function buildUrl(path: string, params?: Record<string, string | number>): URL {
  const url = new URL(path, window.location.origin);
  if (params) {
    for (const [key, value] of Object.entries(params)) {
      url.searchParams.set(key, String(value));
    }
  }
  return url;
}

export async function getJson<T>(
  path: string,
  params?: Record<string, string | number>,
): Promise<T> {
  const res = await fetch(buildUrl(path, params));
  checkSession(res);
  if (!res.ok) {
    throw new ApiError(`${path} returned ${res.status}`);
  }
  const body: unknown = await res.json();
  const na = notAvailable(body);
  if (na !== null) throw new NotAvailableError(na);
  return body as T;
}

// POST with the parameters on the query string, as the Flask routes read them.
export async function postJson<T>(
  path: string,
  params?: Record<string, string | number>,
): Promise<T> {
  const res = await fetch(buildUrl(path, params), { method: "POST" });
  checkSession(res);
  if (!res.ok) {
    throw new ApiError(`${path} returned ${res.status}`);
  }
  return (await res.json()) as T;
}
