"""Score a paired, independently reviewed inventory of public source results."""
from collections import Counter
from datetime import datetime

from .core import MacroError, digest, web_url


def compare(plan, inventory):
    """Each row represents one reviewed material, including missing and rejected ones."""
    required = ('securities', 'as_of', 'model', 'prompt_sha256', 'budget', 'source_scope')
    if not all(plan.get(key) for key in required):
        raise MacroError('评价协议缺少样本范围、截止、模型、提示版本或预算。')
    as_of = datetime.fromisoformat(plan['as_of'])
    if not as_of.tzinfo:
        raise MacroError('评价截止必须带时区。')
    counters = {side: Counter() for side in ('baseline', 'extended')}
    added = []
    seen = set()
    reviewed = 0
    errors = {'wrong_security', 'unsupported_number', 'future_information'}
    for row in inventory:
        identity = row['identity']
        if identity in seen or row['security'] not in plan['securities']:
            raise MacroError('评审清单出现重复材料或范围外证券。')
        seen.add(identity)
        states = {}
        for side, count in counters.items():
            result = row[side]
            status = result['status']
            if status not in {'missing', 'duplicate', 'pending', 'verified', 'rejected'}:
                raise MacroError('材料核查状态无效。')
            if status != 'missing':
                found = datetime.fromisoformat(result['first_seen'])
                if not found.tzinfo or found > as_of:
                    status = 'rejected'
                    count['future_information'] += 1
                if result.get('body'):
                    count['body'] += 1
            for error in errors.intersection(result.get('errors', [])):
                count[error] += 1
            count[status] += 1
            states[side] = status
        if states['extended'] == 'verified' and states['baseline'] == 'missing':
            added.append(identity)
        if any(value in {'verified', 'rejected', 'duplicate'} for value in states.values()):
            reviewed += 1
    metrics = {}
    for key, count in counters.items():
        found = sum(count[state] for state in ('verified', 'pending', 'duplicate', 'rejected'))
        reviewed_count = count['verified'] + count['rejected']
        metrics[key] = {'retrieved': found, 'body_rate': count['body'] / found if found else None,
                        'review_pass_rate': count['verified'] / reviewed_count if reviewed_count else None,
                        'pending_rate': count['pending'] / found if found else None,
                        'duplicate_rate': count['duplicate'] / found if found else None}
    return {'plan_sha256': digest(plan), 'inventory': len(seen), 'reviewed': reviewed, 'metrics': metrics,
            'status': 'reviewed_sample' if reviewed else 'awaiting_review',
            'coverage': {key: dict(count) for key, count in counters.items()},
            'incremental_verified': added, 'scope': plan['source_scope'],
            'request_usage': plan.get('request_usage', {})}


def review_inventory(plan, store, hits):
    """Keep fixed-scope hit/miss pairs for reviewers; pending results are not scored as facts."""
    from collections import defaultdict
    rows = defaultdict(dict)
    for security in plan['securities']:
        scope = 'security:' + security
        leads = store.rows("""SELECT d.id,d.title,d.url,d.fetched_at,m.payload FROM source_materials m
            JOIN documents d ON d.id=m.document_id JOIN document_links l ON l.document_id=d.id
            WHERE l.scope=? AND json_extract(m.payload,'$.kind') IN ('disclosure_link','disclosure_index')
            ORDER BY d.fetched_at DESC,d.id LIMIT 10""", (scope,))
        for lead in leads:
            key = web_url(lead['url']).replace('http://', 'https://', 1)
            originals = store.rows("""SELECT document_id FROM source_materials
                    WHERE json_extract(payload,'$.index_document')=?""", (lead['id'],))
            rows[(security, key)]['extended'] = {'status': 'pending', 'first_seen': lead['fetched_at'],
                                                  'title': lead['title'], 'body': bool(originals)}
        for hit in hits.get(security, []):
            try:
                key = web_url(hit['url']).replace('http://', 'https://', 1)
            except (MacroError, KeyError):
                continue
            result = {'status': 'pending', 'first_seen': hit['first_seen'],
                      'title': hit.get('title'), 'body': False}
            rows[(security, key)]['baseline'] = result
            rows[(security, key)].setdefault('extended', result)
    return [{'identity': digest([security, key]), 'security': security, 'url': key,
             'baseline': sides.get('baseline', {'status': 'missing'}),
             'extended': sides.get('extended', {'status': 'missing'})}
            for (security, key), sides in rows.items()]
