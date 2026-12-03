---
name: AllWeather_Steady
flow_version: 2
kind: strategy_backtest
contract: strategy_backtest.v1
rebalance:
  mode: scheduled
  signal_timing: close
  execution_timing: next_open
params:
  start: {type: date, required: false, default: "2024-01-02"}
  end: {type: date, required: false, default: "2026-11-10"}
  universe: {type: enum, default: CUSTOM}
  benchmark: {type: string, default: "000300"}
---

# 全天候稳健配置策略（五资产月频宏观轮动 · 月频）

本 skill 复刻原始策略《全天候稳健配置策略》（AllWeather_Steady）：
在创业板50、纳指、红利低波、黄金、30年国债五只 ETF 组成的固定资产池内，
按月度趋势信号与年度涨幅过滤在四档固定目标仓位间切换（牛市增强时上调
权益档、下调稳健档），每月首个交易日开盘价调仓、收盘价估值；年度首个
交易日先清仓全部持仓、再按目标仓位重建。交易日历、五只 ETF 的日频
行情（前复权，含信号预热段）与沪深300 基准收盘（信号源兼基准）均由
宿主运行时提供（inputs/），Python 只做策略计算，不接触网络与数据
服务凭据。

## 一、策略逻辑

- 资产池：固定五只 ETF——159949（创业板50）、513100（纳指）、
  512890（红利低波）、518880（黄金）、511520（30年国债）。
- 调仓触发：每月首个交易日（跨月首个有行情日，与源脚本一致）；
  年度首个交易日（沪深300 当年最小交易日 == 当日）先清仓全部持仓
  （卖单即时成交回款）再按目标仓位重建。
- 信号（全部取截至调仓日前一交易日的数据，杜绝未来函数）：
  - 月线 MACD 柱值：行情按自然月聚合取当月最后一根收盘价（含当月已
    走交易日），EMA12/EMA26/DEA 递推（首值 = 首根收盘 / 首根 DIF），
    返回 DIF − DEA（与 MACD 柱同号，判 >0 等价）；五只标的中四只 ETF
    与沪深300 指数各算一套；
  - 红利年度涨幅 zf =（截至昨日收盘 − 去年 12/20~12/31 最后一个收盘）
    ÷ 去年收盘 × 100；
  - 月度历史不足两根月线时信号返回 0（与源脚本一致）。
- 四档目标仓位（30%/20%/20%/30%，与源脚本逐行一致）：
  - 仓位1（30%）：创业板50 月线强 → 创业板50；否则纳指月线强 → 纳指；
    否则红利年度涨幅高于阈值 → 红利低波；否则 30 年国债；
  - 仓位2（20%）：涨幅过滤通过且红利月线强 → 红利低波；否则 30 年国债；
  - 仓位3（20%）：黄金月线强 → 黄金；否则沪深300 月线强且涨幅过滤
    通过 → 红利低波，仍为黄金（保留原版"黄金不对称"）；
  - 仓位4（30%）：仓位1 落在权益类（创业板50/纳指）→ 红利低波；
    否则 30 年国债；
  - 牛市增强：仓位1 为权益且仓位3 为黄金时，仓位1 上调至 40%、
    仓位4 下调至 20%；
  - 同标的权重合并后为目标权重（未入选标的权重为 0）。
- 差额调仓：目标市值与当前市值差额超过 50 元才下单；无行情或停牌
  标的跳过调仓。

## 二、执行流（Workflow v2）

1. `build_dataset`：宿主数据集构建器 `multi_asset_backtest_bundle.v2` 拉取
   交易日历、ETF 行情与基准行情，写入 `inputs/` 并生成数据指纹
   （warmup 500 个交易日，覆盖月线 MACD 约两年的递推窗口）；
2. `run_backtest`：Python hook `backtest.py` 读取 `run_manifest.json`
   与 `inputs/`，以宿主行情计算并撮合，产出 `staging/` 七类产物，
   stdout 输出 `strategy_result.v1`（status=computed）；
3. `validate_outputs`：宿主 verifier 按 `strategy_backtest.v1` 做文件级/
   数据级/交叉一致性校验；
4. `commit_run`：宿主把 staging 原子迁移到 outputs，登记行数 + SHA-256，
   状态机置 done（唯一写 done 的路径）。

## 三、撮合与费用口径

- 声明口径 `signal_timing=close / execution_timing=next_open`：
  rebalance_records 中 signal_date=前一交易日、execution_date=每月
  首个交易日（满足 verifier 勾稽）；实际撮合用**执行日开盘价**、
  估值用**执行日收盘价**（与原始策略一致）。
- 仓位核算：先用当日收盘计算持仓市值（停牌票用最近可得收盘，完全无
  行情计 0），tot = cash + posMV，目标市值 = tot × 权重；年度首个
  交易日清仓后持仓市值为 0，tot = 现金。
- 订单执行顺序：年度清仓卖单先行（即时成交回款）；随后按资产池固定
  顺序逐单提交差额调仓单（买卖交错），卖单即时成交回款；可用现金
  不足（金额+佣金）的买单整单跳过；整百股取整（四舍五入）。
- 涨跌停：与原始策略一致，不做涨跌停拦截。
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
  与原始策略后复权口径在除权日附近的取整路径存在千分之一量级以内
  差异；
- **信号数据覆盖**：月线 MACD 信号源改为宿主提供的沪深300 基准收盘
  （同源 000300），覆盖回测区间加 500 交易日 warmup（约两年），
  与原始全历史递推在样本起点的差异随 EMA 递推衰减而收窄；
- ETF 行情由宿主按回测区间加 500 交易日 warmup 流式提供（511520
  自上市日起有数据）；晚于数据最新日的区间无行情；
- 停牌（当日无行情）标的跳过下单；估值用最近可得收盘价；
- 现金不足跳过的买单不留成交记录（trades.csv 仅含实际成交）；
- 回测开始日早于 2024-01-02 的区间无原始净值可对照（原始脚本为
  固定窗口回放）。

LLM 收到 `completion_contract.no_more_tools=true` 后不得调用任何工具，
只按 `report.md` 模板生成回测解读报告。
