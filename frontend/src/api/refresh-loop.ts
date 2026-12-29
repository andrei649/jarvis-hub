/* HUD v2 · when the live data is read again (AUD-18).

   Every 30 seconds while the hub answers. After a read that did not reach it, again after 2, 4, 8 and
   16 seconds and then every 30, so that a hub that was restarted is on the page within seconds. */
export const REFRESH_MS = 30_000;
export const RETRY_MS = [2_000, 4_000, 8_000, 16_000];

/** `refresh` answers whether it reached the hub. The next one is timed from its end, so two never overlap. */
export function startRefreshLoop(refresh: () => Promise<boolean>): { stop(): void } {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let stopped = false;
  let missed = 0;
  const turn = async () => {
    const reached = await refresh().catch(() => false);
    if (stopped) return;
    missed = reached ? 0 : missed + 1;
    timer = setTimeout(() => { void turn(); }, missed ? RETRY_MS[missed - 1] ?? REFRESH_MS : REFRESH_MS);
  };
  void turn();
  return { stop() { stopped = true; clearTimeout(timer); } };
}
