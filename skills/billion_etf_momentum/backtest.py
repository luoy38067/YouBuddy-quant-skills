"""百亿ETF动量轮动策略（billion_etf_momentum）回测入口。

Usage:
    python backtest.py <run_manifest.json>

策略算法、调仓规则与撮合口径详见 SKILL.md。

数据口径：交易日历、十九只 ETF 的日频行情与沪深300 基准收盘均由宿主
运行时提供（inputs/ 的 calendar.csv / daily_quote.csv / benchmark.csv），
行情为前复权口径。

执行口径：T 日收盘评估信号并生成挂单，次一交易日开盘市价撮合
（signal_date 与 execution_date 相隔一个交易日）。
"""

from __future__ import annotations

import csv
import json
import math
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine import Inputs, _to_float, _write_csv, compute_metrics, write_json  # noqa: E402

# 与源脚本常量一致（写死，不暴露参数）。
INITIAL_CASH = 1_000_000.0
COMMISSION = 0.0003       # 佣金，双边；ETF 无印花税
MDAYS = 25                # 动量回归使用的收盘根数
NROWS = MDAYS + 5         # 每次取最近 30 根收盘（含预热缓冲）
SCORE_UPPER = 6.0         # 得分上限（开区间）
MIN_SCORE = 0.0           # 得分下限（开区间）
RECENT_DAYS = 3           # 近 3 日跌幅过滤窗口
DROP_THRESHOLD = 0.95     # 单日跌幅 >5% 淘汰
DATA_DIR = Path(__file__).resolve().parent / "data"

ETF_POOL = ["513100", "513030", "518880", "512890", "159915", "511090",
            "513130", "515450", "510300", "510500", "588000", "588200",
            "159792", "512170", "512480", "512880", "512800", "588090", "159819"]


def _round_lots(x: float) -> int:
    # 四舍五入取整（与原始策略一致）。
    return math.floor(x + 0.5)


def _fill_price(x: float) -> float:
    # 成交价按最小报价单位（0.001 元）四舍五入（浮点口径与原始策略撮合一致）。
    return math.floor(x * 1000 + 0.5) / 1000


# ──────────────────────────────────────────────────────────────
# 宿主行情视图：ETF 日频行情（前复权收盘/开盘）
# ──────────────────────────────────────────────────────────────

class EmbeddedModel:
    """宿主 inputs/ ETF 日频行情的只读视图。"""

    def __init__(self, data_dir: Path, inputs_dir: Path):
        opens: Dict[str, Dict[str, float]] = {}
        closes: Dict[str, Dict[str, float]] = {}
        with (inputs_dir / "daily_quote.csv").open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                ticker = (row.get("stock_code") or row.get("TICKER_SYMBOL") or "").strip()
                day = (row.get("trade_date") or row.get("TRADE_DATE") or "").strip()
                if not ticker or not day:
                    continue
                opx = _to_float(row.get("open"))
                cpx = _to_float(row.get("close"))
                if opx is not None and opx > 0:
                    opens.setdefault(ticker, {})[day] = opx
                if cpx is not None and cpx > 0:
                    closes.setdefault(ticker, {})[day] = cpx
        self.opens = opens
        self.closes = closes
        self.sorted_dates: Dict[str, List[str]] = {
            t: sorted(d) for t, d in closes.items()}

    def close(self, ticker: str, date: str) -> Optional[float]:
        return self.closes.get(ticker, {}).get(date)

    def open_price(self, ticker: str, date: str) -> Optional[float]:
        return self.opens.get(ticker, {}).get(date)

    def has_bar(self, date: str) -> bool:
        for ticker in ETF_POOL:
            if date in self.closes.get(ticker, {}):
                return True
        return False

    def tail_closes(self, ticker: str, date: str, n: int) -> List[float]:
        """截至 date（含）的最近 n 根宿主前复权收盘（升序）；不足 n 根返回全部。"""
        dates = self.sorted_dates.get(ticker, [])
        lo, hi = 0, len(dates)
        while lo < hi:
            mid = (lo + hi) // 2
            if dates[mid] <= date:
                lo = mid + 1
            else:
                hi = mid
        idx = lo
        tab = self.closes.get(ticker, {})
        return [tab[d] for d in dates[max(0, idx - n):idx] if d in tab]


# ──────────────────────────────────────────────────────────────
# 信号：动量综合得分（年化收益 × R²，与源脚本 calcMomentumScore 一致）
# ──────────────────────────────────────────────────────────────

def momentum_score(model: EmbeddedModel, ticker: str, trade_date: str
                   ) -> Optional[Tuple[float, bool]]:
    """返回 (score, filtered)；数据不足返回 None（源脚本 invalid 分支）。

    价格序列：截至当日的最近 30 根宿主前复权收盘；
    取最近 25 根收盘 + 当日开盘共 26 点，
    对数价格加权线性回归（指数权重略强化近期）：
      score = (exp(slope×250) − 1) × R²。
    近 3 日出现单日跌幅 >5%（相邻收盘比 <0.95）时 filtered=True。
    """
    series = model.tail_closes(ticker, trade_date, NROWS)
    if len(series) < MDAYS + 1:
        return None

    close_prices = series[-MDAYS:]
    current_open = model.open_price(ticker, trade_date)
    if current_open is None:
        return None

    prices = close_prices + [current_open]
    n = len(prices)
    # 价格非正时对数为空值（与原始引擎一致：求和忽略空值项）
    log_prices = [math.log(p) if p > 0 else None for p in prices]

    weights = [math.exp(0.5 * i / (n - 1 if n > 1 else 1)) for i in range(n)]
    x = list(range(n))
    w_sum = sum(weights)
    wx_sum = sum(weights[i] * x[i] for i in range(n))
    wy_sum = sum(weights[i] * log_prices[i] for i in range(n)
                 if log_prices[i] is not None)
    wxx_sum = sum(weights[i] * x[i] * x[i] for i in range(n))
    wxy_sum = sum(weights[i] * x[i] * log_prices[i] for i in range(n)
                  if log_prices[i] is not None)

    denominator = w_sum * wxx_sum - wx_sum * wx_sum
    if denominator == 0:
        return None

    slope = (w_sum * wxy_sum - wx_sum * wy_sum) / denominator
    intercept = (wxx_sum * wy_sum - wx_sum * wxy_sum) / denominator

    annualized_return = math.exp(slope * 250) - 1

    y_pred = [slope * xi + intercept for xi in x]
    mean_y = wy_sum / w_sum
    ss_res = sum(weights[i] * (log_prices[i] - y_pred[i]) ** 2 for i in range(n)
                 if log_prices[i] is not None)
    ss_tot = sum(weights[i] * (log_prices[i] - mean_y) ** 2 for i in range(n)
                 if log_prices[i] is not None)
    r_squared = 0.0 if ss_tot == 0 else max(0.0, min(1.0, 1.0 - ss_res / ss_tot))

    recent = series[-(RECENT_DAYS + 1):]
    if len(recent) >= 4:
        for i in range(1, len(recent)):
            if recent[i] / recent[i - 1] < DROP_THRESHOLD:
                return (annualized_return * r_squared, True)

    return (annualized_return * r_squared, False)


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
        # 产物
        self.nav_rows: List[Dict[str, object]] = []
        self.trade_rows: List[Dict[str, object]] = []
        self.record_rows: List[Dict[str, object]] = []
        self.event_seq = 0
        # 待执行挂单（评估日收盘生成，次一交易日开盘市价成交）：
        # {signal_date, event_id, selected(Top2)}
        self.pending: Optional[Dict[str, object]] = None

    # ── 单日调仓（源脚本 onBar：日频，Top2 等权差额调仓）──

    # ── 挂单执行（评估日收盘信号 → 次一交易日开盘市价成交，
    #    差额调仓与两阶段结算语义不变）──

    def execute_pending(self, date: str) -> None:
        """执行评估日生成的挂单：signal_date 次一交易日开盘市价成交；
        当日有卖出则不买入（两阶段结算，与源脚本一致），当晚重新
        评估信号生成新挂单，次日继续。"""
        p = self.pending
        if p is None:
            return
        event_id = p["event_id"]
        signal_date = p["signal_date"]
        selected = p["selected"]
        target_weight = 1.0 / len(selected)

        # === 总资产（现金 + 持仓×执行日开盘市价；开盘缺失不计入估值） ===
        pos_mv = 0.0
        for sym, qty in self.pos.items():
            if qty > 0:
                px = self.model.open_price(sym, date)
                if px is not None:
                    pos_mv += qty * px
        total_equity = self.cash + pos_mv
        target_value = total_equity * target_weight

        # === 第一阶段：卖出非目标 + 超配减仓（开盘市价）；有卖出则当日不再买入 ===
        sell_submitted = False

        for sym in list(self.pos.keys()):
            qty = self.pos.get(sym, 0)
            if qty <= 0 or sym in selected:
                continue
            px = self.model.open_price(sym, date)
            if px is None or px <= 0:
                continue                    # 开盘缺失（停牌）：当日不成交
            sell_submitted = True
            self._sell(date, event_id, signal_date, sym, qty, _fill_price(px))

        for sym in selected:
            px = self.model.open_price(sym, date)
            if px is None or px <= 0:
                continue
            existing = self.pos.get(sym, 0)
            diff_value = target_value - existing * px
            if diff_value < 0:
                diff_qty = _round_lots(abs(diff_value) / px / 100) * 100
                sell_qty = min(diff_qty, existing)
                if sell_qty > 0:
                    sell_submitted = True
                    self._sell(date, event_id, signal_date, sym, sell_qty,
                               _fill_price(px))

        if sell_submitted:
            return

        # === 第二阶段：目标 ETF 低配加仓（开盘市价） ===
        # 资金检查按开盘市价计本金与费用；成交价按 0.001 元取整结算。
        for sym in selected:
            px = self.model.open_price(sym, date)
            if px is None or px <= 0:
                continue
            existing = self.pos.get(sym, 0)
            diff_value = target_value - existing * px
            diff_qty = _round_lots(diff_value / px / 100) * 100
            if diff_qty <= 0:
                continue
            self._buy(date, event_id, signal_date, sym, diff_qty, px,
                      _fill_price(px))

    # ── 收盘信号评估（源脚本 onBar 的信号段：生成次一交易日开盘市价挂单）──

    def evaluate_signal(self, date: str) -> None:
        # === 步骤1：计算每只 ETF 的动量得分（池序） ===
        scored: List[Tuple[str, float, bool]] = []
        for sym in ETF_POOL:
            result = momentum_score(self.model, sym, date)
            if result is None:
                continue
            score, filtered = result
            scored.append((sym, score, filtered))
        if not scored:
            self.pending = None
            return

        # === 步骤2：筛选 (0,6) 区间且未被跌幅淘汰，按得分降序取 Top2 ===
        filtered = [(sym, score) for sym, score, flt in scored
                    if MIN_SCORE < score < SCORE_UPPER and not flt]
        if not filtered:
            self.pending = None
            return
        top = sorted(filtered, key=lambda item: item[1], reverse=True)[:2]
        selected = [sym for sym, _ in top]
        self.event_seq += 1
        event_id = f"{date}-scheduled-{self.event_seq:04d}"
        self.pending = {"signal_date": date, "event_id": event_id,
                        "selected": selected}

    def _sell(self, date: str, event_id: str, signal_date: str, ticker: str,
              qty: int, price: float) -> None:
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
            "old_weight": "0.000000", "target_weight": "0.000000",
            "actual_weight": "0.000000"})

    def _buy(self, date: str, event_id: str, signal_date: str, ticker: str,
             qty: int, order_price: float, fill_price: float) -> None:
        # 资金检查按委托价（未取整收盘）计本金与费用；结算按取整后的成交价。
        if qty * order_price * (1 + COMMISSION) > self.cash:
            return                          # 资金不足整单跳过（与原始策略一致）
        cost = qty * fill_price * (1 + COMMISSION)
        self.cash -= cost
        old_qty = self.pos.get(ticker, 0)
        self.pos[ticker] = old_qty + qty
        fee = qty * fill_price * COMMISSION
        self.trade_rows.append({
            "date": date, "ticker": ticker, "side": "buy",
            "quantity": f"{qty:.4f}", "price": f"{fill_price:.6f}", "fee": f"{fee:.8f}"})
        self.record_rows.append({
            "event_id": event_id, "signal_date": signal_date,
            "execution_date": date, "trigger_type": "scheduled",
            "trigger_reason": "daily_rebalance", "ticker": ticker,
            "old_weight": "0.000000", "target_weight": "0.000000",
            "actual_weight": "0.000000"})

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
                # 执行评估日（前一交易日收盘）生成的挂单，再评估当日信号
                self.execute_pending(date)
                self.evaluate_signal(date)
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
            "id": "billion_etf_momentum",
            "name": "百亿ETF动量轮动策略（19 只 ETF 动量打分 Top2 等权 · 日频）",
            "universe": "宽基/行业/海外/商品等 19 只 ETF（固定池）",
            "rebalance": "每日收盘价调仓（动量综合得分 Top2 等权，差额调仓）",
            "position_ratio": 1.0,
            "initial_cash": INITIAL_CASH,
            "commission": COMMISSION,
            "tax": 0.0,
            "embedded_data": [],
            "matching": ("T 日收盘评估信号，次一交易日开盘市价撮合整百股"
                         "（现金不足整单跳过、当日有卖出则不买入的两阶段结算，"
                         "与原始策略规则一致；开盘缺失（停牌）的标的当日不成交；"
                         "宿主行情不含涨跌停参考价，涨跌停拦截不再生效）"),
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
