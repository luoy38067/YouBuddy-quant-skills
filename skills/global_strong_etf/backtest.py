"""全球强势ETF策略（global_strong_etf）回测入口。

Usage:
    python backtest.py <run_manifest.json>

策略算法、调仓规则与撮合口径详见 SKILL.md。

数据口径：交易日历、二十五只 ETF 的日频行情与沪深300 基准收盘均由宿主
运行时提供（inputs/ 的 calendar.csv / daily_quote.csv / benchmark.csv），
行情为前复权口径；宿主不含最高/最低价，量价结构过滤以日内实体
（开盘/收盘的较小、较大者）替代原始最高/最低价序列。

执行口径：T 日收盘评估信号并生成挂单，次一交易日开盘市价撮合
（signal_date 与 execution_date 相隔一个交易日）；日内止损为上一
交易日行情触发的次日开盘市价卖出；成交量约束不变。
"""

from __future__ import annotations

import csv
import json
import math
import os
import sys
from datetime import date as _date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine import Inputs, _to_float, _write_csv, compute_metrics, write_json  # noqa: E402

# 与源脚本常量一致（写死，不暴露参数）。
INITIAL_CASH = 1_000_000.0
COMMISSION = 0.0003       # 佣金，双边
TAX = 0.0005              # 卖出印花税
MDAYS = 25                # 动量回归收盘根数
NEED_ROWS = MDAYS + 5     # 每次取最近 30 根（含预热缓冲）
SCORE_UPPER = 6.0         # 得分上限（开区间）
VOL_DAYS = 7              # 成交量均量窗口
VOL_THRESHOLD = 2.0       # 昨量 / 均量 阈值
STOPLOSS = -0.03          # 日内跌幅止损
BUY_RATIO = 0.995         # 买入仓位比例
DATA_DIR = Path(__file__).resolve().parent / "data"

ETF_POOL = ['510180', '159915', '588190', '510410', '512290', '512480', '512710',
            '515650', '515070', '516160', '159851', '159637', '512880', '518880',
            '501018', '159985', '159980', '513100', '159509', '513030', '513520',
            '513690', '513130', '159550', '511220']

# 引擎持仓表为固定静态行序（与交易历史无关），表头在前、表尾在后；
# 调仓时按该序构建持仓视图并取第一个有仓位的标的作为当前持仓（与原始引擎一致）。
POS_ROW_ORDER = ['159915', '510180', '510410', '511220', '512290', '512480',
                 '512710', '512880', '513030', '513100', '513690', '515650',
                 '516160', '588190', '159637', '513130', '159851',
                 '159509', '159550', '159985', '159980', '501018', '513520',
                 '515070', '518880']

MOM_OFFSETS = [120, 240, 500, 1000]   # 动量自然日窗口逐级放宽


def _round_lots(x: float) -> int:
    # 四舍五入取整（与原始策略取整口径一致）。
    return math.floor(x + 0.5)


def _fill_price(x: float) -> float:
    # 成交价按最小报价单位（0.001 元）四舍五入（浮点口径与原始策略撮合一致）。
    return math.floor(x * 1000 + 0.5) / 1000


def _d(iso: str) -> _date:
    return _date(int(iso[:4]), int(iso[5:7]), int(iso[8:10]))


# ──────────────────────────────────────────────────────────────
# 宿主行情视图：ETF 日频行情（前复权开盘/收盘/成交量）
# ──────────────────────────────────────────────────────────────

class EmbeddedModel:
    """宿主 inputs/ ETF 日频行情的只读视图。"""

    def __init__(self, data_dir: Path, inputs_dir: Path):
        opens: Dict[str, Dict[str, float]] = {}
        closes: Dict[str, Dict[str, float]] = {}
        vols: Dict[str, Dict[str, float]] = {}
        with (inputs_dir / "daily_quote.csv").open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                ticker = (row.get("stock_code") or row.get("TICKER_SYMBOL") or "").strip()
                day = (row.get("trade_date") or row.get("TRADE_DATE") or "").strip()
                if not ticker or not day:
                    continue
                opx = _to_float(row.get("open"))
                cpx = _to_float(row.get("close"))
                if opx is None or cpx is None:
                    continue              # 价格缺失（停牌等）：不参与信号与撮合
                opens.setdefault(ticker, {})[day] = opx
                closes.setdefault(ticker, {})[day] = cpx
                vx = _to_float(row.get("volume") or row.get("VOL"))
                if vx is not None and vx > 0:
                    vols.setdefault(ticker, {})[day] = vx
        self.opens = opens
        self.closes = closes
        self.vols = vols
        self.sorted_dates: Dict[str, List[str]] = {
            t: sorted(d) for t, d in closes.items()}

    def _bisect_end(self, dates: List[str], trade_date: str) -> int:
        """dates 中严格小于 trade_date 的元素个数。"""
        lo, hi = 0, len(dates)
        while lo < hi:
            mid = (lo + hi) // 2
            if dates[mid] < trade_date:
                lo = mid + 1
            else:
                hi = mid
        return lo

    def window_closes(self, ticker: str, trade_date: str,
                      start_iso: str) -> List[float]:
        """宿主前复权收盘，日期 ∈ [start_iso, trade_date) 升序。"""
        days = self.sorted_dates.get(ticker, [])
        end = self._bisect_end(days, trade_date)
        lo, hi = 0, end
        while lo < hi:
            mid = (lo + hi) // 2
            if days[mid] < start_iso:
                lo = mid + 1
            else:
                hi = mid
        tab = self.closes.get(ticker, {})
        return [tab[d] for d in days[lo:end] if d in tab]

    def window_oc(self, ticker: str, trade_date: str,
                  start_iso: str) -> Tuple[List[Tuple[str, float]], List[Tuple[str, float]]]:
        """日内实体低/高（开盘/收盘的较小、较大者，替代原始最高/最低价），
        日期 ∈ [start_iso, trade_date) 升序。"""
        days = self.sorted_dates.get(ticker, [])
        end = self._bisect_end(days, trade_date)
        lo, hi = 0, end
        while lo < hi:
            mid = (lo + hi) // 2
            if days[mid] < start_iso:
                lo = mid + 1
            else:
                hi = mid
        omap, cmap = self.opens.get(ticker, {}), self.closes.get(ticker, {})
        sel = [d for d in days[lo:end] if d in omap and d in cmap]
        return ([(d, min(omap[d], cmap[d])) for d in sel],
                [(d, max(omap[d], cmap[d])) for d in sel])

    def window_vols(self, ticker: str, trade_date: str,
                    start_iso: str) -> List[float]:
        """成交量（>0），日期 ∈ [start_iso, trade_date) 升序。"""
        days = self.sorted_dates.get(ticker, [])
        end = self._bisect_end(days, trade_date)
        lo, hi = 0, end
        while lo < hi:
            mid = (lo + hi) // 2
            if days[mid] < start_iso:
                lo = mid + 1
            else:
                hi = mid
        tab = self.vols.get(ticker, {})
        return [tab[d] for d in days[lo:end] if d in tab and tab[d] > 0]

    def close(self, ticker: str, date: str) -> Optional[float]:
        return self.closes.get(ticker, {}).get(date)

    def open_price(self, ticker: str, date: str) -> Optional[float]:
        return self.opens.get(ticker, {}).get(date)

    def close_at_or_before(self, ticker: str, date: str) -> Optional[float]:
        series = self.closes.get(ticker)
        if not series:
            return None
        days = self.sorted_dates[ticker]
        idx = self._bisect_end(days, date) - 1
        return series[days[idx]] if idx >= 0 else None

    def has_bar(self, date: str) -> bool:
        for ticker in ETF_POOL:
            if date in self.closes.get(ticker, {}):
                return True
        return False


# ──────────────────────────────────────────────────────────────
# 信号（全部使用截至前一交易日的数据，与源脚本一致）
# ──────────────────────────────────────────────────────────────

def _wregression(log_prices: List[Optional[float]], n: int) -> Optional[Tuple[float, float]]:
    """指数权重加权线性回归，返回 (annualized_return, r_squared)。
    权重 = (1 + i/(n-1)) × 2；对数为空值的项在求和时忽略（与原始引擎一致）。"""
    weights = [(1.0 + 1.0 * i / (n - 1 if n > 1 else 1)) * 2 for i in range(n)]
    x = list(range(n))
    w_sum = sum(weights)
    wx_sum = sum(weights[i] * x[i] for i in range(n))
    wy_sum = sum(weights[i] * log_prices[i] for i in range(n)
                 if log_prices[i] is not None)
    wxx_sum = sum(weights[i] * x[i] * x[i] for i in range(n))
    wxy_sum = sum(weights[i] * x[i] * log_prices[i] for i in range(n)
                  if log_prices[i] is not None)
    denom = w_sum * wxx_sum - wx_sum * wx_sum
    if denom == 0:
        return None
    slope = (w_sum * wxy_sum - wx_sum * wy_sum) / denom
    intercept = (wxx_sum * wy_sum - wx_sum * wxy_sum) / denom
    annualized_return = math.exp(slope * 250) - 1
    y_pred = [slope * xi + intercept for xi in x]
    mean_y = wy_sum / w_sum
    ss_res = sum(weights[i] * (log_prices[i] - y_pred[i]) ** 2 for i in range(n)
                 if log_prices[i] is not None)
    ss_tot = sum(weights[i] * (log_prices[i] - mean_y) ** 2 for i in range(n)
                 if log_prices[i] is not None)
    r_squared = 0.0 if ss_tot == 0 else max(0.0, min(1.0, 1.0 - ss_res / ss_tot))
    return annualized_return, r_squared


def momentum_score(model: EmbeddedModel, ticker: str, trade_date: str) -> Optional[float]:
    """近 25 日动量综合得分（截至昨日收盘，当日价重复尾点）；数据不足返回 None。"""
    td = _d(trade_date)
    series: List[float] = []
    for offset in MOM_OFFSETS:
        start_iso = (td - timedelta(days=offset)).isoformat()
        series = model.window_closes(ticker, trade_date, start_iso)
        if len(series) >= NEED_ROWS:
            break
    if len(series) < MDAYS + 1:
        return None
    close_prices = series[-MDAYS:]
    prices = close_prices + [close_prices[-1]]
    n = len(prices)
    log_prices = [math.log(p) if p > 0 else None for p in prices]
    reg = _wregression(log_prices, n)
    if reg is None:
        return None
    return reg[0] * reg[1]


def check_recent_drop(model: EmbeddedModel, ticker: str, trade_date: str) -> bool:
    """近 3 日（截至昨日）出现单日跌幅超 5% 返回 True（淘汰）。"""
    td = _d(trade_date)
    start_iso = (td - timedelta(days=MDAYS + 5)).isoformat()
    series = model.window_closes(ticker, trade_date, start_iso)
    if len(series) < 4:
        return False
    p = series[-4:]
    if min(p[1] / p[0], p[2] / p[1], p[3] / p[2]) < 0.95:
        return True
    return False


def check_volume_abnormal(model: EmbeddedModel, ticker: str, trade_date: str) -> bool:
    """昨日成交量 / 近 7 日均量 > 2 返回 True（淘汰）。"""
    td = _d(trade_date)
    start_iso = (td - timedelta(days=VOL_DAYS + 5)).isoformat()
    vols = model.window_vols(ticker, trade_date, start_iso)
    if len(vols) < VOL_DAYS + 1:
        return False
    recent = vols[-VOL_DAYS:]
    avg_vol = sum(recent) / len(recent)
    prev_vol = vols[-1]
    if prev_vol > 0 and avg_vol > 0 and prev_vol / avg_vol > VOL_THRESHOLD:
        return True
    return False


def _slope18(model: EmbeddedModel, ticker: str, trade_date: str) -> Optional[float]:
    td = _d(trade_date)
    start_iso = (td - timedelta(days=18 * 2)).isoformat()
    lows, highs = model.window_oc(ticker, trade_date, start_iso)
    if len(lows) < 18:
        return None
    x = [v for _, v in lows[-18:]]
    y = [v for _, v in highs[-18:]]
    n = len(x)
    if n < 2:
        return None
    mx = sum(x) / n
    my = sum(y) / n
    varx = sum((xi - mx) ** 2 for xi in x) / n
    if varx == 0:
        return None
    return sum((x[i] - mx) * (y[i] - my) for i in range(n)) / (n * varx)


def _beta250(model: EmbeddedModel, ticker: str, trade_date: str) -> Optional[float]:
    td = _d(trade_date)
    start_iso = (td - timedelta(days=500)).isoformat()
    lows, highs = model.window_oc(ticker, trade_date, start_iso)
    if len(lows) < 250:
        return None
    x = [v for _, v in lows[-250:]]
    y = [v for _, v in highs[-250:]]
    n = len(x)
    window = 20
    if n < window:
        return None
    slopes: List[float] = []
    for i in range(n - window + 1):
        wx = x[i:i + window]
        wy = y[i:i + window]
        mx = sum(wx) / window
        my = sum(wy) / window
        varx = sum((v - mx) ** 2 for v in wx) / window
        if varx > 0:
            slopes.append(sum((wx[k] - mx) * (wy[k] - my) for k in range(window))
                          / (window * varx))
    if not slopes:
        return None
    m = sum(slopes) / len(slopes)
    std = math.sqrt(sum((s - m) ** 2 for s in slopes) / (len(slopes) - 1))
    return m - 2.0 * std


def _is_above_ma(model: EmbeddedModel, ticker: str, trade_date: str,
                 days: int) -> bool:
    td = _d(trade_date)
    start_iso = (td - timedelta(days=days * 2)).isoformat()
    closes = model.window_closes(ticker, trade_date, start_iso)
    if len(closes) < days:
        return False
    tail = closes[-days:]
    return tail[-1] > sum(tail) / len(tail)


def pass_rsrs(model: EmbeddedModel, ticker: str, trade_date: str) -> bool:
    slope = _slope18(model, ticker, trade_date)
    beta = _beta250(model, ticker, trade_date)
    if slope is None or beta is None or beta == 0:
        return False
    strength = (slope - beta) / abs(beta)
    if slope > beta:
        if strength > 0.15:
            return True
        if strength > 0.03 and _is_above_ma(model, ticker, trade_date, 5):
            return True
        if _is_above_ma(model, ticker, trade_date, 10):
            return True
    return False


def rank_etfs(model: EmbeddedModel, trade_date: str) -> List[Tuple[str, float]]:
    """过滤链路：近3日跌幅 → 动量得分区间 → 成交量异常 → RSRS；按得分降序。"""
    candidates = [t for t in ETF_POOL if not check_recent_drop(model, t, trade_date)]
    scored: List[Tuple[str, float]] = []
    for t in candidates:
        score = momentum_score(model, t, trade_date)
        if score is not None and 0 < score < SCORE_UPPER:
            scored.append((t, score))
    vol_passed = [m for m in scored
                  if not check_volume_abnormal(model, m[0], trade_date)]
    rsrs_passed = [m for m in vol_passed if pass_rsrs(model, m[0], trade_date)]
    rsrs_passed.sort(key=lambda item: item[1], reverse=True)
    return rsrs_passed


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
        self.cash = INITIAL_CASH
        self.pos: Dict[str, int] = {}
        # 当日清空的标的当日仍留在持仓视图、次日隐藏；再次买入后按静态行序
        # 原位恢复可见（与原始引擎持仓表行为一致）。
        self.zero_day: Dict[str, str] = {}   # 标的 -> 清空日期
        self.nav_rows: List[Dict[str, object]] = []
        self.trade_rows: List[Dict[str, object]] = []
        self.record_rows: List[Dict[str, object]] = []
        self.event_seq = 0
        # 待执行挂单（评估日收盘生成，次一交易日开盘市价撮合）：
        # {signal_date, event_id, select(None=清仓挂单)}
        self.pending: Optional[Dict[str, object]] = None

    # ── 订单执行（开盘市价撮合：单笔成交量不超过当日成交量的两成、
    #    成交价按 0.001 元取整结算）──

    def _fill_qty(self, date: str, ticker: str, qty: int) -> int:
        vol = self.model.vols.get(ticker, {}).get(date, 0.0) or 0.0
        max_qty = int(vol * 0.2)
        return min(qty, max_qty)

    def _sell(self, date: str, event_id: str, signal_date: str, ticker: str,
              qty: int) -> int:
        """开盘市价卖出：成交量受当日量两成上限约束；开盘缺失（停牌）
        整单未成交。返回实际成交数量（0 = 整单未成交）。"""
        if qty <= 0:
            return 0
        fill_qty = self._fill_qty(date, ticker, qty)
        if fill_qty <= 0:
            return 0                      # 停牌或成交量不足，整单未成交
        px = self.model.open_price(ticker, date)
        if px is None or px <= 0:
            return 0                      # 开盘缺失（停牌）：当日不成交
        px_ord = _fill_price(px)          # 成交价按最小报价单位取整结算
        fee = fill_qty * px_ord * (COMMISSION + TAX)
        self.cash += fill_qty * px_ord - fee
        old_qty = self.pos.get(ticker, 0)
        new_qty = old_qty - fill_qty
        if new_qty > 0:
            self.pos[ticker] = new_qty
        else:
            self.pos.pop(ticker, None)
            self.zero_day[ticker] = date
        self.trade_rows.append({
            "date": date, "ticker": ticker, "side": "sell",
            "quantity": f"{fill_qty:.4f}", "price": f"{px_ord:.6f}",
            "fee": f"{fee:.8f}"})
        self.record_rows.append({
            "event_id": event_id, "signal_date": signal_date,
            "execution_date": date, "trigger_type": "scheduled",
            "trigger_reason": "daily_rebalance", "ticker": ticker,
            "old_weight": "0.000000", "target_weight": "0.000000",
            "actual_weight": "0.000000"})
        return fill_qty

    def _buy(self, date: str, event_id: str, signal_date: str, ticker: str,
             qty: int) -> int:
        """开盘市价买入：资金检查按委托全量（提交时、开盘市价计），
        成交量受当日量两成上限约束；开盘缺失（停牌）整单未成交。
        返回实际成交数量（0 = 整单未成交）。"""
        if qty <= 0:
            return 0
        px = self.model.open_price(ticker, date)
        if px is None or px <= 0:
            return 0
        if qty * px * (1 + COMMISSION) > self.cash:
            return 0                      # 资金不足整单作废（与原始策略一致）
        fill_qty = self._fill_qty(date, ticker, qty)
        if fill_qty <= 0:
            return 0
        px_ord = _fill_price(px)
        cost = fill_qty * px_ord * (1 + COMMISSION)
        self.cash -= cost
        old_qty = self.pos.get(ticker, 0)
        self.pos[ticker] = old_qty + fill_qty
        fee = fill_qty * px_ord * COMMISSION
        self.trade_rows.append({
            "date": date, "ticker": ticker, "side": "buy",
            "quantity": f"{fill_qty:.4f}", "price": f"{px_ord:.6f}",
            "fee": f"{fee:.8f}"})
        self.record_rows.append({
            "event_id": event_id, "signal_date": signal_date,
            "execution_date": date, "trigger_type": "scheduled",
            "trigger_reason": "daily_rebalance", "ticker": ticker,
            "old_weight": "0.000000", "target_weight": "0.000000",
            "actual_weight": "0.000000"})
        return fill_qty

    # ── 单日调仓（源脚本 onBar → executeRebalance）──

    # ── 挂单执行（评估日收盘信号 → 次一交易日开盘市价撮合，与止损路径
    #    同构；成交量约束不变，开盘缺失（停牌）的标的当日不成交）──

    def execute_pending(self, date: str) -> None:
        """执行评估日生成的挂单（开盘市价撮合发生在 signal_date 的次一
        交易日）；未成交部分当晚重新评估信号（evaluate_signal），
        次日继续尝试。"""
        p = self.pending
        if p is None:
            return
        event_id = p["event_id"]
        signal_date = p["signal_date"]

        # 持仓视图：按静态行序排列，当日清空的标的仍可见（与原始引擎一致）
        view = [s for s in POS_ROW_ORDER
                if self.pos.get(s, 0) > 0 or self.zero_day.get(s) == date]
        # 当前持仓 = 视图中第一个有仓位的标的；仅在本轮执行开头扫描一次，
        # 卖步之后不重扫（与原始策略一致）
        cur = next((s for s in view if self.pos.get(s, 0) > 0), None)

        # 无候选清仓挂单：视图中有仓位的标的按行序开盘市价卖出
        if p["select"] is None:
            for sym in view:
                qty = self.pos.get(sym, 0)
                if qty > 0:
                    self._sell(date, event_id, signal_date, sym, qty)
            return

        select_etf = p["select"]

        # 卖步：仅当视图表头为有仓位标的时执行——当前持仓与新目标不同
        # 则全卖当前持仓（开盘市价）；表头为零仓标的时卖步整体跳过
        # （与原始策略一致）；卖单未成交时当晚重新评估信号、次日继续
        # 尝试卖出原持仓
        if view:
            head = view[0]
            if self.pos.get(head, 0) > 0 and cur != select_etf:
                self._sell(date, event_id, signal_date, head,
                           self.pos.get(head, 0))

        # 买步：当前持仓（本轮开头扫描值）与新目标相同则跳过；否则按
        # 卖单回款后的现金以开盘市价接近全仓买入（与原始策略一致）
        buy_cash = max(self.cash, 0.0)
        if buy_cash <= 0:
            return
        if cur == select_etf:
            return
        px = self.model.open_price(select_etf, date)
        if px is None or px <= 0:
            return                        # 开盘缺失（停牌）：当日不成交
        qty = _round_lots(buy_cash * BUY_RATIO / px / 100) * 100
        if qty > 0:
            self._buy(date, event_id, signal_date, select_etf, qty)

    # ── 收盘信号评估（源脚本 onBar 的信号段：T 日收盘评估 → 生成次日
    #    开盘市价执行挂单）──

    def evaluate_signal(self, date: str) -> None:
        ranked = rank_etfs(self.model, date)
        select = ranked[0][0] if ranked else None
        self.event_seq += 1
        event_id = f"{date}-scheduled-{self.event_seq:04d}"
        self.pending = {"signal_date": date, "event_id": event_id,
                        "select": select}

    # ── 日内止损（源脚本 afterTrading：基于上一交易日行情，跌幅 < -3%
    #    清仓；次日开盘市价卖出）──

    def stop_loss(self, date: str, prev_date: Optional[str]) -> None:
        self.event_seq += 1
        event_id = f"{date}-stoploss-{self.event_seq:04d}"
        model = self.model
        if prev_date is None:
            return
        for sym in POS_ROW_ORDER:
            qty = self.pos.get(sym, 0)
            if qty <= 0:
                continue
            px = model.close(sym, prev_date)
            opx = model.open_price(sym, prev_date)
            if px is None or opx is None or opx <= 0:
                continue
            if (px - opx) / opx < STOPLOSS:
                self._sell(date, event_id, prev_date, sym, qty)

    # ── 逐日净值（收盘价盯市，停牌用最近可得收盘）──

    def mark(self, date: str) -> float:
        value = self.cash
        for ticker, qty in self.pos.items():
            price = self.model.close(ticker, date)
            if price is None:
                price = self.model.close_at_or_before(ticker, date)
            if price is not None:
                value += qty * price
        return value

    def run(self) -> Dict[str, object]:
        nav_values: List[float] = []
        for i, date in enumerate(self.dates):
            if self.model.has_bar(date):
                prev_date = self.dates[i - 1] if i > 0 else None
                self.stop_loss(date, prev_date)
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
            "id": "global_strong_etf",
            "name": "全球强势ETF策略（25 只 ETF 动量打分单票全仓轮动 · 日频）",
            "universe": "宽基/行业/商品/跨境/债券等 25 只 ETF（固定池）",
            "rebalance": "每日收盘评估信号，次一交易日开盘调仓（动量综合得分排名第一全仓持有，差额调仓）",
            "position_ratio": 1.0,
            "initial_cash": INITIAL_CASH,
            "commission": COMMISSION,
            "tax": TAX,
            "embedded_data": [],
            "matching": ("T 日收盘评估信号并生成挂单，次一交易日开盘市价撮合"
                         "整百股（单笔不超过当日成交量两成、现金不足整单跳过，"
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
