---
name: core_asset_rotation
flow_version: 2
kind: strategy_backtest
contract: strategy_backtest.v1
rebalance:
  mode: signal_driven
  signal_timing: close
  execution_timing: next_open
params:
  start: {type: date, required: false, default: "2024-01-02"}
  end: {type: date, required: false, default: today}
  universe: {type: enum, default: CUSTOM}
  tickers: {type: string, default: "510300,159915,512480,512880,512800,512010,518880,513100,513180,510180"}
  benchmark: {type: string, default: "000300"}
  lookback_momentum: {type: integer, default: 20}
  lookback_volatility: {type: integer, default: 20}
  max_positions: {type: integer, default: 5}
  rank_buffer: {type: integer, default: 2}
  fee_bps: {type: number, default: 3}
---

# 综合全核心资产轮动策略回测（signal_driven）

本 skill 复刻"综合全核心资产轮动策略"（导出数据 tag=P_coreassetr）：
在行业/主题 ETF 池内按动量与低波排名构建等权组合，日频调仓，恒定仓位。
宿主负责取数、校验与原子提交；Python 只做策略计算，不接触网络与数据服务凭据。

## 一、策略逻辑

- 标的池：`tickers`（行业/主题 ETF 池，CUSTOM 模式）。
- 信号（T 日收盘，日频）：
  - 动量：`close_t / close_{t-lookback_momentum} - 1`；
  - 低波：区间日收益率标准差（越小越优）；
  - 综合得分 = 动量排名（降序）+ 波动率排名（升序），总分越小越优；
  - 买入：综合排名前 `max_positions` 的非持仓标的，等权持有；
  - 保留：已持有标的综合排名 ≤ `max_positions + rank_buffer` 则不卖出
    （缓冲带，消除排名临界处的每日进出抖动、降低换手；`rank_buffer=0` 关闭）；
  - 卖出：排名跌出缓冲带（或信号数据缺失）的目标权重置 0。
- 执行（T+1 开盘，`execution_timing=next_open`）：
  - 买入：等权 `1/max_positions`（整体留 0.1% 现金缓冲）；
  - 卖出：目标权重 0（清仓）；
  - 满仓换仓时当日仅发卖出，买入顺延至卖出成交次日（空出仓位后才可买）。
- 费用：单边 `fee_bps` 基点（默认 3bp，对应佣金 0.0003；ETF 免印花税）。
- 仓位体制：恒定仓位，无止损/止盈事件。

## 二、执行流（Workflow v2）

1. `build_dataset`：宿主数据集构建器 `multi_asset_backtest_bundle.v2` 拉取交易日历、
   ETF 池与基准日行情（60 交易日 warmup），写入 `inputs/` 并生成数据指纹；
2. `run_backtest`：Python hook `backtest.py` 读取 `run_manifest.json` 与 `inputs/`，
   产出 `staging/` 七类产物，stdout 输出 `strategy_result.v1`（status=computed）；
3. `validate_outputs`：宿主 verifier 按 `strategy_backtest.v1` 做文件级/数据级/
   交叉一致性校验（含 signal_driven 模式规则：trigger_type 必须= signal、
   execution_date 必须是 signal_date 次一交易日）；
4. `commit_run`：宿主把 staging 原子迁移到 outputs，登记行数 + SHA-256，
   状态机置 done（唯一写 done 的路径）。

## 三、输入参数

用户可用 JSON（如 `{"lookback_momentum": 25, "max_positions": 2}`）或
`key=value` 记号（如 `max_positions=2 tickers=510300,513100`）覆盖默认值；
约束：`start < end`。

## 四、输出

- `outputs/daily_nav.csv`：每日净值与收益率；
- `outputs/metrics.json`：收益/波动/回撤/夏普等（strategy.metrics.v1）；
- `outputs/trades.csv`：逐笔成交；
- `outputs/rebalance_records.csv`：调仓事件流水（event_id/signal_date/execution_date/
  trigger_type/trigger_reason/权重三列）；
- `outputs/latest_holdings.csv`：期末持仓；
- `outputs/benchmark_nav.csv`：基准净值；
- `outputs/strategy_result.json`：运行结果摘要。

LLM 收到 `completion_contract.no_more_tools=true` 后不得调用任何工具，
只按 `report.md` 模板生成回测解读报告。

## 五、已知限制

- **ETF 池代码为占位**：导出数据（copy.csv/meta.csv）只给出品种类型
  （行业/主题 ETF），未给出具体代码清单；默认池需在上线前确认替换
  （通过 `tickers` 参数覆盖即可，无需改代码）；
- 原策略为盘中定时调仓（日频），本实现以收盘信号 + 次日开盘近似，
  存在隔夜跳空差异；
- 动量/波动率窗口大于 warmup（60 交易日）时，回测前段数据不足、
  不产生信号，属静默空仓期；
- 满仓换仓时买入顺延一日（先卖后买，两日完成一次换仓）；
- 停牌/缺失开盘价的标的当日跳过成交（不伪造成交）；
- 持仓标的信号数据缺失（如停牌致窗口不足）时视为跌出缓冲带，发出卖出
  （引擎因缺开盘价跳过成交，实际卖出顺延至有价之日）；
- 期末持仓快照可能包含权重 0.000000 的浮点尘埃行（卖出清算的 IEEE 残留，
  引擎按原始份额键输出快照），无经济含义；策略侧已将尘埃视为空仓
  （不占仓位、不阻碍重新买入）；
- 动量并列时按代码升序取前 N。
