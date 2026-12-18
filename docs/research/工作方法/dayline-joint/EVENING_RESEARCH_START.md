> [研究导读](../../README.md) · [全部文档](../../目录.md)　｜　历史研究 · 脱敏公开版 · 数据与本地附件未附

# Dayline 晚间研究第一批实现

这批代码按《Dayline 连续研究与决策参考工程实现方案 v1.0》启动建设。联合窗口的「每日研究」页和命令行共用一个 SQLite 状态。旧联合窗口和 v1 CLI 保留原入口。晚间运行单独生成事前封口、固定批次及模拟账户记录。

## 使用顺序

- 先提供有可核查来源的交易日历 JSON，字段为 source（来源）和 sessions（升序 ISO 日期数组）。日期范围须覆盖冻结日、后续首个交易日、进入日。只有日历足以确定日期才开始采样。后续可用 calendar-extend 增加日期。
- 在联合窗口选择「准备晚间协议」，检查结果后选择「冻结晚间协议」。首个批次以冻结日之后首个交易日为锚点，每20个市场交易日安排一次。
- 15:45 后使用「运行今日研究」读取已更新的本地市场数据并保存技术输入。资料核对可以在原宏观研究台进行。联合端再次运行时会读取已经保存的宏观跟踪快照并导入。
- 22:00 后再次运行生成当日参考。22:15 前成功保存、带事后提交回执的计划批次具备前向纸面资格。缺数据和超过保存时限会留下状态。已经过期的日期仍能留存回放资料。
- 「评价晚间批次」在有行情之后更新 A/B/C/D 和费用压力账户。分组共享账户起点和评价区间。模拟结果属于开盘成交代理。
- 用户可预览并导入持仓 CSV。成交导入和用户动作可从命令行单独记录。

## 命令示例

在 dayline-joint 目录运行。解释器按实际安装选择。

~~~powershell
本地行情目录\python.exe -B -X utf8 joint_research.py protocol-prepare --calendar calendar.json --output evening-prepared.json
本地行情目录\python.exe -B -X utf8 joint_research.py freeze-protocol --spec evening-prepared.json
本地行情目录\python.exe -B -X utf8 joint_research.py readiness --session YYYY-MM-DD
本地行情目录\python.exe -B -X utf8 joint_research.py run-daily
本地行情目录\python.exe -B -X utf8 joint_research.py run-study --protocol joint_event_v2_evening
本地行情目录\python.exe -B -X utf8 joint_research.py backup joint-backup.sqlite3
~~~

持仓文件的必填列为 security、quantity，可选 sellable_quantity、average_cost。成交 CSV 必填 security、quantity、execution_date、side、price、row_id，可选 fees。导入命令 import-holdings 和 import-executions 均须指定 --account 和 --preview 或 --commit。持仓需要 --as-of YYYY-MM-DD，完整范围才传 --complete。preview 结果的 id 可传 --expected-id 保护提交时的内容。日期精度成交仅能说明日期。当前批次的账户收益只依据模拟账本。

## 已实现和待接通的能力

| 模块 | 当前实现 |
| --- | --- |
| 协议、证据 | 校验正式模型及固定池，生成覆盖清单、导入回执、22:00封口，判断22:15前保存资格 |
| 日运行 | 指定日行情就绪，全池推断，读取宏观已有快照，单机互斥及运行记录，可恢复尝试、检查缺批 |
| 桌面参考 | 运行页、分组候选/证据状态、持仓复核提示、CSV预览、评价摘要 |
| 账户评价 | 同一起点，A/B/C/D与压力账户，行情输入归档，净损益按证券勾稽 |
| 下一批 | 行情自动下载、宏观自动采集与定向补证、整轮网络预算、联合窗口事实核验、计划任务安装和自动触发、实际观察 |

最后一行列出的能力尚在计划范围内。当前 run-daily 读取已有行情及人工保存的宏观跟踪快照。没有资料、缺日期或无真实前向批次时，软件会显示对应的待处理状态。
