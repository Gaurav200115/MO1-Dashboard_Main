/**
 * Stands in for a scheduler until this runs somewhere it can have one.
 *
 * Next calls `register()` once per server start and awaits it, so the scan is
 * deliberately not awaited here — it takes a couple of minutes and boot must not
 * wait on it. The job itself is idempotent on the settled session, so starting
 * the server repeatedly does the work at most once per session, and starting it
 * the next morning finds the previous evening's report already there.
 *
 * The runtime check has to *wrap* the import rather than guard-and-return above
 * it. Next builds this file for the edge compiler as well, where it replaces
 * NEXT_RUNTIME with a literal — so a positive check folds to `if (false)` and
 * webpack drops the branch. An early return leaves the import reachable, and the
 * edge build then fails on `node:fs/promises` and poisons the whole module graph
 * for every route that shares it.
 */
export async function register(): Promise<void> {
  if (process.env.NEXT_RUNTIME === "nodejs") {
    /*
     * Reach Kite over IPv4. Zerodha accepts orders only from the static IP on
     * the developer profile, and api.kite.trade also answers on IPv6 - a VPS
     * with an IPv6 address could otherwise send an order from an address that
     * was never registered and have it refused. IPv4 first, and no racing the
     * two families, so every order leaves from the one address registered.
     */
    const dns = await import("node:dns");
    const net = await import("node:net");
    dns.setDefaultResultOrder("ipv4first");
    net.setDefaultAutoSelectFamily(false);

    const { kickDailyStartup } = await import("@/lib/startup");
    const { startEodSchedule } = await import("@/lib/eod/schedule");
    const { checkConnection, describeStatus } = await import("@/lib/mongo");

    /*
     * Not awaited, and never fatal. Server selection burns the full 8s timeout
     * when the cluster is unreachable and boot must not sit on that — the desk
     * runs off the Kite feed and the reports on disk, so a dead archive is a
     * line in the log, not a reason to refuse to start. Firing it here also
     * warms the shared pool, so the first archive read does not pay for it.
     */
    void checkConnection().then((status) => {
      if (status.state === "down") console.warn(describeStatus(status));
      else console.log(describeStatus(status));
    });

    /*
     * Not awaited — the scan runs for minutes and boot must not sit on it.
     *
     * On a machine that is restarted every morning this is the trigger that
     * matters. On a hosted one it fires once in the deployment's life and the
     * Kite callback carries every day after it; see runDailyStartup.
     */
    kickDailyStartup("boot");

    /*
     * The one genuinely scheduled thing on the desk: a 21:00 IST scan of the
     * session that just closed. Everything else still hangs off the morning
     * Kite sign-in, which is the only event guaranteed to happen daily on a
     * box that is never restarted.
     *
     * Armed after the boot kick rather than before it so the log reads in the
     * order things happen, and cheap either way — it sets one timer.
     */
    startEodSchedule();

    /*
     * 09:00 IST, Monday to Friday: the Kite sign-in link on Telegram. The
     * sign-in is what starts each day's strategies, and the token dies at 06:00.
     */
    const { startLoginReminder } = await import("@/lib/notify/loginReminder");
    startLoginReminder();

    /*
     * Kotak's feed beside Kite's, compared minute by minute (Kotak move, Stage 2). Only with
     * KOTAK_FEED_SHADOW=true; nothing on the desk reads it.
     */
    const { startKotakFeedShadow } = await import("@/lib/kotak/feedShadow");
    startKotakFeedShadow();

    /*
     * MARKET_DATA=kotak (lib/marketData.ts): the desk's Kotak feed up 08:55-15:40 IST on
     * trading days, and the daily chain started at 08:30 IST - Kotak's login is automatic, so a
     * clock replaces the Kite sign-in as the morning trigger.
     */
    const { onKotakData } = await import("@/lib/marketData");
    if (onKotakData()) {
      const { startKotakMarket } = await import("@/lib/kotak/market");
      startKotakMarket(() => kickDailyStartup("kotak-morning"));
      /*
       * Telegram watch (2026-12-22): nobody signs in any more, so a morning that never got going
       * would go unseen. 09:10 desk ready, feed down/back in market hours, 21:30 scan check.
       */
      const { startKotakMonitor } = await import("@/lib/kotak/monitor");
      startKotakMonitor();
    }

    /*
     * The Swing list (2026-12-30): the leading sectors' stocks read after each 15-minute close, for
     * studying by hand. Read-only, and it waits until the start-up above is over.
     */
    const { startSwing } = await import("@/lib/swing/service");
    startSwing();
  }
}
