---
name: billion_etf_momentum
flow_version: 2
kind: strategy_backtest
contract: strategy_backtest.v1
rebalance:
  mode: scheduled
  frequency: daily
  signal_timing: close
  execution_timing: next_open
params:
  start: {type: date, required: false, default: "2024-01-02"}
  end: {type: date, required: false, default: "2026-11-10"}
  universe: {type: enum, default: CUSTOM}
  benchmark: {type: string, default: "000300"}
---

# 百亿ETF动量轮动策略（19 只 ETF 动量综合得分 Top2 等权 · 日频）

本 skill 复刻原始策略《百亿ETF动量轮动》：宽基/行业/海外/商品等 19 只
ETF 组成固定资产池，每日收盘后计算各 ETF 近 25 日动量综合得分（对数
价格加权线性回归的年化收益 × 拟合优度，近期权重略高），剔除近 3 日出
现单日跌幅超 5% 的标的，在得分区间内按得分降序选取 Top2 等权持有，
于次一交易日开盘按目标市值差额调仓。交易日历、ETF 日频行情（前复权
收盘/开盘，含
信号预热段）与沪深300 基准收盘均由宿主运行时提供（inputs/），
Python 只做策略计算，不接触网络与数据服务凭据。

## 一、策略逻辑

- 资产池：固定十九只 ETF（宽基/行业/海外/商品/债券货币类，代码写死），
  不随运行参数变化。
- 调仓触发：每个交易日（日频）。
- 信号：对每只 ETF 取截至当日的最近 30 根宿主前复权收盘，取最近 25 根
  收盘 + 当日开盘共 26 个点，对对数价格做指数加权线性回归（近期权重
  略高），动量综合得分 = (exp(斜率×250) − 1) × 拟合优度（R² 截断至
  [0,1]）；
  - 近 3 日出现单日跌幅超 5%（相邻收盘比 < 0.95）的标的被淘汰；
  - 开盘价缺失或回归分母为零时该标的当日无效跳过。
- 选股规则（与源脚本逐行一致）：有效标的按得分降序排列，取得分严格
  落在 (0, 6) 开区间内的前 2 名等权持有；无有效标的或全部被淘汰时
  当日不交易。
- 调仓方式：按目标市值差额调仓（目标仓位差额换算整百股数，四舍五入），
  两阶段执行：先卖出非目标持仓与超配减仓，有卖出则当日不再买入；
  无卖出时对低配目标标的补仓。信号为 T 日收盘评估、次一交易日开盘
  市价执行（差额调仓按执行日开盘市价计算）。

## 二、执行流（Workflow v2）

1. `build_dataset`：宿主数据集构建器 `multi_asset_backtest_bundle.v2` 拉取
   交易日历、ETF 行情与基准行情，写入 `inputs/` 并生成数据指纹
   （warmup 60 个交易日，覆盖信号 30 根收盘回看窗口）；
2. `run_backtest`：Python hook `backtest.py` 读取 `run_manifest.json`
   与 `inputs/`，以宿主行情计算并撮合，产出 `staging/` 七类产物，
   stdout 输出 `strategy_result.v1`（status=computed）；
3. `validate_outputs`：宿主 verifier 按 `strategy_backtest.v1` 做文件级/
   数据级/交叉一致性校验；
4. `commit_run`：宿主把 staging 原子迁移到 outputs，登记行数 + SHA-256，
   状态机置 done（唯一写 done 的路径）。

## 三、撮合与费用口径

- 声明口径 `signal_timing=close / execution_timing=next_open`：
  T 日收盘评估信号并生成挂单，次一交易日（T+1）开盘市价执行，
  rebalance_records 中 signal_date=T、execution_date=T+1（满足
  verifier 勾稽）；成交价 = 执行日开盘价按最小报价单位（0.001 元）
  取整，估值用执行日收盘价。
- 整百取整为四舍五入（与源脚本一致）；资金充足性检查按开盘市价
  （未取整）计本金与费用。
- 订单顺序：先卖出非目标持仓（开盘市价即时成交回款），有卖出则当日
  不再买入（两阶段结算）；无卖出时对低配目标标的按差额补仓（现金
  不足整单跳过）。两阶段结算日当晚重新评估信号生成新挂单，次日
  继续执行。
- 停牌：执行日开盘缺失的标的当日不成交（挂单保留至当晚信号重评）。
- 涨跌停：宿主行情不含涨跌停参考价，涨跌停拦截不再生效（原内嵌参考
  价与后复权撮合口径绑定，无法随前复权行情迁移）；极端一字板日按
  开盘市价照常撮合。
- 估值：收盘价盯市，停牌标的用最近可得收盘。
- 费用：佣金 0.0003 双边、ETF 无印花税（与源脚本一致，写死）。

## 四、输出

- `outputs/daily_nav.csv`：每日净值与收益率；
- `outputs/metrics.json`：收益/波动/回撤/夏普等（strategy.metrics.v1）；
- `outputs/trades.csv`：逐笔成交；
- `outputs/rebalance_records.csv`：调仓事件流水；
- `outputs/latest_holdings.csv`：期末持仓；
- `outputs/benchmark_nav.csv`：基准净值（宿主 benchmark.csv）；
- `outputs/strategy_result.json`：运行结果摘要。

## 五、已知限制

- **行情复权口径**：本策略信号、撮合与估值统一采用宿主前复权行情；
  与原始策略后复权口径在除权日附近的回归取值与整手取整路径存在差异；
- ETF 行情由宿主按回测区间加 60 交易日 warmup 流式提供，晚于数据
  最新日的区间无行情；
- 官方历史净值文件尾段（2026-11-05 起共 4 个交易日）为跑批时点行情
  快照（该段持仓按非终值价格估值，其中一日为持平复制值），与本 skill
  基于终值行情的结果存在尾段差异，其余交易日逐日一致；
- 委托价取整与动量窗口口径均按源脚本复刻，不随运行参数变化。

LLM 收到 `completion_contract.no_more_tools=true` 后不得调用任何工具，
只按 `report.md` 模板生成回测解读报告。
