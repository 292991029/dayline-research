"""Capture the concrete formal-model iteration and its targeted verification."""
import sys,ast,json,zipfile,hashlib
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from dayline_research.research.alpha import runtime as r

def main():
    evidence=ROOT/'var/iteration_backups/20261110_alpha_formal_v1'
    bundle=r.load_release(ROOT);m=bundle['metadata'];reg=r.registry(ROOT)
    old=r.read(evidence/'before_manifest.json')
    for p in ['var/research/longonly_v1/final_models.json','var/research/longonly_v1/selection.json']:
        assert r.sha(ROOT/p)==old[p]
    preview=r.read(evidence/'active_cli_preview.json')
    assert preview['model_version']==reg['active'] and preview['is_probability'] is False
    assert preview['rows'][0]['horizon']==20 and preview['rows'][1]['horizon']==30
    assert preview['forward_eligible'] is False and preview['record_kind']=='historical_replay'
    log=(evidence/'tests.log').read_text('utf8',errors='replace')
    assert 'Ran 48 tests' in log and log.rstrip().endswith('OK')
    qa=r.read(ROOT/'var/alpha_release_qa/verification.json');assert qa['manual_button_completed']
    files=[*ROOT.joinpath('src/dayline_research/research/alpha').glob('*.py'),
      *[ROOT/p for p in ['src/dayline_research/desktop/model_console.py','src/dayline_research/desktop/ui.py',
       'src/dayline_research/desktop/service.py','src/dayline_research/desktop/source_update.py',
       'src/dayline_research/desktop/research_backup.py','tests/test_alpha_deployment.py',
       'tools/daily_research.py','tools/check_model_validation.py','tools/build_alpha_release.py',
       'tools/smoke_alpha_console.py','tools/package_alpha_release.py','docs/ALPHA_MODEL_V1.md',
       'docs/ML_LIFECYCLE.md','README.md']]]
    for p in files:
        if p.suffix=='.py':compile(p.read_text('utf8'),str(p),'exec')
    out=evidence/'delivery';out.mkdir(exist_ok=True)
    report=ROOT/'正式模型迭代报告-20261110.md'
    report.write_text(f'''# 正式模型迭代与研究控制台适配报告

日期：2026-11-10（北京时间）。用户明确授权正式采用本轮Alpha方案并适配研究控制台，现已完成并激活。

## 1. 当前实际状态

| 项目 | 结果 |
| --- | --- |
| 当前股票参考版本 | `{reg['active']}` |
| 模型 | Huber稳健回归，δ=1.35、λ=.1 |
| 目标 | 次日开盘进入、20个市场日后开盘退出，相对510300的调整价格收益 |
| 输出 | 连续收益估计，可为负；不是概率、不是扣费收益保证 |
| 覆盖 | 冻结384只主板股票，原3组各128；池外股票与ETF保留原H30模型 |
| 正式训练成熟截止 | {m['final_label_end']} |
| 正式训练行数 | {m['final_rows']:,} |
| 采用依据 | 用户明确选择当前参考版本 |
| 历史研究等级 | 有排序线索，`promising_ranking_only` |
| 历史研究审阅 | 暂缓候选资格，未追溯改成通过 |
| 自动性 | 更新分析时推断；不自动训练、调参或下单 |

“正式采用”与“研究资格”分别记录。原研究2折持有超30日、有效经济对照不足等结论仍保留，用户采用没有改写它们。此次不是再次声称已经找到alpha。

## 2. 权重构建及验证窗

为避免把某个留出折当最终模型，先用截至2025年底成熟标签训练同5个候选，再以2026年1—6月成熟标签选择，95个有效日期：L01 IC=0.000560；L10=-0.000210；L100=-0.002311；H=0.007468；T=-0.001121。固定选择规则选H，再用全部441,441条成熟标签拟合一次。

最近验证窗信号较弱，和此前六折平均IC=0.0947必须分开解释。该历史已经看过，本次最终权重没有新的盲测成绩。没有事后扩大网格，共新增6次拟合，连同历史42次共48次。最终JSON预测与原数值实现对全部训练行逐值核对，绝对误差不超过1e-12。没有向共享Python安装新依赖；生产推断无需sklearn。

## 3. 正式程序和控制台的变化

1. 正式默认版本由`var/research/alpha_formal/registry.json`决定，采用/回退追加历史；新模型独立保存，不覆盖原股票和ETF模型。
2. 技术研究台右侧第三个页签为“研究控制台”。“本次参考”逐行显示数据日期、H20估计超额或H30正收益概率、原组内名次、有效组规模、历史补算与不可用原因。
3. “计算本次模型参考”后台读取本地行情，固定组内排名使用整个原池，而非关注列表。点击“更新全部分析”也会在技术加工后追加推断；技术失败和模型不可用分开显示，缺数据不保留旧分数假装更新。
4. “研究结果与限制”展示原研究报告、全部对照与本次合并权重的选择说明。“版本与记录”展示采用/回退、保存日期及记录性质。
5. 原实验副本控制台现能识别Alpha目录、`run_state.json`及报告，默认打开本轮Alpha结果，并显示当前正式模型指向；旧H30实验仍保留，已完成Alpha不可重复启动拟合。
6. 新预测记录使用独立JSON口径，允许负收益估计，不写入旧SQLite的概率字段。相同模型、日期和输入重复计算复用第一次记录时间；输入修订追加，不覆盖旧预测。
7. 旧命令行入口跟随默认版本，`--legacy`可显式使用原H30入口；只读模型状态工具增加当前正式版本和原H30证据的明确区分。
8. 原有启动增量更新满足原触发条件时，单日包提取增加当前模型固定384只与510300；仍最多补10个交易日，不扩全市场、不创建伪完整历史。回退原模型后更新范围恢复；本轮未实际联网下载。

## 4. 实际验收

- **48项针对性测试通过**：11项新增模型部署/控制台测试，加原备份恢复、行情新鲜度和单日增量的相关回归检查；未重跑桌面/宏观等无关全量检查。
- 模型切换、回退和幂等；原模型字节不变；材料/特征摘要变化拒绝；列顺序与非有限值；树float32边界；未来数据不改变当日特征；固定池不按关注列表缩小；有效组不足50只不输出。
- 预测重复保存、混合H20/H30显示及回退清屏；模型失败不冒充技术加工失败；正式模型、采用历史及预测记录备份后可隔离恢复，恢复预览不替换当前模型。
- 验证模型增量输入会包含固定池和正确ETF价格精度，不改变关注列表；回退后恢复原更新范围。
- 真实本地行情读取完整池，当前共同日为 **{preview['as_of']}**，有效组规模为 **126/124/128**，6只因连续历史/缺价/事件或量价条件不足被明确排除。无源文件读取错误。这不是2026-11-10的实时行情。
- 实际点击界面按钮完成后台推断：新池内股票、池内不可用股票、池外股票及ETF同屏显示；均明确为历史补算，不算真实前向成交证据。
- 1440×960及1020×720、深浅主题截图检查通过；小窗口全部4条记录可见，右侧长状态可横向滚动及悬停查看。
- 实际默认命令行以600006、600519、510300做`--preview-only`验证，分别显示新H20、原H30、原H30口径，未写正式预测或关注列表。
- 原模型与选择文件SHA256与改动前一致。新包清单校验、语法编译及`git diff --check`通过。当前环境未安装ruff，未把ruff记为通过。

## 5. 怎样打开与回退

# BEGIN PATH-REDACTED: PROJECT_HOME; see docs/PATH_REDACTION.md
若技术研究台已经打开，重新打开以加载新代码。使用原入口`%PROJECT_HOME%/启动技术研究台.cmd`，进入第三个页签“研究控制台”，添加关注后点击“计算本次模型参考”，或使用“更新全部分析”。本次没有代用户添加正式关注或创建真实交易。
# END PATH-REDACTED: PROJECT_HOME

回退：在控制台选择“原H30概率模型（可回退）”，点击“设为当前模型”，再重新计算。历史报告、旧观察、原模型、旧实验和个人持仓方案不覆盖。模型版本切换不改变技术均线状态或参考价位。

## 6. 产物与恢复边界

- 详细使用及口径：`docs/ALPHA_MODEL_V1.md`。
- 当前注册表：`var/research/alpha_formal/registry.json`。
- 正式模型包：`var/research/alpha_formal/releases/alpha_h20_v1_20261110/`，含模型、分组、选参、原报告、指标和图。
- 原模型：`var/research/longonly_v1/final_models.json`，SHA256 `{r.sha(ROOT/'var/research/longonly_v1/final_models.json')}`。
- 改动前备份：`var/iteration_backups/20261110_alpha_formal_v1/before.zip`，包含原UI/日常入口、说明和原模型/选择；`before_manifest.json`保存对应摘要。
- 验收证据：同目录`tests.log`、`active_cli_preview.json`、`active_validation.json`，以及`var/alpha_release_qa/`截图及验证JSON。
- 配套ZIP包含本次相关代码、模型、注册表、文档、改前备份和验收，不包含完整原始行情、私密配置、正式数据库或全部Python依赖；不是单ZIP完整研究重训包。

本轮完成的是正式参考模型及控制台接入。未来真实前向积累、历史事件/执行数据改进仍是后续研究工作，不把程序采用改写成收益验证通过。
''',encoding='utf8')
    files+=[report,*[p for p in bundle['folder'].rglob('*') if p.is_file()],r.home(ROOT)/'registry.json']
    files += [evidence/p for p in ['before.zip','before_manifest.json','tests.log','active_cli_preview.json','active_validation.json','build.log']]
    files += [p for p in ROOT.joinpath('var/alpha_release_qa').glob('*') if p.suffix=='.png' or p.name=='verification.json']
    # Keep copies of this iteration only, without the user's runtime database or credentials.
    manifest={str(p.relative_to(ROOT)).replace('\\','/'):r.sha(p) for p in files}
    wrapper=ROOT.parent/'实验副本/dayline-lab-20261110/tools/start_lab.py'
    manifest['lab_console/start_lab.py']=r.sha(wrapper)
    r.write(out/'manifest.json',dict(active_version=reg['active'],files=manifest,tests=48,
       legacy_unchanged=True,actual_network_download=False,syntax_verified=True,ruff_available=False))
    archive=evidence/'正式模型迭代交付-20261110.zip'
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
        for p in files:z.write(p,str(p.relative_to(ROOT)))
        z.write(wrapper,'lab_console/start_lab.py');z.write(out/'manifest.json','iteration_manifest.json')
    with zipfile.ZipFile(archive) as z:assert z.testzip() is None
    r.write(out/'verification.json',dict(archive=str(archive),sha256=r.sha(archive),file_count=len(manifest),
        active_model=reg['active'],tests_passed=48,old_model_unchanged=True,archive_integrity=True))
    print('FORMAL_DELIVERY_COMPLETE',report,archive)

if __name__=='__main__':main()
