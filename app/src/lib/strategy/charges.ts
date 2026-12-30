/**
 * Zerodha's charges on one round trip of a bought option - an estimate of what
 * the contract note will show, so paper and backtest results can be read after
 * costs.
 *
 * Rates from https://zerodha.com/charges, F&O - Options, read 2026-11-19. They
 * change; this is the one place to update them. Checked against the contract
 * note of 19 Nov: two round trips (TITAN, ASHOKLEY, about 9-10k of premium
 * each way) estimate to about 137 against 138 charged.
 *
 * Only executed orders are charged - a cancelled or rejected order costs
 * nothing - so a paper or backtest trade, which is always a filled buy and a
 * filled sell, is two orders.
 */
export const CHARGE_RATES = {
  /** Flat, per executed order. */
  brokeragePerOrder: 20,
  /** On the sell side, on premium. */
  sttSellPct: 0.15,
  /** NSE, on premium, both sides. */
  exchangePct: 0.03553,
  /** Per crore of premium turnover. */
  sebiPerCrore: 10,
  /** On the buy side. */
  stampBuyPct: 0.003,
  /** On brokerage + exchange charges + SEBI fee. */
  gstPct: 18,
} as const;

/**
 * Kotak Neo, for backtest results only (2026-11-25, as Gaurav gave it): no
 * brokerage, and so no GST - only the statutory charges, which are the same at
 * any broker. The live desk still trades through Zerodha and keeps
 * CHARGE_RATES above. scripts/backtest/backtest/charges.py holds the same
 * numbers; tests/test_charges.py fails when the two disagree.
 */
export const BACKTEST_CHARGE_RATES = {
  /** Flat, per executed order. */
  brokeragePerOrder: 0,
  /** On the sell side, on premium. */
  sttSellPct: 0.15,
  /** NSE, on premium, both sides. */
  exchangePct: 0.03553,
  /** Per crore of premium turnover. */
  sebiPerCrore: 10,
  /** On the buy side. */
  stampBuyPct: 0.003,
  /** On brokerage + exchange charges + SEBI fee. */
  gstPct: 0,
} as const;

/**
 * The stock itself, intraday (backtest A/B/C-EQ): equity intraday statutory rates, with Kotak
 * Neo's no brokerage and no GST. scripts/backtest/backtest/charges.py EQUITY_INTRADAY_RATES holds
 * the same numbers; tests/test_charges.py fails when the two disagree.
 */
export const BACKTEST_EQUITY_INTRADAY_RATES = {
  /** Flat, per executed order. */
  brokeragePerOrder: 0,
  /** On the sell side, on the traded value. */
  sttSellPct: 0.025,
  /** NSE, both sides. */
  exchangePct: 0.00297,
  /** Per crore of turnover. */
  sebiPerCrore: 10,
  /** On the buy side. */
  stampBuyPct: 0.003,
  /** On brokerage + exchange charges + SEBI fee. */
  gstPct: 0,
} as const;

/**
 * The stock itself, bought for delivery (2026-12-24; the base of the MTF rates below): equity delivery
 * statutory rates - STT 0.1% on the buy and on the sell, stamp duty 0.015% on the buy - with Kotak
 * Neo's no brokerage and no GST. The DP charge on a delivery sale is not included.
 * scripts/backtest/backtest/charges.py EQUITY_DELIVERY_RATES holds the same numbers;
 * tests/test_charges.py fails when the two disagree.
 */
export const BACKTEST_EQUITY_DELIVERY_RATES = {
  /** Flat, per executed order. */
  brokeragePerOrder: 0,
  /** On the buy side, on the traded value. */
  sttBuyPct: 0.1,
  /** On the sell side, on the traded value. */
  sttSellPct: 0.1,
  /** NSE, both sides. */
  exchangePct: 0.00297,
  /** Per crore of turnover. */
  sebiPerCrore: 10,
  /** On the buy side. */
  stampBuyPct: 0.015,
  /** On brokerage + exchange charges + SEBI fee. */
  gstPct: 0,
} as const;

/**
 * The stock bought on Kotak Neo's Margin Trading Facility (backtest MTF-1M / MTF-3M, 2026-12-29): the
 * delivery rates above, plus 0.041% a day on the 75% Kotak lends (a flat 4x), Rs 20 to pledge and Rs 20
 * to release the shares, and a DP charge of 0.05% of the sale (at least Rs 30), with GST. Why each of
 * these is in scripts/backtest/backtest/charges.py MTF_RATES, which holds the same numbers;
 * tests/test_charges.py fails when the two disagree.
 */
export const BACKTEST_MTF_RATES = {
  brokeragePerOrder: 0,
  sttBuyPct: 0.1,
  sttSellPct: 0.1,
  exchangePct: 0.00297,
  sebiPerCrore: 10,
  stampBuyPct: 0.015,
  gstPct: 18,
  /** Of the buy, lent by Kotak. */
  fundedPct: 75,
  /** A day, on the lent money, for every calendar day from the buy to the sale. */
  interestPctPerDay: 0.041,
  /** Once to pledge, once to release. */
  pledgeRupees: 20,
  /** Of the sale, but at least dpMinRupees. */
  dpPct: 0.05,
  dpMinRupees: 30,
} as const;

export type ChargeRates = { [K in keyof typeof CHARGE_RATES]: number } & { sttBuyPct?: number };

/** Who the charges are estimated for, as the page names them. */
export function brokerName(rates: ChargeRates): string {
  return rates === BACKTEST_CHARGE_RATES ? "Kotak Neo" : "Zerodha";
}

export interface Charges {
  brokerage: number;
  stt: number;
  exchange: number;
  sebi: number;
  stamp: number;
  gst: number;
  total: number;
}

/** Charges on one bought-and-sold option: buy and sell values are premium x quantity. */
export function roundTripCharges(buyValue: number, sellValue: number, rates: ChargeRates = CHARGE_RATES): Charges {
  const turnover = buyValue + sellValue;
  const brokerage = 2 * rates.brokeragePerOrder;
  const stt = (sellValue * rates.sttSellPct) / 100 + (buyValue * (rates.sttBuyPct ?? 0)) / 100;
  const exchange = (turnover * rates.exchangePct) / 100;
  const sebi = (turnover * rates.sebiPerCrore) / 1e7;
  const stamp = (buyValue * rates.stampBuyPct) / 100;
  const gst = ((brokerage + exchange + sebi) * rates.gstPct) / 100;
  return { brokerage, stt, exchange, sebi, stamp, gst, total: brokerage + stt + exchange + sebi + stamp + gst };
}

const IST_OFFSET_MS = 5.5 * 60 * 60 * 1000;
const istDay = (ms: number) => Math.floor((ms + IST_OFFSET_MS) / 86_400_000);

/** Everything one MTF trade costs; `days` are the calendar days from the buy to the sale. */
export function mtfCharges(buyValue: number, sellValue: number, days: number): number {
  const r = BACKTEST_MTF_RATES;
  const interest = ((buyValue * r.fundedPct) / 100) * (r.interestPctPerDay / 100) * days;
  const fees = 2 * r.pledgeRupees + Math.max(r.dpMinRupees, (sellValue * r.dpPct) / 100);
  return roundTripCharges(buyValue, sellValue, r).total + interest + fees * (1 + r.gstPct / 100);
}

/** The estimate for a closed trade, or 0 when it has no sell yet. */
export function tradeCharges(
  trade: {
    qty: number;
    buy: { price: number; at?: number };
    sell: { price: number; at?: number } | null;
    side?: string;
    instrument?: { type?: string; product?: string | null } | null;
  },
  rates: ChargeRates = CHARGE_RATES
): number {
  if (!trade.sell) return 0;
  const entry = trade.buy.price * trade.qty;
  const exit = trade.sell.price * trade.qty;
  // A backtest stock bought on MTF (MTF-1M / MTF-3M): delivery rates + interest, pledge and DP.
  if (trade.instrument?.type === "EQ" && trade.instrument.product === "MTF") {
    return mtfCharges(entry, exit, istDay(trade.sell.at ?? 0) - istDay(trade.buy.at ?? 0));
  }
  // A backtest stock bought for delivery (stored A-H1EQ / B-H1EQ runs, removed 2026-12-30): equity delivery rates.
  if (trade.instrument?.type === "EQ" && trade.instrument.product === "CNC") {
    return roundTripCharges(entry, exit, BACKTEST_EQUITY_DELIVERY_RATES).total;
  }
  // A backtest cash trade (A/B/C-EQ): equity intraday rates. `buy` is its entry and `sell` its
  // exit, so a short sold at the entry and bought back at the exit.
  if (trade.instrument?.type === "EQ") {
    return trade.side === "SHORT"
      ? roundTripCharges(exit, entry, BACKTEST_EQUITY_INTRADAY_RATES).total
      : roundTripCharges(entry, exit, BACKTEST_EQUITY_INTRADAY_RATES).total;
  }
  return roundTripCharges(entry, exit, rates).total;
}
