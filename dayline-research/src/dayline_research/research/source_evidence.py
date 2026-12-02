"""Create quoted search leads from collected public rows."""
from datetime import datetime
import json
from urllib.parse import urlsplit

from dayline_research.research.source_selection import records


def evidence(security, snapshots):
    items = []
    runs = []
    seen = set()
    errors = []
    for snapshot in sorted(snapshots, reverse=True):
        for path in sorted(snapshot.glob('*.json')):
            try:
                source, rows = records(path)
                if source['requested_security'] != security:
                    continue
                runs.append({k: v for k, v in source.items() if k not in ('data', 'error')})
                if source['status'] != 'ok':
                    if source['status'] != 'empty':
                        errors.append({'feed': path.stem, 'status': source['status'],
                                       'error_type': source.get('error_type')})
                    continue
                if path.stem not in ('notice-cninfo', 'notice-em', 'news-em', 'dividend-cninfo',
                                     'industry-sw', 'concept-members-em'):
                    continue
                fetched = datetime.fromisoformat(source['retrieved_at'])
                if fetched.tzinfo is None:
                    raise ValueError('采集时间缺少时区')
                for row in rows:
                    item = lead(path.stem, row, security[3:], source['parameters'])
                    if item is None:
                        continue
                    key = json.dumps(item, sort_keys=True, ensure_ascii=False), source['sha256']
                    if key in seen:
                        continue
                    seen.add(key)
                    items.append(dict(item, retrieved_at=fetched.isoformat(), file=str(path),
                                      sha256=source['sha256'], feed=path.stem))
            except (ValueError, OSError, KeyError, TypeError) as exc:
                errors.append({'file': str(path), 'error': str(exc)})
    return {'security': security, 'usage': '检索线索。先打开来源核对原文、对象、日期及数字，行业和概念仅按采集时点使用。',
            'items': items, 'issues': errors, 'runs': runs}


def lead(feed, row, code, parameters):
    title = detail = source_date = None
    if feed in ('notice-cninfo', 'notice-em') and str(row['代码']).zfill(6) == code:
        kind = 'disclosure_link' if feed == 'notice-cninfo' else 'disclosure_index'
        title = row['公告标题']
        source_date = row.get('公告时间') or row.get('公告日期')
        url = row.get('公告链接') or row.get('网址')
    elif feed == 'news-em':
        kind, title, url = 'news_excerpt', row['新闻标题'], row['新闻链接']
        source_date = row['发布时间']
        detail = {'publisher': row['文章来源'], 'excerpt': row['新闻内容']}
    elif feed == 'dividend-cninfo':
        kind, title = 'dividend_record', row['实施方案分红说明']
        url = 'https://webapi.cninfo.com.cn/#/apiDoc'
        source_date = row['实施方案公告日期']
        detail = {'record_date': row['股权登记日'], 'ex_date': row['除权日'],
                  'pay_date': row.get('派息日'), 'report': row['报告时间']}
    elif feed == 'industry-sw' and str(row['证券代码']).zfill(6) == code:
        kind, title = 'industry_snapshot', f"申万指数 {parameters['symbol']} 当前成份"
        url = ('https://www.swsresearch.com/institute_sw/allIndex/releasedIndex/releasedetail'
               f"?code={parameters['symbol']}")
        detail = {'inclusion_date': row['计入日期'], 'name': row['证券名称'],
                  'index_code': parameters['symbol'], 'weight': str(row.get('最新权重', ''))}
    elif feed == 'concept-members-em' and str(row.get('代码', '')).zfill(6) == code:
        from urllib.parse import urlencode
        kind, title = 'concept_snapshot', f"东方财富概念 {parameters['symbol']} 当前成份"
        url = 'https://quote.eastmoney.com/center/boardlist.html?' + urlencode({'concept': parameters['symbol']})
        detail = {'name': row.get('名称'), 'concept': parameters['symbol']}
    else:
        return None
    if not title or not url or urlsplit(url).scheme not in ('https', 'http') or not urlsplit(url).hostname:
        return None
    return {'kind': kind, 'title': title, 'url': url, 'source_date': source_date, 'detail': detail}
