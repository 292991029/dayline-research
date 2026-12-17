"""Render a committed local research snapshot, with no live reads."""
from datetime import datetime

from .rules import CHINA, STATUSES
from .source_cards import markdown as source_markdown
from .tracking import ACTIONS, JUDGMENTS, LIFECYCLE


def local_time(value):
    return datetime.fromisoformat(value).astimezone(CHINA).isoformat(timespec='seconds') if value else '未知'


def source_lines(sources):
    lines = []
    for source in sources:
        lines.extend((f"  - 材料 {source['id']} · {source['title']}",
                      f"    - 发布 {local_time(source['published_at'])} · 本机取得 {local_time(source['fetched_at'])}",
                      f"    - 原文链接 <{source['url'].replace(' ', '%20').replace('<', '%3C').replace('>', '%3E')}>",
                      f"    - 摘录 {source['quote']}"))
    return lines


def report(run, previous=None):
    snapshot = run['snapshot']
    old = previous['snapshot'] if previous else {}
    old_results = {r['condition_id']: r for r in old.get('results', [])}
    old_facts = {f['id']: f for f in old.get('facts', [])}
    old_hypotheses = {h['id']: h for h in old.get('hypotheses', [])}
    facts = {f['id']: f for f in snapshot['facts']}
    materials = snapshot['materials']
    profile = snapshot['profile']
    lines = ['# 本地事实与条件检查简报', '',
             f"- 范围 {run['scope']} · 本地检查（实际运行）",
             f"- 检查时点 {local_time(run['as_of'])}",
             f"- 最近材料取得时间 {local_time(materials['last_fetched'])} · 材料 {materials['count']} 份",
             f"- 待核验候选 {materials['pending_facts']} 项",
             f"- 快照 {run['id']} · 规则版本 {snapshot['rule_version']}",
             f"- 输入指纹 {run['fingerprint']}", '',
             '## 人工研究意见', '']
    if profile:
        lines += [f"- 证券档案 v{profile['version']} · {profile['payload']['watch_reason']}"]
    for h in snapshot['hypotheses']:
        p = h['payload']
        lines.append(f"- {p['title']} v{h['version']} · {LIFECYCLE[p['lifecycle']]} · {JUDGMENTS[p['judgment']]}"
                     f" · {local_time(h['created_at'])}")
        lines += [f"  - 假设 {p['thesis']}", f"  - 意见 {p['opinion'] or '未填写'}", f"  - 保存理由 {p['reason']}"]
        for key, label in [('support', '支持证据'), ('counter', '反对证据')]:
            for fid in p[key]:
                fact = facts.get(fid)
                title = fact['payload']['title'] if fact else '已移出当前范围的证据'
                lines.append(f"  - {label} {title}（{fid}）")
    if not snapshot['hypotheses']:
        lines.append('尚未建立研究假设。')
    lines += ['', '## 相对上次检查的变化', '']
    changes = []
    if previous:
        if profile != old.get('profile') and profile:
            changes.append(f"档案修订至 v{profile['version']}")
        for h in snapshot['hypotheses']:
            prior = old_hypotheses.get(h['id'])
            if prior and prior['version'] != h['version']:
                changes.append(f"假设或人工意见修订 · {h['payload']['title']} v{prior['version']} → v{h['version']}")
            elif not prior:
                changes.append('新假设 · ' + h['payload']['title'])
        for r in snapshot['results']:
            before = old_results.get(r['condition_id'])
            caption = r['title'] + ' / ' + r['rule']['title']
            if not before:
                changes.append('新增检查 · ' + caption)
            elif before['rule'] != r['rule'] or old['rule_version'] != snapshot['rule_version']:
                changes.append('条件或方法修订 · ' + caption)
            elif before['status'] != r['status'] or before['detail'] != r['detail']:
                changes.append(f"检查结果变化 · {caption} · {STATUSES[before['status']]} → {STATUSES[r['status']]}"
                               f"（{before['detail']} → {r['detail']}）")
            elif [x['id'] for x in before['inputs']] != [x['id'] for x in r['inputs']]:
                changes.append('采用的证据版本变化 · ' + caption)
        current_ids = {r['condition_id'] for r in snapshot['results']}
        changes.extend('停止检查 · ' + r['title'] + ' / ' + r['rule']['title']
                       for key, r in old_results.items() if key not in current_ids)
        for f in snapshot['facts']:
            old_fact = old_facts.get(f['id'])
            title = f['payload']['title']
            if not old_fact:
                changes.append(f"新增已核验事实 · {title}（{f['id']}）")
            elif old_fact['status'] != f['status']:
                changes.append(f"事实状态更新 · {title}（{f['id']}）")
        if snapshot['sources'] != old['sources'] or materials != old['materials']:
            changes.append('来源覆盖或最近成功时间有变化')
        lines += ['- ' + item for item in changes] or ['本轮未检测到已保存事实或检查结果的变化。']
    else:
        lines.append('首次检查，尚无历史基线。')
    lines += ['', '## 条件结果与下一次检查', '']
    for r in snapshot['results']:
        lines += [f"- {r['title']} / {r['rule']['title']} · {STATUSES[r['status']]} · {r['detail']}"]
        for item in r['inputs']:
            period = item['slot']
            lines += [f"  - 观测 {item['id']} · {period['metric']} · {period['start']} 至 {period['end']} "
                      f"· {item['value']} {period['unit']} · 事实 {item['fact_id']}"]
            if item['replaces']:
                lines.append(f"    - 替代观测 {', '.join(item['replaces'])} · 更正依据 {item['reason']}")
    if not snapshot['results']:
        lines.append('当前范围无跟踪中的条件。')
    lines += ['', '## 复核事项', '']
    results = {item['condition_id']: item for item in snapshot['results']}
    for item in snapshot['review_queue']:
        result = results[item['condition_id']]
        action = item['action']
        state = ACTIONS[action['action']] + ' · ' + action['note'] if action else '待处理'
        lines.append(f"- {result['title']} / {result['rule']['title']} · {state}")
    if not snapshot['review_queue']:
        lines.append('本轮条件未产生复核事项。')
    lines += ['', '## 来源覆盖', '']
    lines += [f"- {s['label']} · {s['status'] if s['enabled'] else '已停用'} · 最近成功 {local_time(s['success_at'])}"
              for s in snapshot['sources']] or ['当前范围未配置采集来源。']
    lines.extend(source_markdown(snapshot.get('source_research', {})))
    lines += ['', '## 事实原文与版本', '']
    for f in snapshot['facts']:
        lines += [f"- {f['payload']['title']}（{f['id']}） · 核验时间 {local_time(f['confirmed_at'])}",
                  f"  - {f['payload']['statement']}"]
        lines.extend(source_lines(f['sources']))
    return '\n'.join(lines) + '\n'
