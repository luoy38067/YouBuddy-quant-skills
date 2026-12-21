# 综合全核心资产轮动策略回测报告

> 运行 ID：{{run_id}}  
> 回测区间：{{start}} ~ {{end}}（{{trading_days}} 个交易日）  
> 策略：动量 {{lookback_momentum}} 日 + 低波 {{lookback_volatility}} 日排名轮动，最多 {{max_positions}} 只等权（缓冲带 {{rank_buffer}}）  
> 标的池：{{universe}}；基准：{{benchmark}}；单边费率：{{fee_bps}}bp

## 一、结论摘要

- 策略区间收益：{{total_return}}（年化 {{annualized_return}}）
- 最大回撤：{{max_drawdown}}；夏普：{{sharpe}}
- 基准区间收益：{{benchmark_total_return}}；超额：{{excess_return}}
- 调仓事件 {{rebalance_events}} 次，成交 {{trade_count}} 笔，总费用 {{fee_total}}

## 二、收益与风险

| 指标 | 策略 | 基准 |
|---|---:|---:|
| 区间收益 | | |
| 年化收益 | | |
| 年化波动率 | | |
| 最大回撤 | | |
| 夏普 | | |
| 日胜率 | | |

## 三、轮动行为分析

- 调入（rank_in）/调出（rank_out）次数与时间分布；
- 持仓集中度：双核/多核期内的标的切换频率；
- 换手 concentrated 在哪些月份；是否与基准回撤区间重合。

## 四、期末持仓

| 代码 | 权重 |
|---|---:|

## 五、数据质量与校验

- verifier 结论：{{verification_grade}}（警告数 {{warning_count}}）；
- 数据截止日、ETF 池口径披露（占位池需注明）、缺失行情提示。

## 六、风险提示与方法论声明

本报告为历史数据回测，不构成投资建议；结果受费率、成交价假设
（收盘信号次日开盘成交、盘中定时调仓以次日开盘近似）与标的池
口径（占位池与实际策略池可能不一致）影响。
