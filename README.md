# Dayline

Dayline 将技术研究、宏观证据与联合复盘放在同一个本地工作台。

## 训练与研究

[研究导读与最新结论](docs/research/README.md) · [历轮文档目录](docs/research/目录.md)

公开档案收录截至 2026 年 12 月 17 日的训练方法、历史模拟、失败试验与复核。各轮的成本、成交和清算假设见原报告。历史结果不代表未来收益。

## 仓库结构

| 路径 | 类型 | 说明 |
| --- | --- | --- |
| `dayline.py` / `start-dayline.cmd` | 启动入口 | 本地桌面工作台统一入口 |
| `dayline-research/` | 可运行子工程 | 技术研究与离线回测模块（含 `src/`、`tests/`、`tools/`） |
| `dayline-macro/` | 可运行子工程 | 宏观证据、口径复核与资料跟踪模块（含 `src/`、`tests/`、`tools/`） |
| `dayline-joint/` | 可运行子工程 | 联合研究、组合观察与盘后复盘模块 |
| `docs/research/` | 研究档案 | 截至 2026-12-17 的 554 份脱敏研究文档与历史实验归档 |

## 启动

需要 Python 3.11 及以上版本。在项目根目录安装桌面依赖并启动。

```console
python -m pip install "./dayline-research[desktop]" "./dayline-macro[desktop]"
python dayline.py
```

Windows 也可以双击 `start-dayline.cmd`。2.0 首页显示行情日期、已登记持仓、基准走势和复核事项。组合观察提供预算、费用、成交偏差和信号跟踪。技术与宏观详情首次打开时加载。盘后测算不会发送委托，不代表实际成交。

技术行情默认查找项目内的 `dayline-research/market-data/vipdoc`。可以在技术研究区配置通达信根目录并手动补日线。宏观区从自己的 `config/settings.toml` 读取行情目录，联网模型默认关闭。联合研究区可导入本地生成的技术与宏观快照。正式推断、历史复算及到期评价需要自行准备对应的行情、交易日历和模型产物。

此仓库发布源码和脱敏研究文档。组合观察需要另备经核对的 3,000 股名册（路径、SHA-256 见 `dayline-joint/dayline_joint/observation.py` 的 ROSTER 与 ROSTER_SHA）、行情和 `dayline-research/var/research/references/gbbq_reader.py.reference`。缺输入会提示，历史对照表缺失时不显示原实验数值。新训练另需 `dayline-research/config/training_pool_768.csv`。训练数据包、持仓、模型权重、逐笔账本和个人配置不随仓库分发。

联合台可读取数据目录下自建的 `research-index.json`。文件是一个数组，每条包含 `question`、`status`、`next_step` 字符串，也可以包含 `source`，值为项目根目录内的相对文件路径。工作台生成的数据库放在 `var/`。

## 测试

在各子工程目录运行 `python -B -m unittest discover -s tests`。技术台与宏观台依赖上面安装的包。联合台测试在 `dayline-joint` 下运行。
