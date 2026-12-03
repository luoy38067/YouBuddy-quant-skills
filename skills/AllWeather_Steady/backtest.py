"""全天候稳健配置策略（AllWeather_Steady）回测入口。

Usage:
    python backtest.py <run_manifest.json>

策略算法、调仓规则与撮合口径详见 SKILL.md。

数据口径：交易日历、五只 ETF 的日频行情与沪深300 基准收盘均由宿主
运行时提供（inputs/ 的 calendar.csv / daily_quote.csv / benchmark.csv），
行情为前复权口径；沪深300 基准收盘同时作为月线 MACD 信号源
（覆盖回测区间加 500 交易日 warmup，约两年）。
"""

from __future__ import annotations

import csv
import json
import math
import os
import sys
from bisect import bisect_left, bisect_right
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine import Inputs, _to_float, _write_csv, compute_metrics, write_json  # noqa: E402

# 与源脚本常量一致（写死，不暴露参数）。
INITIAL_CASH = 10_000_000.0
COMMISSION = 0.0003       # 佣金，双边；ETF 无印花税
DIFF_THRESHOLD = 50.0     # 差额调仓触发阈值（元）
DATA_DIR = Path(__file__).resolve().parent / "data"

# 资产池与信号角色（与源脚本一致，固定写死）
ALL_ETFS = ["159949", "513100", "512890", "518880", "511520"]
ETF_GROWTH = "159949"     # 创业板50
ETF_OVERSEAS = "513100"   # 纳指
ETF_DIV = "512890"        # 红利低波
ETF_GOLD = "518880"       # 黄金
ETF_BOND = "511520"       # 30年国债


def _round_lots(x: float) -> int:
    # 四舍五入取整（与原始策略一致）。
    return math.floor(x + 0.5)


# ──────────────────────────────────────────────────────────────
# 宿主行情视图：ETF 日频行情（前复权 open/close）/ 沪深300 基准（信号源）
# ──────────────────────────────────────────────────────────────

class EmbeddedModel:
    """宿主 inputs/ 行情文件的只读视图。"""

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
        # 有序日期索引（信号计算用）
        self.sorted_dates: Dict[str, List[str]] = {
            t: sorted(d) for t, d in closes.items()}
        self.sorted_open_dates: Dict[str, List[str]] = {
            t: sorted(d) for t, d in opens.items()}

        # 沪深300 基准收盘（宿主提供，信号源兼基准）
        self.idx: Dict[str, float] = {}
        with (inputs_dir / "benchmark.csv").open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                day = (row.get("date") or row.get("TRADE_DATE") or "").strip()
                raw = (row.get("close") or row.get("CLOSE_INDEX") or "").strip()
                if day and raw:
                    self.idx[day] = float(raw)
        self.idx_dates = sorted(self.idx)

    def open_price(self, ticker: str, date: str) -> Optional[float]:
        return self.opens.get(ticker, {}).get(date)

    def close(self, ticker: str, date: str) -> Optional[float]:
        return self.closes.get(ticker, {}).get(date)

    def close_at_or_before(self, ticker: str, date: str) -> Optional[float]:
        series = self.closes.get(ticker)
        if not series:
            return None
        dates = self.sorted_dates[ticker]
        idx = bisect_right(dates, date) - 1
        return series[dates[idx]] if idx >= 0 else None

    def has_bar(self, date: str) -> bool:
        """当日任意标的在册行情（onBar 触发条件，与源脚本消息表一致）。"""
        for ticker in ALL_ETFS:
            if date in self.opens.get(ticker, {}) or date in self.closes.get(ticker, {}):
                return True
        return False

    def closes_before(self, ticker: str, date: str) -> List[Tuple[str, float]]:
        """TRADE_DATE < date 的 (day, close) 升序序列（信号口径，严格小于）。"""
        series = self.closes.get(ticker)
        if not series:
            return []
        dates = self.sorted_dates[ticker]
        idx = bisect_left(dates, date)
        return [(d, series[d]) for d in dates[:idx]]

    def idx_closes_before(self, date: str) -> List[Tuple[str, float]]:
        """指数 TRADE_DATE < date 的 (day, close) 升序序列（严格小于）。"""
        k = bisect_left(self.idx_dates, date)
        return [(d, self.idx[d]) for d in self.idx_dates[:k]]

    def idx_first_day_of_year(self, year: int) -> Optional[str]:
        prefix = f"{year:04d}-"
        days = [d for d in self.idx_dates if d.startswith(prefix)]
        return days[0] if days else None


# ──────────────────────────────────────────────────────────────
# 信号：月线 MACD 柱值 / 红利年度涨幅 / 四档目标仓位
# ──────────────────────────────────────────────────────────────

def _monthly_macd(pairs: List[Tuple[str, float]]) -> float:
    """月线 MACD 柱值（与源脚本一致）：
    按自然月聚合取当月最后一根收盘价（数据升序，含当月已走交易日），
    EMA12/EMA26/DEA 递推（首值 = 首根收盘 / 首根 DIF），
    返回 DIF - DEA（与 MACD 柱 2*(DIF-DEA) 同号，判 >0 等价）。"""
    if len(pairs) < 2:
        return 0.0
    monthly: List[float] = []
    cur_ym = None
    last_close = 0.0
    for day, close in pairs:                      # pairs 已按日期升序
        ym = (int(day[:4]), int(day[5:7]))
        if ym != cur_ym:
            if cur_ym is not None:
                monthly.append(last_close)
            cur_ym = ym
        last_close = close
    monthly.append(last_close)
    n = len(monthly)
    if n < 2:
        return 0.0
    ema12 = monthly[0]
    ema26 = monthly[0]
    dif_prev = ema12 - ema26
    dea_prev = dif_prev
    for i in range(1, n):
        c = monthly[i]
        ema12 += (c - ema12) * 2.0 / 13.0
        ema26 += (c - ema26) * 2.0 / 27.0
        dif = ema12 - ema26
        dea_prev += (dif - dea_prev) * 2.0 / 10.0
        dif_prev = dif
    return dif_prev - dea_prev


def _zf(model: EmbeddedModel, trade_date: str) -> float:
    """红利低波年度涨幅（与源脚本一致）：
    (截至昨日收盘 - 去年12/20~12/31最后一个收盘) / 去年收盘 × 100。"""
    pairs = model.closes_before(ETF_DIV, trade_date)
    if not pairs:
        return 0.0
    today_close = pairs[-1][1]
    year = int(trade_date[:4])
    lo, hi = f"{year - 1:04d}-12-20", f"{year - 1:04d}-12-31"
    old_close = 0.0
    for day, close in pairs:
        if lo <= day <= hi:
            old_close = close                     # 升序遍历取窗口内最后一个
    if old_close <= 0.0:
        return 0.0
    return (today_close - old_close) / old_close * 100.0


def is_annual_first_day(model: EmbeddedModel, trade_date: str) -> bool:
    """年度首个交易日：沪深300 当年最小交易日 == 当日（与源脚本一致）。"""
    return model.idx_first_day_of_year(int(trade_date[:4])) == trade_date


def target_weights(model: EmbeddedModel, trade_date: str) -> Dict[str, float]:
    """四档目标仓位（与源脚本逐行一致，含牛市增强与黄金不对称保留）。"""
    macd_growth = _monthly_macd(model.closes_before(ETF_GROWTH, trade_date))
    macd_overseas = _monthly_macd(model.closes_before(ETF_OVERSEAS, trade_date))
    macd_gold = _monthly_macd(model.closes_before(ETF_GOLD, trade_date))
    macd_div = _monthly_macd(model.closes_before(ETF_DIV, trade_date))
    macd_300 = _monthly_macd(model.idx_closes_before(trade_date))
    zf = _zf(model, trade_date)

    # —— 仓位1：创业板50 > 纳指 > 红利 > 债券 ——
    if macd_growth > 0.0:
        f1 = ETF_GROWTH
    elif macd_overseas > 0.0:
        f1 = ETF_OVERSEAS
    elif zf > -6.0:
        f1 = ETF_DIV
    else:
        f1 = ETF_BOND

    # —— 仓位2：红利（月线确认）/ 债券 ——
    if zf > -6.0 and macd_div > 0.0:
        f2 = ETF_DIV
    else:
        f2 = ETF_BOND

    # —— 仓位3：黄金 / 红利（保留原版"黄金不对称"）——
    if macd_gold > 0.0:
        f3 = ETF_GOLD
    else:
        f3 = ETF_GOLD
        if macd_300 > 0.0 and zf > -6.0:
            f3 = ETF_DIV

    # —— 仓位4：仓位1为权益 → 红利；否则债券 ——
    if f1 in (ETF_GROWTH, ETF_OVERSEAS):
        f4 = ETF_DIV
    else:
        f4 = ETF_BOND

    w1, w2, w3, w4 = 0.30, 0.20, 0.20, 0.30
    # —— 牛市增强：权益 + 黄金双强 → 仓位1上调、仓位4下调 ——
    if f1 in (ETF_GROWTH, ETF_OVERSEAS) and f3 == ETF_GOLD:
        w1, w4 = 0.40, 0.20

    # —— 合并同标的 ——
    target = {sym: 0.0 for sym in ALL_ETFS}
    target[f1] += w1
    target[f2] += w2
    target[f3] += w3
    target[f4] += w4
    return target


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
        # 组合状态：pos 为有序 dict，键序 = 建仓顺序（新标的追加表尾）
        self.cash = INITIAL_CASH
        self.pos: Dict[str, int] = {}
        self.last_month = 0
        # 产物
        self.nav_rows: List[Dict[str, object]] = []
        self.trade_rows: List[Dict[str, object]] = []
        self.record_rows: List[Dict[str, object]] = []
        self.event_seq = 0

    def prev_trading_day(self, date: str) -> Optional[str]:
        index = self.inputs.calendar.index(date) if date in self.inputs.calendar else -1
        return self.inputs.calendar[index - 1] if index > 0 else None

    def _pos_mv_close(self, date: str) -> float:
        # 持仓市值：当日收盘估值（停牌用最近可得收盘，与源脚本一致）。
        mv = 0.0
        for ticker, qty in self.pos.items():
            price = (self.model.close(ticker, date)
                     or self.model.close_at_or_before(ticker, date) or 0.0)
            mv += qty * price
        return mv

    # ── 年度首个交易日：先清仓全部持仓（卖单即时成交回款）──

    def annual_clear(self, date: str, event_id: str, signal_date: str) -> None:
        for ticker in list(self.pos.keys()):
            qty = self.pos.get(ticker, 0)
            if qty <= 0:
                continue
            price = self.model.open_price(ticker, date)
            if price is None or price <= 0:
                continue                          # 当日无行情不下单（与源脚本一致）
            fee = qty * price * COMMISSION
            self.cash += qty * price - fee
            del self.pos[ticker]
            self.trade_rows.append({
                "date": date, "ticker": ticker, "side": "sell",
                "quantity": f"{qty:.4f}", "price": f"{price:.6f}", "fee": f"{fee:.8f}"})
            self.record_rows.append({
                "event_id": event_id, "signal_date": signal_date,
                "execution_date": date, "trigger_type": "scheduled",
                "trigger_reason": "annual_first_trading_day_reset", "ticker": ticker,
                "old_weight": "0.000000", "target_weight": "0.000000",
                "actual_weight": "0.000000"})

    # ── 月度调仓（源脚本 onBar：每月首个交易日；差额法调仓到目标权重）──

    def rebalance(self, date: str, target: Dict[str, float], event_id: str,
                  signal_date: str) -> None:
        tot = self.cash + self._pos_mv_close(date)
        if not math.isfinite(tot) or tot <= 0.0:
            return

        def opx(ticker: str) -> Optional[float]:
            # 仅当日在册行情可成交（msg.keys() 语义），停牌缺失不得伪造。
            price = self.model.open_price(ticker, date)
            return price if price is not None and price > 0 else None

        # 按资产池固定顺序逐单提交（买卖交错）
        orders: List[Tuple[str, str, int, float, float]] = []
        for ticker in ALL_ETFS:
            price = opx(ticker)
            if price is None:
                continue                          # 停牌无行情：跳过调仓
            wt = target[ticker]
            target_val = tot * wt
            cur_qty = self.pos.get(ticker, 0)
            diff = target_val - cur_qty * price
            if diff > DIFF_THRESHOLD:
                lots = _round_lots(diff / price / 100) * 100   # 四舍五入整百
                if lots > 0:
                    orders.append(("buy", ticker, lots, price, wt))
            elif diff < -DIFF_THRESHOLD:
                sqty = _round_lots(-diff / price / 100) * 100
                if sqty > cur_qty:
                    sqty = cur_qty
                if sqty > 0:
                    orders.append(("sell", ticker, sqty, price, wt))
        if not orders:
            return

        # ── 撮合（按订单提交顺序逐单处理）：卖单即时成交回款；买单按
        #    提交时点可用现金检查（金额+佣金不足整单跳过），通过即预扣
        #    现金，随后成交并更新持仓（新标的建仓追加）。
        passed: List[Tuple[str, int, float]] = []
        for typ, ticker, qty, price, wt in orders:
            if typ == "sell":
                fee = qty * price * COMMISSION
                self.cash += qty * price - fee
                old_qty = self.pos.get(ticker, 0)
                self.pos[ticker] = old_qty - qty
                if self.pos[ticker] <= 0:
                    del self.pos[ticker]              # 清仓删行，其余相对序不变
                self.trade_rows.append({
                    "date": date, "ticker": ticker, "side": "sell",
                    "quantity": f"{qty:.4f}", "price": f"{price:.6f}", "fee": f"{fee:.8f}"})
                self.record_rows.append({
                    "event_id": event_id, "signal_date": signal_date,
                    "execution_date": date, "trigger_type": "scheduled",
                    "trigger_reason": "monthly_first_trading_day_rebalance", "ticker": ticker,
                    "old_weight": f"{old_qty * price / tot:.6f}",
                    "target_weight": f"{wt:.6f}",
                    "actual_weight": f"{self.pos.get(ticker, 0) * price / tot:.6f}"})
            else:
                cost = qty * price * (1 + COMMISSION)
                if cost > self.cash:
                    continue                          # 资金不足整单跳过
                self.cash -= cost                     # 预扣现金
                passed.append((ticker, qty, price))
        for ticker, qty, price in passed[::-1]:       # 通过检查的买单依次成交（与原始策略成交顺序一致）
            old_qty = self.pos.get(ticker, 0)
            self.pos[ticker] = old_qty + qty          # 新标的建仓追加
            fee = qty * price * COMMISSION
            self.trade_rows.append({
                "date": date, "ticker": ticker, "side": "buy",
                "quantity": f"{qty:.4f}", "price": f"{price:.6f}", "fee": f"{fee:.8f}"})
            self.record_rows.append({
                "event_id": event_id, "signal_date": signal_date,
                "execution_date": date, "trigger_type": "scheduled",
                "trigger_reason": "monthly_first_trading_day_rebalance", "ticker": ticker,
                "old_weight": f"{old_qty * price / tot:.6f}",
                "target_weight": f"{target.get(ticker, 0.0):.6f}",
                "actual_weight": f"{(old_qty + qty) * price / tot:.6f}"})

    # ── 逐日净值（收盘价盯市，停牌用最近可得收盘）──

    def mark(self, date: str) -> float:
        value = self.cash
        for ticker, qty in self.pos.items():
            price = (self.model.close(ticker, date)
                     or self.model.close_at_or_before(ticker, date))
            if price is not None:
                value += qty * price
        return value

    def run(self) -> Dict[str, object]:
        nav_values: List[float] = []
        for date in self.dates:
            if self.model.has_bar(date):
                month = int(date[:4]) * 100 + int(date[5:7])
                if month != self.last_month:
                    self.last_month = month
                    signal_date = self.prev_trading_day(date) or date
                    self.event_seq += 1
                    event_id = f"{date}-scheduled-{self.event_seq:04d}"
                    # 年度首个交易日 → 先清仓再按目标建仓（清仓与重建各记一个事件，
                    # 同日同标的的一卖一买分属不同 event_id，满足 (event_id,ticker) 唯一）
                    if is_annual_first_day(self.model, date):
                        self.annual_clear(date, event_id, signal_date)
                        self.event_seq += 1
                        event_id = f"{date}-scheduled-{self.event_seq:04d}"
                    target = target_weights(self.model, date)
                    self.rebalance(date, target, event_id, signal_date)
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
        metrics = compute_metrics(self, nav_values)  # 只用比例，归一化无影响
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
                price = self.model.close_at_or_before(ticker, date)
                if price is not None:
                    value = self.pos[ticker] * price
                    rows.append({"ticker": ticker,
                                 "weight": f"{value / total:.6f}", "as_of": date})
        _write_csv(self.staging / "latest_holdings.csv", ["ticker", "weight", "as_of"], rows)

    def describe(self) -> Dict[str, object]:
        return {
            "id": "AllWeather_Steady",
            "name": "全天候稳健配置策略（五资产月频宏观轮动）",
            "universe": "创业板50 / 纳指 / 红利低波 / 黄金 / 30年国债 五只 ETF（固定池）",
            "rebalance": "每月首个交易日（年度首个交易日先清仓再建仓），开盘价撮合、收盘价估值",
            "position_ratio": 1.0,
            "initial_cash": INITIAL_CASH,
            "commission": COMMISSION,
            "tax": 0.0,
            "embedded_data": [],
            "matching": ("执行日开盘价整百股撮合（卖单即时回款、买单现金不足整单跳过、"
                         "差额阈值以下不动；无涨跌停拦截，与原始策略一致；"
                         "行情为宿主前复权口径）"),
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
