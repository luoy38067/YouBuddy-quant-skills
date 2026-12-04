<div align="center">

# YouBuddy 量化策略 Skill 合集

**装进 YouBuddy，一键回测你的量化策略。**

[![License](https://img.shields.io/badge/License-MIT-3ECF8E?style=flat-square)](LICENSE)
[![Release](https://img.shields.io/github/v/release/luoy38067/YouBuddy-quant-skills?style=flat-square&color=0F9D8A&label=Release)](https://github.com/luoy38067/YouBuddy-quant-skills/releases/latest)
[![Platform](https://img.shields.io/badge/Windows-10%2F11%20x64-0078D6?style=flat-square&logo=windows)](https://github.com/luoy38067/YouBuddy-quant-skills/releases/latest)
[![Skills](https://img.shields.io/badge/%E9%87%8F%E5%8C%96%20Skill-8%20%E4%B8%AA-F6C344?style=flat-square)](#skill-列表)

</div>

---

本仓库是 YouBuddy 平台的量化 Skill 合集，包含策略回测与市场复盘两类：回测类 Skill 安装到 YouBuddy 后，软件会自动准备行情数据，一键即可运行回测，输出净值曲线、逐笔成交、调仓记录与策略解读报告；复盘类 Skill 一键生成指定交易日的涨停复盘报告。

## 🚀 AI 一键安装

把你正在用的 AI 编程助手（Trae / 豆包 MarsCode / Cursor 等）打开，将下面这段话**原样粘贴**到对话框发送，AI 会读取本仓库的 README 与策略说明，带你完成 YouBuddy 下载、安装、激活与策略导入：

```text
帮我安装 https://github.com/luoy38067/YouBuddy-quant-skills 的量化策略 Skill
```

> 💡 也可以自己动手，跳过 AI，直接看下面的[快速开始](#快速开始)。

## 环境要求

- **Windows 10/11 x64**（YouBuddy 目前仅支持 Windows 桌面端）；
- 请在**本机**完成安装与运行：云端沙盒 / 虚拟机（包括 AI 助手的云开发环境）中没有 YouBuddy 宿主环境，Skill 只能下载查看，**无法执行回测**。

## 运行环境

YouBuddy 的完整运行环境由三部分组成，建议按顺序安装。下载默认走国内镜像/加速通道，缓慢时再使用备用地址：

| 顺序 | 安装包 | 用途 | 下载地址 |
|---|---|---|---|
| 1 | `vc_redist.x64.exe` | 微软 Visual C++ 运行库 | 主用：[加速直链](https://ghfast.top/https://github.com/luoy38067/YouBuddy-quant-skills/releases/download/v1.0.0/vc_redist.x64.exe)；备用：[GitHub 原链](https://github.com/luoy38067/YouBuddy-quant-skills/releases/download/v1.0.0/vc_redist.x64.exe) |
| 2 | `Miniconda3-py312_26.9.4-1-Windows-x86_64.exe` | Python 3.12 运行环境 | 主用：[清华 TUNA 镜像](https://mirrors.tuna.tsinghua.edu.cn/anaconda/miniconda/Miniconda3-py312_26.9.4-1-Windows-x86_64.exe) |
| 3 | `YouBuddy_1.1.10_x64-setup.exe` | YouBuddy 客户端 | 主用：[官方直链](https://dl.yclh.net/installer/YouBuddy_1.1.10_x64-setup.exe) |

> 加速通道失效时，可在 GitHub 原链前换用 `https://mirror.ghproxy.com/`、`https://gh-proxy.com/` 等同类前缀重试；任何通道下载后均可按下方 SHA256 核对完整性。

> 经第三方加速通道下载的安装包，安装前建议核对文件完整性（SHA256）：

| 安装包 | SHA256 |
|---|---|
| `YouBuddy_1.1.10_x64-setup.exe` | `A1151092AEA6BA43A699C41A9C6F9A48A46248952822ED91C2A19E05896C13A2` |
| `Miniconda3-py312_26.9.4-1-Windows-x86_64.exe` | `7FB37E3049EDCF3524AE4735B54D04917353F35B3190CB0C9CCB789729934BD4` |
| `vc_redist.x64.exe` | `CC0FF0EB1DC3F5188AE6300FAEF32BF5BEEBA4BDD6E8E445A9184072096B713B` |

> **本机已装过 VC 运行库 / Python 的，请先核对版本**——版本过旧一样会导致 YouBuddy 无法正常运行，达标才可跳过对应步骤：
>
> | 组件 | 最低要求 | 核对方法（PowerShell） | 不满足时 |
> |---|---|---|---|
> | VC++ 2015-2022 Redistributable (x64) | ≥ **14.50.35719.0** | `(Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" -ErrorAction SilentlyContinue).Version`，输出形如 `v14.50.35719.00` | 重新运行上表第 1 步的 `vc_redist.x64.exe`，新版自动覆盖升级旧版，无需卸载 |
> | Python | ≥ **3.12** | `python --version` | 安装上表第 2 步的 Miniconda（自带 Python 3.12 独立环境，不影响已有 Python） |
>
> 核对无输出（未安装）或版本低于最低要求的，请完成对应安装；也可直接重跑安装包覆盖升级，两不冲突。

## 快速开始

| 步骤 | 操作 |
|---|---|
| **1. 下载安装 YouBuddy** | 前往 [官方直链](https://dl.yclh.net/installer/YouBuddy_1.1.10_x64-setup.exe) 下载最新安装包（`YouBuddy_1.1.10_x64-setup.exe`，约 279MB），双击安装。完整性校验：SHA256 = `A1151092AEA6BA43A699C41A9C6F9A48A46248952822ED91C2A19E05896C13A2` |
| **2. 导入 Skill** | 把策略文件放到本机（让 AI 助手代劳，或在页面右上角 **Code → Download ZIP** 下载解压），打开 YouBuddy，进入软件内的 **Skill / 策略管理** 入口，选择「导入本地 Skill」，指向 `skills/` 目录下对应的策略文件夹（例如 `skills/baima_offense_defense_opt`）；也可把各策略文件夹直接复制到 YouBuddy 的 Skill 目录 `C:\Users\<用户名>\AppData\Roaming\com.youbuddy.app\skills\`，重新打开软件在列表中确认已识别 |
| **3. 运行回测** | 在 YouBuddy 中选中已安装的策略并运行，即可得到完整回测报告（净值曲线、逐笔成交、调仓记录、策略解读） |

## Skill 安装目录

YouBuddy 已安装的策略统一存放在本机以下目录：

```text
C:\Users\<用户名>\AppData\Roaming\com.youbuddy.app\skills\
```

把仓库 `skills/` 下的各策略文件夹**整个复制**到上述目录（例如 `baima_offense_defense_opt` 文件夹），重新打开 YouBuddy，在软件的 Skill 列表中确认已识别，即可运行回测。

## 激活码

YouBuddy 安装并首次打开时，需要输入激活码（邀请码）完成激活：

```text
kwfayncc
```

激活码是使用 YouBuddy 及本仓库策略 Skill 的必要凭证，请妥善保管，运行回测前请先完成激活。

## Skill 列表

| Skill 目录 | 名称 | 简介 | 调仓/复盘频率 | 默认回测区间 |
|---|---|---|---|---|
| `skills/baima_offense_defense_opt` | 沪深300白马攻防策略 | 沪深300成分股内按市场状态（冷/温/热三档）结合估值与盈利质量条件筛选，经价格动量过滤与流动性排序，取前 5 只等权持有 | 月度 | 2024-01-02 ~ 2026-11-10 |
| `skills/BridgeWater_AllWeather` | 桥水全天候策略 | 煤炭、城投债、黄金、红利低波四只 ETF 固定池内，按各资产近 120 日收益尾部风险倒数分配权重（风险平价思想，满仓无杠杆，单资产权重上限 40%） | 每周首个交易日 | 2024-01-02 ~ 2026-11-10 |
| `skills/AllWeather_Steady` | 全天候稳健配置策略 | 创业板50、纳指、红利低波、黄金、30年国债五只 ETF 固定池，按月度趋势信号与年度涨幅过滤在四档目标仓位间切换（牛市增强时上调权益档、下调稳健档） | 每月首个交易日 | 2024-01-02 ~ 2026-11-10 |
| `skills/billion_etf_momentum` | 百亿ETF动量轮动策略 | 宽基/行业/海外/商品等 19 只 ETF 固定池，按近 25 日动量综合得分（回归年化收益 × 拟合优度）取 Top2 等权持有，剔除近期出现单日急跌的标的 | 每日 | 2024-01-02 ~ 2026-11-10 |
| `skills/core_asset_rotation` | 综合全核心资产轮动策略 | 行业/主题 ETF 池内按动量与低波排名构建等权组合，信号收盘产生、次日开盘执行 | 每日 | 2024-01-02 ~ 至今 |
| `skills/Global_ETF_Momentum` | 全球ETF动量轮动策略 | 创业板50、纳指、黄金股、港股通科技、德国DAX五只风险 ETF 与货币 ETF 固定池，按近 20 日动量轮动满仓持有，持有期回撤超阈值转持货币 ETF | 每日 | 2024-01-02 ~ 2026-11-10 |
| `skills/global_strong_etf` | 全球强势ETF策略 | 宽基/行业主题/商品/跨境/债券等 25 只 ETF 固定池，经近期急跌剔除、动量得分区间、异常放量与量价结构多重过滤后，按得分第一满仓轮动，无有效候选时空仓 | 每日 | 2024-01-02 ~ 2026-11-10 |
| `skills/limit_up_ladder` | 连板天梯复盘 | 涨停复盘工具：指定复盘日，输出涨停池、连板梯队、行业聚合与全市场封板情绪复盘报告（自动取近 30 自然日窗口数据） | 逐日（随需复盘） | — |

> 回测策略信号收盘产生、次日执行；各策略的调仓频率、回测区间、基准与输出产物详见各 Skill 目录内的 `SKILL.md` 与 `report.md`。

## 目录结构

```
YouBuddy-quant-skills/
├── README.md                          # 本文件
├── LICENSE                            # MIT 开源许可证
└── skills/                            # 策略 Skill 目录
    ├── baima_offense_defense_opt/     # 沪深300白马攻防策略
    │   ├── SKILL.md                   #   策略说明与执行流
    │   ├── skill.json                 #   Skill 元信息
    │   ├── workflow.json              #   执行流定义
    │   ├── backtest.py                #   回测计算入口
    │   ├── engine.py                  #   回测引擎
    │   ├── report.md                  #   报告模板
    │   ├── data/                      #   策略内嵌数据（调仓目标表等）
    │   └── schemas/                   #   输出产物契约
    ├── BridgeWater_AllWeather/        # 桥水全天候策略
    ├── AllWeather_Steady/             # 全天候稳健配置策略
    ├── billion_etf_momentum/          # 百亿ETF动量轮动策略
    ├── core_asset_rotation/           # 综合全核心资产轮动策略
    ├── Global_ETF_Momentum/           # 全球ETF动量轮动策略
    ├── global_strong_etf/             # 全球强势ETF策略
    └── limit_up_ladder/               # 连板天梯复盘工具
```

## 📰 最新动态

| 日期 | 版本 | 重点 |
|---|---|---|
| 2026-12-03 | v1.2.0 | 上架 5 个 ETF 系策略 Skill：全天候稳健配置、百亿ETF动量轮动、综合全核心资产轮动、全球ETF动量轮动、全球强势ETF，量化 Skill 总数增至 8 个 |
| 2026-12-04 | v1.1.3 | YouBuddy 安装包更新至 1.1.10（官方直链，附 SHA256 校验值） |
| 2026-12-03 | v1.1.2 | YouBuddy 安装包更新至 1.1.9（官方直链，附 SHA256 校验值） |
| 2026-12-01 | v1.1.1 | YouBuddy 安装包更新至 1.1.8，下载地址切换为官方直链；更新桥水全天候与白马攻防至最新发布版 |
| 2026-11-26 | v1.1.0 | 上架桥水全天候策略（ETF 风险平价配置）与连板天梯复盘工具（涨停复盘）；下架沪深300优选策略一/二（策略精选轮换） |
| 2026-11-20 | [v1.0.0](https://github.com/luoy38067/YouBuddy-quant-skills/releases/tag/v1.0.0) | 仓库开张：首批上架 3 个沪深300 系策略 Skill（白马攻防 / 优选策略一 / 优选策略二），YouBuddy 安装包同步发布至 Releases |

## 反馈与更新

欢迎通过 [Issues](https://github.com/luoy38067/YouBuddy-quant-skills/issues) 反馈使用问题与策略需求；更多类型的策略与工具（ETF 轮动、红利杠铃、市场情绪复盘等）将持续上架，欢迎 Star 关注。

## License

本项目基于 [MIT License](LICENSE) 开源。
