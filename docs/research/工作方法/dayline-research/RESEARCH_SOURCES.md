> [研究导读](../../README.md) · [全部文档](../../目录.md)　｜　历史研究 · 脱敏公开版 · 数据与本地附件未附

# 第四阶段双来源试采

研究入口为 `tools/research_sources.py`，优先规则在 `config/research-sources.toml`。日线比对使用通达信本地 `vipdoc` 和已缓存的 AKShare 数据。AKShare 内部目前有新浪、腾讯两个上游，归在同一个补充来源下。

对于同一个沪深 A 股、交易日和不复权口径，优先取有效的 `vipdoc` 日线。当前价格绝对误差阈值为 0.000001 元，成交量和成交额相对阈值为 0.1%。超过阈值时，结果记录双方值和 AKShare 缓存文件哈希，选中 `vipdoc`。本地缺行时可采用已通过基本校验的 AKShare 样本，并标注 `supplement`。两个上游相互冲突时保留缺失和冲突明细。若本地原始文件解析失败，命令报错以便核查。补充日线仅供这个研究入口，正式技术报告和冻结的 H20 实验仍使用原输入。

## 使用方式

PowerShell 示例，在 `.\dayline-research` 下运行。采集使用已经装好 AKShare 1.20.52 的独立环境。核验与线索导出使用 Dayline Python 和缓存，可以离线运行。

```powershell
$akResearchPython = '.\_scratch\akshare-probe-env\Scripts\python.exe'
& $akResearchPython -X utf8 tools\research_sources.py collect sh.600519 --feed daily-sina --feed daily-tx --start 20261105 --end 20261113
& 本地行情目录\python.exe -X utf8 tools\research_sources.py daily sh.600519 --start 20261105 --end 20261113
& $akResearchPython -X utf8 tools\research_sources.py collect sh.600519 --feed minute1-sina --feed minute5-sina
& $akResearchPython -X utf8 tools\research_sources.py collect sh.600519 --feed industry-sw --feed notice-cninfo --feed dividend-cninfo --feed news-em --start 20261101 --end 20261113
& 本地行情目录\python.exe -X utf8 tools\research_sources.py evidence sh.600519
```

`collect` 每次创建一个带时间的独立目录，默认在 `var/research/data_sources`。样本保留请求参数、上游域名和状态、采集时间、库版本和返回表格。遇访问拒绝或疑似限流时，当前运行停止调用同一来源组。采集出现失败时返回非零退出码，已采成功的文件仍可用。日线与公告单次采集最长 32 个自然日。日线核验入口的交易日历目前覆盖 2026 年。`industry-sw` 当前取申万食品饮料指数 801120 的成份，用来验证这一条链路。

`evidence` 可把公告链接、新闻摘录、分红记录和行业成份线索导出为 JSON。在宏观研究台选择对应证券，从“材料 → 导入 AKShare”选择证据包，再点击“DS整理材料”。用候选和待查问题指向公告原文、发布主体、时间及数字。行业成份是采集时的名单，历史行业样本需要额外核实。新闻摘录和公告索引按线索使用。

## 2026-11-14 实测

| 数据 | 本机试采结果 |
|---|---|
| 新浪 1 分钟线 | 贵州茅台、宁德时代各 1,970 根，11 月 3 日 13:53 至 11 月 13 日 15:00。首日只返回部分时段，后 8 个交易日各 238 根 |
| 新浪 5 分钟线 | 两只各 1,970 根，9 月 9 日 14:55 至 11 月 13 日 15:00。首日只有尾段，后 41 个交易日各 48 根 |
| 分钟聚合核对 | 11 月 13 日四组样本的末根收盘、当日累计成交量与各自 `vipdoc` 日线一致。两份 1 分钟样本均有 15:00 收盘记录，14:58、14:59 没有独立成交柱，符合收盘集合竞价集中撮合的表现，不据此判定行情丢失 |
| 行业 | 申万 801120 成份 122 条，含贵州茅台。同花顺行业目录 90 条 |
| 概念 | 东方财富同组接口断连后停止后续调用。同花顺全量翻页触发登录限制。本机公开白酒概念详情页返回的内容未解析出成份表。该详情页可作为手工核对链接 |
| 事件 | 巨潮返回贵州茅台业绩说明会公告 1 条，分红记录 31 条。东方财富新闻 10 条。东方财富个股公告接口返回 HTTP 200 后解析报错，公告线索使用巨潮结果 |
| 日线 | 贵州茅台 11 月 5–13 日的 7 根 `vipdoc` 日线全部通过新浪、腾讯比对。用隔离副本验证冲突优先和缺行补充 |

分钟样本来自固定长度滚动窗口。后续可先选少量证券做跨交易日追加存档，记录首日残段、分钟缺口及成交量对账。样本、失败和跳过状态都保留在 `var/research/data_sources`。其中 `20261114-sh600519-daily-check.json` 和 `20261114-sh600519-search-evidence.json` 是此次日线核验及检索线索导出。

2026-11-14 更正。沪深股票 14:57–15:00 为收盘集合竞价，成交在集合竞价撮合时集中形成。行情商可将成交放在 15:00 柱，也可能在图上展示参考价或空柱。本次 238 根成交分钟柱应按交易阶段解释，14:58、14:59 单独缺柱无需填充。先前把它们列为潜在缺口的表述已修正。实际研究仍应核对连续竞价时段、收盘成交及日线量额。[上交所交易规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml) · [深交所交易时间说明](https://www.szse.cn/www/investor/knowledge/stock/deal/t20191204_572383.html)

[同花顺白酒概念公开成份页](https://q.10jqka.com.cn/gn/detail/code/301496/) · [申万指数发布](https://www.swsresearch.com/institute_sw/allIndex/releasedIndex) · [贵州茅台业绩说明会公告](https://www.cninfo.com.cn/new/disclosure/detail?stockCode=600519&announcementId=1225652625&orgId=gssh0600519&announcementTime=2026-11-03)

### 第四阶段使用入口

宏观研究台的“更新研究资料”通过本工具采集，使用按任务编号保存的公开原始文件。日线、分钟与市场状态均可重算为研究视图，源通达信文件只读。

- `evidence SECURITY --cache <目录> --package <目录内的 JSON>` 写出带原始附件摘要的 v2 包。
- `daily SECURITY --start YYYYMMDD --end YYYYMMDD --cache <目录>` 比对日线并输出最终采用值、口径及差异。
- `minutes SECURITY --cache <目录> --daily-json <日线结果> --output <输出 JSON>` 归并历史分钟窗口，保存各日覆盖和原始版本索引。
- `risk SECURITY --as-of <带时区时间>` 输出可用收盘价的同窗口描述，可用 `--industry` 指定有本地数据的行业对照。
