"""全球ETF动量轮动策略（Global_ETF_Momentum）回测入口。

Usage:
    python backtest.py <run_manifest.json>

策略算法、调仓规则与撮合口径详见 SKILL.md。

数据口径：交易日历、六只 ETF 的日频行情与沪深300 基准收盘均由宿主
运行时提供（inputs/ 的 calendar.csv / daily_quote.csv / benchmark.csv），
行情为前复权口径。

执行口径：前一交易日收盘评估动量信号，执行日开盘市价撮合（成交价=
执行日开盘价按 0.001 元取整）；估值仍用执行日收盘价。
"""

from __future__ import annotations

import csv
import json
import math
import os
import sys
from bisect import bisect_left, bisect_right
from datetime import date as _date, timedelta
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine import Inputs, _to_float, _write_csv, compute_metrics, write_json  # noqa: E402

# 与源脚本常量一致（写死，不暴露参数）。
INITIAL_CASH = 1_000_000.0
COMMISSION = 0.0003       # 佣金，双边；ETF 无印花税
WINDOW_DAYS = 20          # 动量回看收盘根数（30 自然日窗口内取最近 20 根，与源脚本一致）
LOOKBACK_SPAN = 30        # 信号查询自然日窗口
RETURN_THRESHOLD = 0.001  # 开仓/止损阈值（0.1%）
SWITCH_THRESHOLD = 0.005  # 切换阈值（0.5%）
EQUITY_BUFFER = 0.995     # 满仓买入预留缓冲（与源脚本一致）
DATA_DIR = Path(__file__).resolve().parent / "data"

RISK_ETFS = ["159915", "513300", "518880", "159740", "513030"]
SAFE_ETF = "511880"
ALL_ETFS = [SAFE_ETF] + RISK_ETFS


def _round_lots(x: float) -> int:
    # 四舍五入取整（与原始策略一致）。
    return math.floor(x + 0.5)


def _tick_price(x: float) -> float:
    # 成交价按最小报价单位（0.001 元）取整，与原始策略撮合一致。
    return round(x, 3)


# ──────────────────────────────────────────────────────────────
# 宿主行情视图：ETF 日频行情（前复权开盘/收盘）
# ──────────────────────────────────────────────────────────────

class EmbeddedModel:
    """宿主 inputs/ ETF 日频行情的只读视图。"""

    def __init__(self, data_dir: Path, inputs_dir: Path):
        closes: Dict[str, Dict[str, float]] = {}
        opens: Dict[str, Dict[str, float]] = {}
        with (inputs_dir / "daily_quote.csv").open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                ticker = (row.get("stock_code") or row.get("TICKER_SYMBOL") or "").strip()
                day = (row.get("trade_date") or row.get("TRADE_DATE") or "").strip()
                if not ticker or not day:
                    continue
                cpx = _to_float(row.get("close"))
                if cpx is not None and cpx > 0:
                    closes.setdefault(ticker, {})[day] = cpx
                opx = _to_float(row.get("open"))
                if opx is not None and opx > 0:
                    opens.setdefault(ticker, {})[day] = opx
        self.closes = closes
        self.opens = opens
        self.sorted_dates: Dict[str, List[str]] = {
            t: sorted(d) for t, d in closes.items()}

    def close(self, ticker: str, date: str) -> Optional[float]:
        return self.closes.get(ticker, {}).get(date)

    def open_price(self, ticker: str, date: str) -> Optional[float]:
        return self.opens.get(ticker, {}).get(date)

    def has_bar(self, date: str) -> bool:
        for ticker in ALL_ETFS:
            if date in self.closes.get(ticker, {}):
                return True
        return False

    def window_return(self, ticker: str, trade_date: str) -> Optional[float]:
        """近 20 日收益率（窗口取数与精度口径与源脚本 calcETFReturn 一致）：
        [tradeDate-30 自然日, tradeDate] 窗口内取最近 20 根收盘（含当日），
        不足 2 根返回 None。
        ret = (末根 − 首根) / 首根，结果向零截断保留 4 位小数
        （价格序列为宿主前复权收盘，收益率为标准口径，不再叠加
        源脚本后复权价格的 +1.0 平移）。"""
        start = (_date.fromisoformat(trade_date) - timedelta(days=LOOKBACK_SPAN)).isoformat()
        series = self._window_series(self.closes, self.sorted_dates,
                                     ticker, start, trade_date)
        if len(series) < 2:
            return None
        earliest = Decimal(str(series[0]))
        latest = Decimal(str(series[-1]))
        if earliest <= 0:
            return None
        shifted = (latest - earliest) / earliest
        return float(shifted.quantize(Decimal("0.0001"), rounding=ROUND_DOWN))

    @staticmethod
    def _window_series(table: Dict[str, Dict[str, float]],
                       dates_index: Dict[str, List[str]],
                       ticker: str, start: str, end: str) -> List[float]:
        dates = dates_index.get(ticker, [])
        lo = bisect_left(dates, start)
        hi = bisect_right(dates, end)
        sel = dates[max(lo, hi - WINDOW_DAYS):hi]
        tab = table.get(ticker, {})
        return [tab[d] for d in sel if d in tab]


# ──────────────────────────────────────────────────────────────
# 模拟主流程
# ──────────────────────────────────────────────────────────────

class Backtest:
    def __init__(self, manifest_path: str):
        manifest_path = Path(manifest_path)
        self.run_dir = manifest_path.parent
        with manifest_path.open("r", encoding="utf-8-sig") as handle:
            self.manifest = json.load(handle)
        self.run_id = str(self.manifest.get("run_id") or "")
        params = dict(((self.manifest.get("parameters") or {}).get("structured") or {}))
        self.start = str(params.get("start") or "")
        requested_end = str(params.get("end") or "")
        data_context = dict(self.manifest.get("data_context") or {})
        effective_end = str(data_context.get("effective_end") or
                            data_context.get("data_cutoff") or requested_end)
        self.end = min(requested_end, effective_end) if effective_end else requested_end
        self.inputs = Inputs(self.run_dir)
        self.model = EmbeddedModel(DATA_DIR, self.run_dir / "inputs")
        self.dates = [d for d in self.inputs.calendar if self.start <= d <= self.end]
        self.staging = self.run_dir / "staging"
        self.staging.mkdir(parents=True, exist_ok=True)
        # 组合状态：pos 为有序 dict，键序 = 建仓顺序
        self.cash = INITIAL_CASH
        self.pos: Dict[str, int] = {}
        self.initialized = False
        # 产物
        self.nav_rows: List[Dict[str, object]] = []
        self.trade_rows: List[Dict[str, object]] = []
        self.record_rows: List[Dict[str, object]] = []
        self.event_seq = 0

    def prev_trading_day(self, date: str) -> Optional[str]:
        index = self.inputs.calendar.index(date) if date in self.inputs.calendar else -1
        return self.inputs.calendar[index - 1] if index > 0 else None

    # ── 单日调仓（源脚本 onBar：日频，动量轮动）──

    def on_day(self, date: str) -> None:
        # 首日无前一交易日：当晚生成底仓挂单，次一交易日开盘市价建立
        # （保证 signal_date 与 execution_date 相隔一个交易日）。
        if self.dates and date == self.dates[0]:
            return
        signal_date = self.prev_trading_day(date) or date
        self.event_seq += 1
        event_id = f"{date}-scheduled-{self.event_seq:04d}"

        # === 初始化：首日次日开盘市价买入货币基金建立底仓（仅执行一次）===
        if not self.initialized:
            self.initialized = True
            px = self.model.open_price(SAFE_ETF, date)
            if px is not None and px > 0:
                qty = _round_lots(INITIAL_CASH * EQUITY_BUFFER / px / 100) * 100
                if qty > 0:
                    self._buy(date, event_id, signal_date, SAFE_ETF, qty,
                              _tick_price(px), "initial_position_buy", 0.995,
                              INITIAL_CASH)
            return

        # === 当前持仓 ===
        risky_sym: Optional[str] = None
        for sym in RISK_ETFS:
            if self.pos.get(sym, 0) > 0:
                risky_sym = sym
                break
        has_risky = risky_sym is not None
        current_holding = risky_sym if has_risky else SAFE_ETF

        # === 候选 ETF 近 20 日收益率（截至前一交易日收盘，避免未来数据）===
        rets: Dict[str, float] = {}
        for sym in RISK_ETFS:
            r = self.model.window_return(sym, signal_date)
            if r is not None:
                rets[sym] = r
        if not rets:
            return
        top_sym = max(sorted(rets), key=lambda s: rets[s])
        top_ret = rets[top_sym]

        # === 目标 ETF ===
        if not has_risky:
            target = top_sym if top_ret > RETURN_THRESHOLD else SAFE_ETF
        else:
            cur_ret = rets.get(current_holding)
            if cur_ret is None:
                return
            if cur_ret < -RETURN_THRESHOLD:
                target = SAFE_ETF
            elif current_holding != top_sym and abs(top_ret - cur_ret) > SWITCH_THRESHOLD:
                target = top_sym
            else:
                target = current_holding

        # === 总资产（执行日开盘价估值，用于开盘市价 sizing；无开盘计 0）===
        pos_mv = 0.0
        for sym, qty in self.pos.items():
            px = self.model.open_price(sym, date)
            if px is not None:
                pos_mv += qty * px
        total_equity = self.cash + pos_mv

        # === 第一阶段：卖出非目标（开盘市价，即时回款）；有卖出则当日不再买入 ===
        sell_submitted = False
        for sym in list(self.pos.keys()):
            qty = self.pos.get(sym, 0)
            if qty <= 0 or sym == target:
                continue
            px = self.model.open_price(sym, date)
            if px is None or px <= 0:
                continue
            sell_submitted = True
            fill_price = _tick_price(px)
            self._sell(date, event_id, signal_date, sym, qty, fill_price, total_equity)

        if sell_submitted:
            return

        # === 第二阶段：目标 ETF 调至接近满仓（开盘市价）===
        px = self.model.open_price(target, date)
        if px is None or px <= 0:
            return
        existing = self.pos.get(target, 0)
        target_value = total_equity * EQUITY_BUFFER
        diff = target_value - existing * px
        qty = _round_lots(diff / px / 100) * 100
        if qty > 0:
            self._buy(date, event_id, signal_date, target, qty, _tick_price(px),
                      "daily_rebalance", EQUITY_BUFFER, total_equity)

    def _sell(self, date: str, event_id: str, signal_date: str, ticker: str,
              qty: int, price: float, total_equity: float) -> None:
        fee = qty * price * COMMISSION
        self.cash += qty * price - fee
        old_qty = self.pos.get(ticker, 0)
        self.pos[ticker] = old_qty - qty
        if self.pos[ticker] <= 0:
            del self.pos[ticker]
        self.trade_rows.append({
            "date": date, "ticker": ticker, "side": "sell",
            "quantity": f"{qty:.4f}", "price": f"{price:.6f}", "fee": f"{fee:.8f}"})
        self.record_rows.append({
            "event_id": event_id, "signal_date": signal_date,
            "execution_date": date, "trigger_type": "scheduled",
            "trigger_reason": "daily_rebalance", "ticker": ticker,
            "old_weight": f"{old_qty * price / total_equity:.6f}",
            "target_weight": "0.000000", "actual_weight": "0.000000"})

    def _buy(self, date: str, event_id: str, signal_date: str, ticker: str,
             qty: int, price: float, reason: str, target_weight: float,
             total_equity: float) -> None:
        cost = qty * price * (1 + COMMISSION)
        if cost > self.cash:
            return                          # 资金不足整单跳过
        self.cash -= cost
        old_qty = self.pos.get(ticker, 0)
        self.pos[ticker] = old_qty + qty
        fee = qty * price * COMMISSION
        self.trade_rows.append({
            "date": date, "ticker": ticker, "side": "buy",
            "quantity": f"{qty:.4f}", "price": f"{price:.6f}", "fee": f"{fee:.8f}"})
        self.record_rows.append({
            "event_id": event_id, "signal_date": signal_date,
            "execution_date": date, "trigger_type": "scheduled",
            "trigger_reason": reason, "ticker": ticker,
            "old_weight": f"{old_qty * price / max(total_equity, 1e-9):.6f}",
            "target_weight": f"{target_weight:.6f}",
            "actual_weight": f"{(old_qty + qty) * price / max(total_equity, 1e-9):.6f}"})

    # ── 逐日净值（收盘价盯市，停牌用最近可得收盘）──

    def mark(self, date: str) -> float:
        value = self.cash
        for ticker, qty in self.pos.items():
            price = self.model.close(ticker, date)
            if price is None:
                earlier = [d for d in self.model.sorted_dates.get(ticker, []) if d <= date]
                price = self.model.closes[ticker][earlier[-1]] if earlier else None
            if price is not None:
                value += qty * price
        return value

    def run(self) -> Dict[str, object]:
        nav_values: List[float] = []
        for date in self.dates:
            if self.model.has_bar(date):
                self.on_day(date)
            nav_values.append(self.mark(date))
        return self._write_outputs(nav_values)

    # ── 产物输出（与宿主 verifier 对齐的产物结构）──

    def _write_outputs(self, nav_values: List[float]) -> Dict[str, object]:
        nav0 = nav_values[0] if nav_values and nav_values[0] > 0 else 1.0
        prev: Optional[float] = None
        for date, value in zip(self.dates, nav_values):
            daily_return = 0.0 if not prev else value / prev - 1.0
            prev = value
            self.nav_rows.append({
                "date": date,
                "nav_value": value / nav0,
                "strategy_nav": f"{value / nav0:.12f}",
                "daily_return": f"{daily_return:.12f}"})
        metrics = compute_metrics(self, nav_values)
        write_json(self.staging / "metrics.json", {"contract": "strategy.metrics.v1", **metrics})
        _write_csv(self.staging / "daily_nav.csv",
                   ["date", "strategy_nav", "daily_return"], self.nav_rows)
        self._write_benchmark_nav()
        self._write_holdings()
        _write_csv(self.staging / "trades.csv",
                   ["date", "ticker", "side", "quantity", "price", "fee"], self.trade_rows)
        _write_csv(self.staging / "rebalance_records.csv",
                   ["event_id", "signal_date", "execution_date", "trigger_type",
                    "trigger_reason", "ticker", "old_weight", "target_weight",
                    "actual_weight"], self.record_rows)
        summary = {
            "strategy": self.describe(),
            "start": metrics.get("start"),
            "end": metrics.get("end"),
            "total_return": metrics.get("total_return"),
            "annualized_return": metrics.get("annualized_return"),
            "max_drawdown": metrics.get("max_drawdown"),
            "sharpe": metrics.get("sharpe"),
            "benchmark_total_return": metrics.get("benchmark_total_return"),
            "trading_days": metrics.get("trading_days"),
            "trade_count": len(self.trade_rows),
            "rebalance_events": len({row["event_id"] for row in self.record_rows}),
            "fee_total": metrics.get("total_fee"),
        }
        result = {
            "contract": "strategy_result.v1",
            "status": "computed",
            "run_id": self.run_id,
            "summary": summary,
            "output_files": ["metrics.json", "daily_nav.csv", "benchmark_nav.csv",
                             "latest_holdings.csv", "trades.csv", "rebalance_records.csv"],
        }
        write_json(self.staging / "strategy_result.json", result)
        return result

    def _write_benchmark_nav(self) -> None:
        rows: List[Dict[str, object]] = []
        base: Optional[float] = None
        for row in self.nav_rows:
            date = str(row["date"])
            close = self.inputs.benchmark_close_at_or_before(date)
            if close is not None and base is None:
                base = close
            rows.append({"date": row["date"],
                         "benchmark_nav": f"{close / base:.12f}"
                         if close is not None and base is not None and base > 0 else ""})
        _write_csv(self.staging / "benchmark_nav.csv", ["date", "benchmark_nav"], rows)

    def _write_holdings(self) -> None:
        date = self.dates[-1] if self.dates else ""
        rows: List[Dict[str, object]] = []
        total = self.mark(date) if self.dates else 0.0
        if total > 0:
            for ticker in sorted(self.pos):
                price = self.model.close(ticker, date)
                if price is not None:
                    value = self.pos[ticker] * price
                    rows.append({"ticker": ticker,
                                 "weight": f"{value / total:.6f}", "as_of": date})
        _write_csv(self.staging / "latest_holdings.csv", ["ticker", "weight", "as_of"], rows)

    def describe(self) -> Dict[str, object]:
        return {
            "id": "Global_ETF_Momentum",
            "name": "全球ETF动量轮动策略（五资产动量 + 货币基金防守 · 日频）",
            "universe": "五只风险 ETF（A 股宽基/海外/商品/跨境）+ 货币 ETF（固定池）",
            "rebalance": "每日收盘评估动量信号，次一交易日开盘市价调仓（信号切换/止损），单资产满仓轮动",
            "position_ratio": 1.0,
            "initial_cash": INITIAL_CASH,
            "commission": COMMISSION,
            "tax": 0.0,
            "embedded_data": [],
            "matching": ("执行日开盘市价整百股撮合（现金不足整单跳过；开盘缺失（停牌）"
                         "的标的当日不成交，当晚信号重评次日重试；宿主行情不含涨跌停"
                         "参考价，涨跌停拦截不再生效）"),
        }


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: backtest.py <run_manifest.json>", file=sys.stderr)
        return 2
    backtest = Backtest(sys.argv[1])
    result = backtest.run()
    json.dump(result, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
