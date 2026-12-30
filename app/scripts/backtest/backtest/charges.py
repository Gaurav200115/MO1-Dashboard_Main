"""Charges on one round trip of a bought option - the backtest's copy of
app/src/lib/strategy/charges.ts, so a run's summary can be read after costs.

Backtest results are estimated for **Kotak Neo** (2026-11-25, as Gaurav gave
it): no brokerage and so no GST - only STT, exchange charges, SEBI fee and
stamp duty, the same at any broker. That is charges.ts's BACKTEST_CHARGE_RATES;
the live desk stays on Zerodha (CHARGE_RATES there, ZERODHA_RATES here).

Statutory rates from https://zerodha.com/charges, F&O - Options, read
2026-11-19. They change; update them in charges.ts and here together -
tests/test_charges.py fails when the two disagree. Zerodha's rates were checked
against the contract note of 19 Nov: two round trips estimate to about 137
against 138 charged.

Only executed orders are charged; a backtest trade is always a filled buy and
a filled sell, so two orders.
"""

ZERODHA_RATES = {
    "brokeragePerOrder": 20,    # flat, per executed order
    "sttSellPct": 0.15,         # sell side, on premium
    "exchangePct": 0.03553,     # NSE, on premium, both sides
    "sebiPerCrore": 10,         # per crore of premium turnover
    "stampBuyPct": 0.003,       # buy side
    "gstPct": 18,               # on brokerage + exchange + SEBI
}

# What every backtest run is charged: Kotak Neo - no brokerage, no GST.
RATES = dict(ZERODHA_RATES, brokeragePerOrder=0, gstPct=0)
BROKER = "Kotak Neo"

# The stock itself, bought for delivery (2026-12-24; the base of MTF_RATES below): equity delivery
# statutory rates, with Kotak Neo's no brokerage and no GST as above. From https://zerodha.com/charges,
# Equity - Delivery: STT 0.1% on both the buy and the sell, stamp duty 0.015% on the buy. The DP
# charge a depository takes on each delivery sale (a broker's, not statutory) is not included.
# charges.ts BACKTEST_EQUITY_DELIVERY_RATES holds the same; tests/test_charges.py checks.
EQUITY_DELIVERY_RATES = {
    "brokeragePerOrder": 0,
    "sttBuyPct": 0.1,           # buy side, on the traded value
    "sttSellPct": 0.1,          # sell side, on the traded value
    "exchangePct": 0.00297,     # NSE, both sides
    "sebiPerCrore": 10,
    "stampBuyPct": 0.015,       # buy side
    "gstPct": 0,
}

# The stock itself, intraday (quant idea C1, removed 2026-12-30 - kept so its stored runs still price): equity intraday statutory rates,
# Kotak Neo's no brokerage and no GST. charges.ts BACKTEST_EQUITY_INTRADAY_RATES holds the same.
EQUITY_INTRADAY_RATES = {
    "brokeragePerOrder": 0,
    "sttSellPct": 0.025,        # sell side, on the traded value
    "exchangePct": 0.00297,     # NSE, both sides
    "sebiPerCrore": 10,
    "stampBuyPct": 0.003,       # buy side
    "gstPct": 0,
}

# The stock bought on Kotak Neo's Margin Trading Facility (mtf_swing.py, 2026-12-29). The delivery rates
# above, plus what MTF adds. charges.ts BACKTEST_MTF_RATES holds the same; tests/test_charges.py checks.
#   interest   0.041% a day on the money Kotak lends - its "Trade Free" tariff sheet (July 2026). "Trade
#              Free Pro" pays 9.99% a year, about a third less; which plan he is on is not known, so the
#              dearer one. For every calendar day held: from the day after the buy to the day of the sale.
#   funded     75% of the buy: a flat 4x. Kotak's margin differs by stock and has no history.
#   pledge     Rs 20 to pledge the shares and Rs 20 to release them, each + GST (its MTF page).
#   DP         0.05% of the sale, at least Rs 30, + GST. Kotak's pages say Rs 20 or Rs 30: the higher.
#   brokerage  none: the same tariff sheet has Rs 0 for orders through its API, which is how he orders.
# A trade sold on the day it was bought pays all of it but the interest.
MTF_RATES = dict(EQUITY_DELIVERY_RATES, gstPct=18, fundedPct=75, interestPctPerDay=0.041, pledgeRupees=20,
                 dpPct=0.05, dpMinRupees=30)


def mtf_round_trip(buy_value, sell_value, days, rates=MTF_RATES):
    """Everything one MTF trade costs; `days` are the calendar days from the buy to the sale."""
    interest = buy_value * rates["fundedPct"] / 100 * rates["interestPctPerDay"] / 100 * days
    fees = 2 * rates["pledgeRupees"] + max(rates["dpMinRupees"], sell_value * rates["dpPct"] / 100)
    return round_trip(buy_value, sell_value, rates) + interest + fees * (1 + rates["gstPct"] / 100)


def round_trip(buy_value, sell_value, rates=RATES):
    """Total charges on one bought-and-sold option; values are premium x quantity."""
    turnover = buy_value + sell_value
    brokerage = 2 * rates["brokeragePerOrder"]
    stt = sell_value * rates["sttSellPct"] / 100 + buy_value * rates.get("sttBuyPct", 0) / 100
    exchange = turnover * rates["exchangePct"] / 100
    sebi = turnover * rates["sebiPerCrore"] / 1e7
    stamp = buy_value * rates["stampBuyPct"] / 100
    gst = (brokerage + exchange + sebi) * rates["gstPct"] / 100
    return brokerage + stt + exchange + sebi + stamp + gst


def of_position(position):
    """The estimate for a closed position; 0 while it has no exit, or no prices to price it by."""
    exit_price = getattr(position, "exit_price", None)
    if exit_price is None or getattr(position, "entry", None) is None or not getattr(position, "qty", None):
        return 0.0
    cash = (getattr(position, "context", None) or {}).get("cash")
    if cash and cash.get("product") == "MTF":
        return mtf_round_trip(position.entry * position.qty, position.exit_price * position.qty,
                              (position.exit_at.date() - position.entry_at.date()).days)
    if cash and cash.get("product") == "CNC":
        return round_trip(position.entry * position.qty, position.exit_price * position.qty,
                          EQUITY_DELIVERY_RATES)
    if cash:
        entry, out = position.entry * position.qty, position.exit_price * position.qty
        # A short sells at its entry and buys back at its exit.
        return (round_trip(out, entry, EQUITY_INTRADAY_RATES) if cash.get("side") == "SHORT"
                else round_trip(entry, out, EQUITY_INTRADAY_RATES))
    return round_trip(position.entry * position.qty, position.exit_price * position.qty)
