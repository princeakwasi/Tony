from __future__ import annotations

import csv
import datetime as dt
import io
from collections import defaultdict

from jarvis.memory.personal import personal

from ._http import get_json, get_text
from .base import Skill, SkillError
from .time_tools import _parse_date

PERIODS = ["this_week", "this_month", "last_month", "this_year", "last_30_days", "all"]


def period_range(period: str, today: dt.date | None = None) -> tuple[dt.date, dt.date]:
    t = today or dt.date.today()
    if period == "this_week":
        return t - dt.timedelta(days=t.weekday()), t
    if period == "this_month":
        return t.replace(day=1), t
    if period == "last_month":
        end = t.replace(day=1) - dt.timedelta(days=1)
        return end.replace(day=1), end
    if period == "this_year":
        return t.replace(month=1, day=1), t
    if period == "last_30_days":
        return t - dt.timedelta(days=30), t
    return dt.date(1970, 1, 1), t


class LogExpense(Skill):
    name = "log_expense"
    description = "Record money the user spent: amount, category (food, transport, rent, bills...), optional note and date."
    keywords = "spent paid expense bought cost money budget track spending"
    parameters = {
        "type": "object",
        "properties": {
            "amount": {"type": "number", "exclusiveMinimum": 0},
            "category": {"type": "string"},
            "note": {"type": "string", "default": ""},
            "date": {"type": "string", "description": "YYYY-MM-DD, default today"},
            "currency": {"type": "string", "description": "ISO code; default from config"},
        },
        "required": ["amount", "category"],
    }

    def run(self, amount: float, category: str, note: str = "", date: str | None = None, currency: str | None = None) -> str:
        cur = (currency or self.ctx.config.get("money", {}).get("currency", "USD")).upper()
        day = _parse_date(date, "date").isoformat() if date else None
        eid = personal(self.ctx.memory).log_expense(amount, cur, category, note, day)
        return f"Logged #{eid}: {amount:,.2f} {cur} on {category}" + (f" ({note})" if note else "")


class ExpenseReport(Skill):
    name = "expense_report"
    description = "Summarise the user's logged spending for a period, totals by category, biggest items."
    keywords = "spending report how much did I spend budget expenses summary month category"
    parameters = {
        "type": "object",
        "properties": {
            "period": {"type": "string", "enum": PERIODS, "default": "this_month"},
            "category": {"type": "string", "default": ""},
        },
    }

    def run(self, period: str = "this_month", category: str = "") -> str:
        start, end = period_range(period)
        rows = personal(self.ctx.memory).expenses_between(start.isoformat(), end.isoformat())
        if category:
            rows = [r for r in rows if category.lower() in r["category"]]
        if not rows:
            return f"No expenses logged for {period.replace('_', ' ')}."
        by_cat: dict[tuple[str, str], float] = defaultdict(float)
        totals: dict[str, float] = defaultdict(float)
        for r in rows:
            by_cat[(r["currency"], r["category"])] += r["amount"]
            totals[r["currency"]] += r["amount"]
        lines = [f"{period.replace('_', ' ')} ({start} to {end}): " + ", ".join(f"{v:,.2f} {c}" for c, v in totals.items())]
        for (cur, cat), v in sorted(by_cat.items(), key=lambda x: -x[1]):
            lines.append(f"  {cat:<15} {v:>12,.2f} {cur}  ({100 * v / totals[cur]:.0f}%)")
        top = sorted(rows, key=lambda r: -r["amount"])[:3]
        lines.append("Biggest: " + "; ".join(f"{r['amount']:,.2f} {r['currency']} {r['category']}"
                                             + (f" ({r['note']})" if r["note"] else "") + f" on {r['day']}" for r in top))
        return "\n".join(lines)


class StockQuote(Skill):
    name = "stock_quote"
    description = "Latest stock price for a ticker symbol (e.g. AAPL, MSFT, TSLA; non-US with suffix like VOD.UK). May be delayed."
    keywords = "stock share price ticker market nasdaq equity"
    parameters = {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}

    def run(self, symbol: str) -> str:
        sym = symbol.strip().lower()
        if "." not in sym:
            sym += ".us"
        text = get_text("https://stooq.com/q/l/", {"s": sym, "f": "sd2t2ohlcv", "h": "", "e": "csv"})
        rows = list(csv.DictReader(io.StringIO(text)))
        if not rows or rows[0].get("Close") in (None, "", "N/D"):
            raise SkillError(f"no quote for '{symbol}' (check the ticker)")
        r = rows[0]
        o, c = float(r["Open"]), float(r["Close"])
        chg = (c - o) / o * 100 if o else 0
        return (f"{symbol.upper()}: {c:,.2f} ({chg:+.2f}% vs open {o:,.2f}), high {float(r['High']):,.2f}, "
                f"low {float(r['Low']):,.2f}, as of {r['Date']} {r['Time']} (source: Stooq, may be delayed)")


COINS = {"btc": "bitcoin", "eth": "ethereum", "sol": "solana", "bnb": "binancecoin", "xrp": "ripple", "ada": "cardano",
         "doge": "dogecoin", "usdt": "tether", "usdc": "usd-coin", "dot": "polkadot", "ltc": "litecoin", "trx": "tron",
         "ton": "the-open-network", "avax": "avalanche-2", "link": "chainlink", "matic": "matic-network"}


class CryptoPrice(Skill):
    name = "crypto_price"
    description = "Current cryptocurrency price and 24h change (bitcoin, ethereum, solana, ...), in USD or another currency."
    keywords = "crypto bitcoin btc ethereum eth coin price cryptocurrency"
    parameters = {
        "type": "object",
        "properties": {"coin": {"type": "string"}, "currency": {"type": "string", "default": "usd"}},
        "required": ["coin"],
    }

    def run(self, coin: str, currency: str = "usd") -> str:
        cid = COINS.get(coin.strip().lower(), coin.strip().lower().replace(" ", "-"))
        cur = currency.strip().lower()
        base = "https://api.coingecko.com/api/v3"
        d = get_json(f"{base}/simple/price", {"ids": cid, "vs_currencies": cur, "include_24hr_change": "true"})
        if cid not in d:
            hits = get_json(f"{base}/search", {"query": coin}).get("coins", [])
            if not hits:
                raise SkillError(f"unknown coin '{coin}'")
            cid = hits[0]["id"]
            d = get_json(f"{base}/simple/price", {"ids": cid, "vs_currencies": cur, "include_24hr_change": "true"})
        p = d.get(cid, {})
        if cur not in p:
            raise SkillError(f"no price in '{currency}'")
        chg = p.get(f"{cur}_24h_change")
        return f"{cid}: {p[cur]:,.6g} {cur.upper()}" + (f" ({chg:+.2f}% 24h)" if chg is not None else "")


class PricingCalculator(Skill):
    name = "pricing_calculator"
    description = ("Work out what to charge as a freelancer: hourly, day and project rates from income goal, costs, tax and "
                   "realistic billable hours.")
    keywords = "price pricing rate charge how much should I charge hourly freelance quote project fee"
    parameters = {
        "type": "object",
        "properties": {
            "target_monthly_income": {"type": "number", "exclusiveMinimum": 0, "description": "take-home goal per month"},
            "monthly_costs": {"type": "number", "minimum": 0, "default": 0, "description": "internet, software, power, etc."},
            "tax_percent": {"type": "number", "minimum": 0, "maximum": 70, "default": 15},
            "billable_hours_per_week": {"type": "number", "exclusiveMinimum": 0, "maximum": 80, "default": 20},
            "weeks_off_per_year": {"type": "number", "minimum": 0, "maximum": 26, "default": 4},
            "project_hours": {"type": "number", "minimum": 0, "description": "optional: estimate for a specific project"},
            "currency": {"type": "string"},
        },
        "required": ["target_monthly_income"],
    }

    def run(self, target_monthly_income: float, monthly_costs: float = 0, tax_percent: float = 15,
            billable_hours_per_week: float = 20, weeks_off_per_year: float = 4, project_hours: float | None = None,
            currency: str | None = None) -> str:
        cur = (currency or self.ctx.config.get("money", {}).get("currency", "USD")).upper()
        yearly_needed = (target_monthly_income + monthly_costs) * 12 / (1 - tax_percent / 100)
        hours = billable_hours_per_week * (52 - weeks_off_per_year)
        floor = yearly_needed / hours
        rec = floor * 1.25  # buffer for unpaid gaps, revisions, slow months
        lines = [
            f"To take home {target_monthly_income:,.0f} {cur}/month after {tax_percent:g}% tax and {monthly_costs:,.0f} {cur} costs,",
            f"you must bill {yearly_needed:,.0f} {cur}/year over ~{hours:,.0f} billable hours.",
            f"  Minimum hourly:     {floor:,.2f} {cur}",
            f"  Recommended hourly: {rec:,.2f} {cur} (+25% buffer for gaps and revisions)",
            f"  Day rate (6 billable h): {rec * 6:,.0f} {cur}",
        ]
        if project_hours:
            lines.append(f"  Project of ~{project_hours:g}h: quote {rec * project_hours * 1.2:,.0f} {cur} "
                         f"(includes 20% scope contingency); never below {floor * project_hours:,.0f} {cur}")
        lines.append("Note: billable hours are usually 50-60% of working hours; finding clients and admin take the rest.")
        return "\n".join(lines)


class LogIncome(Skill):
    name = "log_income"
    description = "Record money the user earned (client payment, salary, sales, side hustle) with source and income stream."
    keywords = "earned income got paid payment received client paid revenue sale made money"
    parameters = {
        "type": "object",
        "properties": {
            "amount": {"type": "number", "exclusiveMinimum": 0},
            "source": {"type": "string", "description": "who paid, e.g. client name or platform"},
            "stream": {"type": "string", "description": "income stream, e.g. freelance, job, product, content", "default": "other"},
            "date": {"type": "string"},
            "currency": {"type": "string"},
        },
        "required": ["amount", "source"],
    }

    def run(self, amount: float, source: str, stream: str = "other", date: str | None = None, currency: str | None = None) -> str:
        cur = (currency or self.ctx.config.get("money", {}).get("currency", "USD")).upper()
        day = _parse_date(date, "date").isoformat() if date else None
        iid = personal(self.ctx.memory).log_income(amount, cur, source, stream, day)
        return f"Logged income #{iid}: {amount:,.2f} {cur} from {source} ({stream})."


class IncomeReport(Skill):
    name = "income_report"
    description = "Income by stream for a period, net after logged expenses, and progress toward the user's monthly income goal."
    keywords = "income report earnings how much did I earn revenue profit net goal progress side hustle"
    parameters = {"type": "object", "properties": {"period": {"type": "string", "enum": PERIODS, "default": "this_month"}}}

    def run(self, period: str = "this_month") -> str:
        start, end = period_range(period)
        pd = personal(self.ctx.memory)
        inc = pd.income_between(start.isoformat(), end.isoformat())
        exp = pd.expenses_between(start.isoformat(), end.isoformat())
        if not inc:
            return f"No income logged for {period.replace('_', ' ')}. Use log_income when you get paid."
        by_stream: dict[tuple[str, str], float] = defaultdict(float)
        tot_in: dict[str, float] = defaultdict(float)
        tot_out: dict[str, float] = defaultdict(float)
        for r in inc:
            by_stream[(r["currency"], r["stream"])] += r["amount"]
            tot_in[r["currency"]] += r["amount"]
        for r in exp:
            tot_out[r["currency"]] += r["amount"]
        lines = [f"Income {period.replace('_', ' ')} ({start} to {end}):"]
        for (cur, s), v in sorted(by_stream.items(), key=lambda x: -x[1]):
            lines.append(f"  {s:<14} {v:>12,.2f} {cur}")
        for cur, v in tot_in.items():
            lines.append(f"Total {v:,.2f} {cur}; expenses {tot_out.get(cur, 0):,.2f}; net {v - tot_out.get(cur, 0):,.2f} {cur}")
        goal = self.ctx.config.get("money", {}).get("monthly_income_goal")
        gcur = self.ctx.config.get("money", {}).get("currency", "USD").upper()
        if goal and period == "this_month" and gcur in tot_in:
            today = dt.date.today()
            pct = 100 * tot_in[gcur] / goal
            pace = 100 * today.day / 30
            lines.append(f"Goal: {tot_in[gcur]:,.0f}/{goal:,.0f} {gcur} ({pct:.0f}%), "
                         + ("on track" if pct >= pace else f"behind pace ({pace:.0f}% of the month gone)"))
        return "\n".join(lines)
