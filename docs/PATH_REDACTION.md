# 路径脱敏与替换位置

本文件说明上传副本中的路径改写。搜索 `BEGIN PATH-REDACTED` 可定位每个改写区域；对应的 `END PATH-REDACTED` 标记区域结束。此清单不保存原机器路径。

## 占位符

| 占位符 | 含义 |
| --- | --- |
| `%TDX_ROOT%` | 通达信安装根目录；其中包含 `vipdoc`、`T0002` 等子目录 |
| `%VIPDOC%` | 行情目录，即 `%TDX_ROOT%/vipdoc`；沪深日线分别位于 `sh/lday`、`sz/lday` |
| `%DAYLINE_PYTHON%` | Python 解释器；启动器已支持 `$env:DAYLINE_PYTHON` 覆盖 |
| `%WINDIR%` | Windows 系统目录；代码优先读取现有 `WINDIR` 环境变量 |
| `%PROJECT_HOME%` | 项目总目录，包含技术项目、宏观项目和启动入口 |

代码中的 `%TDX_ROOT%` 和默认 `%WINDIR%` 是明确标识的待填写文本，Python 的 `Path()` 不会自动展开 `%变量%`。需要运行归档副本时，应替换占位文本，或自行显式展开环境变量。`config/paths.example.toml` 是说明模板，不会被程序自动加载。项目内部相对路径、临时测试目录和公开 HTTP URL 保留原有含义。

## 源码中的替换区域

| 文件 | BEGIN 标记行 | 占位符 |
| --- | --- | --- |
| `config/paths.example.toml` | 1 | `TEMPLATE` |
| `src/dayline_research/desktop/ui.py` | 126 | `WINDIR` |
| `tools/daily_research.py` | 32 | `TDX_ROOT` |
| `tools/launch_desktop.ps1` | 18 | `DAYLINE_PYTHON` |
| `tools/package_alpha_release.py` | 85 | `PROJECT_HOME` |
| `tools/run_experiment.py` | 30 | `TDX_ROOT` |

## 本次版本

2026-11-14：同步模型实验中心、双来源日线核验、分钟线归档和研究风险规则源码。训练样本、模型权重、实际复核记录、密钥、DeepSeek 接入、私密配置、行情、关注状态、持仓、数据库、报告、截图与备份继续排除。仅上传已审核的源码与通用模板。
