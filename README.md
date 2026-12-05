# Dayline

Dayline 将技术研究、宏观证据与联合复盘放在同一个本地工作台。

## 启动

需要 Python 3.11 及以上版本。在项目根目录安装桌面依赖并启动。

```console
python -m pip install "./dayline-research[desktop]" "./dayline-macro[desktop]"
python dayline.py
```

Windows 也可以双击 `start-dayline.cmd`。首页集中显示我的持仓、训练与复盘和研究概览。可以直接登记持仓，在同一个窗口进入模型实验或研究详情。顶部任务中心显示当前阶段、已用时间和可用的取消操作。

技术行情默认查找项目内的 `dayline-research/market-data/vipdoc`。可以在技术研究区配置通达信根目录并手动补日线。宏观区从自己的 `config/settings.toml` 读取行情目录，联网模型默认关闭。联合研究区可导入本地生成的技术与宏观快照。正式推断、历史复算及到期评价需要自行准备对应的行情、交易日历和模型产物。

首页可读取联合台数据目录下自建的 `research-index.json`。文件是一个数组，每条包含 `question`、`status`、`next_step` 字符串，也可以包含 `source`，值为项目根目录内的相对文件路径。工作台生成的数据库与索引放在 `var/`。

## 测试

在各子工程目录运行 `python -B -m unittest discover -s tests`。技术台与宏观台依赖上面安装的包。联合台测试在 `dayline-joint` 下运行。
