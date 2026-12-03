---
name: Global_ETF_Momentum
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

# 全球ETF动量轮动策略（五资产动量轮动 + 货币基金防守 · 日频）

本 skill 复刻原始策略《全球ETF动量轮动》：五只风险 ETF（创业板50、
纳指、黄金股、港股通科技、德国DAX）与货币 ETF 组成固定资产池，
每日收盘后计算各风险 ETF 近 20 日动量收益，满仓持有动量最高且超过
开仓阈值的标的；持有期收益跌破止损阈值转持货币 ETF，出现动量显著
更高的标的时切换；无有效信号时持有货币 ETF。执行按 T+1 开盘市价：
前一交易日收盘评估信号，次一交易日开盘市价成交。交易日历、ETF 日频
行情（前复权，含信号预热段）与沪深300 基准收盘均由宿主运行时提供
（inputs/），Python 只做策略计算，不接触网络与数据服务凭据。

## 一、策略逻辑

- 资产池：固定六只 ETF（511880 货币 + 159915/513300/518880/159740/513030
  风险池），不随运行参数变化。
- 调仓触发：每个交易日（日频）。
- 信号（全部使用截至前一交易日的数据）：各风险 ETF 在 [信号日−30
  自然日, 信号日] 窗口内取最近 20 根宿主前复权收盘，动量收益按源脚本
  的窗口取数与精度口径复刻（标准收益率，结果向零截断保留 4 位小数）；
  窗口内不足 2 根返回无效。
- 交易状态机（阈值与源脚本相同、写死；撮合按 T+1 开盘市价）：
  - 空仓（仅持货币 ETF）时：动量最高收益 > 开仓阈值 → 买入该 ETF；
    否则继续持有货币 ETF；
  - 持有风险 ETF 时：自身动量收益 < −止损阈值 → 卖出转持货币 ETF；
    动量最高标的与自身差异 > 切换阈值 → 切换；否则继续持有；
  - 两阶段调仓：先于次一交易日开盘市价卖出非目标持仓（当日不再买入），
    再下一交易日开盘市价将目标调至接近满仓（总资产 × 99.5%）。
- 回测首日收盘生成底仓挂单，次一交易日以初始资金的 99.5% 开盘市价
  买入货币 ETF 建立底仓。

## 二、执行流（Workflow v2）

1. `build_dataset`：宿主数据集构建器 `multi_asset_backtest_bundle.v2` 拉取
   交易日历、ETF 行情与基准行情，写入 `inputs/` 并生成数据指纹
   （warmup 60 个交易日，覆盖信号 30 自然日回看窗口）；
2. `run_backtest`：Python hook `backtest.py` 读取 `run_manifest.json`
   与 `inputs/`，以宿主行情计算并撮合，产出 `staging/` 七类产物，
   stdout 输出 `strategy_result.v1`（status=computed）；
3. `validate_outputs`：宿主 verifier 按 `strategy_backtest.v1` 做文件级/
   数据级/交叉一致性校验；
4. `commit_run`：宿主把 staging 原子迁移到 outputs，登记行数 + SHA-256，
   状态机置 done（唯一写 done 的路径）。

## 三、撮合与费用口径

- 声明口径 `signal_timing=close / execution_timing=next_open`：
  rebalance_records 中 signal_date=前一交易日、execution_date=当日
  （满足 verifier 勾稽）；成交价用**执行日开盘价**（开盘市价撮合），
  估值用执行日收盘价。
- 成交价按最小报价单位（0.001 元）取整；整百取整为四舍五入
  （与源脚本一致）。
- 订单顺序：先卖出非目标持仓（开盘市价，即时成交回款），有卖出则当日
  不再买入；无卖出时将目标 ETF 调至接近满仓（现金不足整单跳过）。
- 停牌：执行日开盘缺失的标的当日不成交，当晚信号重评、次日继续尝试。
- 涨跌停：宿主行情不含涨跌停参考价，涨跌停拦截不再生效（原内嵌参考
  价与后复权撮合口径绑定，无法随前复权行情迁移）；极端一字板日的
  订单按开盘市价照常撮合。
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
  与原始策略后复权口径在除权日附近的取整路径存在差异（前复权口径下
  动量收益为标准口径，不再叠加源脚本后复权价格的 +1.0 平移）；
- ETF 行情由宿主按回测区间加 60 交易日 warmup 流式提供，晚于数据
  最新日的区间无行情；
- 官方历史净值文件中 2026-11-04 单日为跑批时点行情快照（当日持仓按
  非终值价格估值），与本 skill 基于终值行情的结果存在单日差异，
  其余交易日逐日一致；
- 成交价取整与窗口精度均按源脚本口径复刻，不随运行参数变化。

LLM 收到 `completion_contract.no_more_tools=true` 后不得调用任何工具，
只按 `report.md` 模板生成回测解读报告。
