"""综合全核心资产轮动策略（signal_driven）回测入口。

Usage:
    python backtest.py <run_manifest.json>

信号规则（signal_timing=close）：T 日收盘对 ETF 池内每只标的计算
- 动量：close_t / close_{t-lookback_momentum} - 1；
- 波动率：区间日收益率标准差（越低越好，即"低波"因子）。
综合得分 = 动量排名（降序，越前越优）+ 波动率排名（升序，越低越优），
总分越小越优（恒定仓位，无风控事件）。持仓规则：
- 买入：综合排名前 max_positions 的非持仓标的（受空余仓位限制）；
- 保留：已持有标的综合排名 ≤ max_positions + rank_buffer 则不卖出
  （缓冲带，消除排名临界处的每日进出抖动、降低换手）；
- 卖出：排名跌出缓冲带（或信号数据缺失）目标权重置 0。
执行规则（execution_timing=next_open）：T+1 开盘按目标权重成交，费率 fee_bps。
换仓细节：满仓状态下换仓时，当日仅能发出卖出（slots=0），
买入顺延至卖出成交后的次日（由 slots = max_positions - 当前持仓数 决定）。
"""

from __future__ import annotations

import json
import math
import os
import sys
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine import BacktestEngine, RebalanceEvent  # noqa: E402

# 目标权重整体留出 0.1% 现金缓冲，覆盖交易费用，避免满仓后现金转负。
INVEST_SCALE = 0.999
# 卖出清算的 new_shares 可能残留 IEEE 浮点尘埃（~1e-17 正数，引擎的
# `<= 0.0` 判断不弹出）。份额低于该阈值的持仓视为空仓：不占 slots、
# 不阻碍重新买入、不发无效卖出事件。
DUST_SHARES = 1e-12


class CoreAssetRotationStrategy:
    """动量+低波双因子排名轮动，等权持仓，最多 max_positions 只。"""

    def __init__(self, engine: BacktestEngine):
        self.lookback_momentum = int(engine.params.get("lookback_momentum", 20))
        self.lookback_volatility = int(engine.params.get("lookback_volatility", 20))
        self.max_positions = max(1, int(engine.params.get("max_positions", 5)))
        self.rank_buffer = max(0, int(engine.params.get("rank_buffer", 2)))
        self.weight = INVEST_SCALE / self.max_positions

    def metrics(self, engine: BacktestEngine, ticker: str, date: str) -> Optional[Tuple[float, float]]:
        """返回 (动量, 波动率)；行情不足返回 None。"""
        # 动量需要 lookback+1 个收盘价（首尾比值）；波动率用同一序列的日收益。
        series = engine.inputs.close_series(ticker, date, self.lookback_momentum + 1)
        if series is None:
            return None
        momentum = series[-1] / series[0] - 1.0
        returns = [series[i] / series[i - 1] - 1.0 for i in range(1, len(series))]
        if len(returns) < 2:
            return None
        mean = sum(returns) / len(returns)
        variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
        return momentum, math.sqrt(variance)

    def ranked(self, engine: BacktestEngine, date: str) -> Optional[List[Tuple[str, float, float]]]:
        """综合排名（动量名次 + 低波名次，越小越优）升序的全量列表；无信号返回 None。"""
        scored: List[Tuple[str, float, float]] = []
        for ticker in engine.inputs.universe_at(date):
            pair = self.metrics(engine, ticker, date)
            if pair is None:
                continue
            scored.append((ticker, pair[0], pair[1]))
        if not scored:
            return None
        by_mom = sorted(scored, key=lambda x: (-x[1], x[0]))
        by_vol = sorted(scored, key=lambda x: (x[2], x[0]))
        rank_mom = {t: i for i, (t, _, _) in enumerate(by_mom)}
        rank_vol = {t: i for i, (t, _, _) in enumerate(by_vol)}
        return sorted(scored, key=lambda x: (rank_mom[x[0]] + rank_vol[x[0]], rank_mom[x[0]], x[0]))

    def on_close(self, engine: BacktestEngine, date: str, portfolio) -> None:
        next_day = engine.next_trading_day(date)
        if next_day is None:
            return
        ranked = self.ranked(engine, date)
        if ranked is None:
            return
        rank_pos = {t: i + 1 for i, (t, _, _) in enumerate(ranked)}
        held = {t for t, s in portfolio.shares.items() if s > DUST_SHARES}
        # 缓冲带：已持有标的排名 ≤ max_positions + rank_buffer 则保留不动；
        # 持仓数不变超过 max_positions（持仓数恒 ≤ max_positions），无需额外截断。
        keep_band = self.max_positions + self.rank_buffer
        keep = {t for t in held if rank_pos.get(t, keep_band + 1) <= keep_band}
        for ticker in sorted(held - keep):
            engine.emit(RebalanceEvent(
                event_id=engine.make_event_id(date, "signal"),
                signal_date=date, execution_date=next_day,
                trigger_type="signal", trigger_reason="rank_out",
                targets={ticker: 0.0}))
        # 先卖后买：买入受当前空余仓位限制（满仓换仓时买入顺延一日）。
        slots = self.max_positions - len(held)
        enters = [t for t, _, _ in ranked[: self.max_positions]
                  if t not in held][: max(slots, 0)]
        for ticker in enters:
            engine.emit(RebalanceEvent(
                event_id=engine.make_event_id(date, "signal"),
                signal_date=date, execution_date=next_day,
                trigger_type="signal", trigger_reason="rank_in",
                targets={ticker: self.weight}))

    def describe(self) -> Dict[str, object]:
        return {
            "id": "core_asset_rotation",
            "name": "综合全核心资产轮动",
            "lookback_momentum": self.lookback_momentum,
            "lookback_volatility": self.lookback_volatility,
            "max_positions": self.max_positions,
            "rank_buffer": self.rank_buffer,
        }


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: backtest.py <run_manifest.json>", file=sys.stderr)
        return 2
    engine = BacktestEngine(sys.argv[1])
    result = engine.run(CoreAssetRotationStrategy(engine))
    json.dump(result, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
