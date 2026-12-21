// Free of Vite and DOM imports so it runs under `node --test`.

/** Returns a new access token, or null when the session cannot be renewed. */
export type TokenRefresher = (failedToken: string) => Promise<string | null>;

/** Shares one refresh between parallel callers: token rotation would make them revoke each other. */
export function singleFlight(refresh: TokenRefresher): TokenRefresher {
  let inFlight: Promise<string | null> | null = null;
  return (failedToken) => {
    if (!inFlight) {
      inFlight = refresh(failedToken).finally(() => {
        inFlight = null;
      });
    }
    return inFlight;
  };
}

/** Sends a request; on 401 with a bearer token, refreshes once and retries once. */
export async function sendWithRefresh(
  send: (accessToken: string | null | undefined) => Promise<Response>,
  accessToken: string | null | undefined,
  refresh: TokenRefresher,
): Promise<Response> {
  const response = await send(accessToken);
  if (response.status !== 401 || !accessToken) {
    return response;
  }
  const renewed = await refresh(accessToken);
  return renewed ? send(renewed) : response;
}
