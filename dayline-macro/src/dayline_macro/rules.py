"""Pure validation and evaluation for the supported local research conditions."""
from datetime import date, timedelta, timezone
from decimal import Decimal, InvalidOperation
from calendar import monthrange
import operator
import re

from .core import MacroError, text, validate_scope


CHINA = timezone(timedelta(hours=8))
VERSION = 1
OPERATORS = {'gt': ('>', operator.gt), 'ge': ('≥', operator.ge),
             'lt': ('<', operator.lt), 'le': ('≤', operator.le),
             'eq': ('=', operator.eq), 'ne': ('≠', operator.ne)}
BASES = {'single': '单期', 'cumulative': '累计', 'point': '时点'}
CONSOLIDATION = {'group': '合并', 'parent': '母公司', 'fund': '基金', 'other': '其他（定义中注明）'}
STATUSES = {'satisfied': '满足', 'not_satisfied': '不满足', 'insufficient_data': '数据不足',
            'not_comparable': '口径不可比', 'conflict': '有待核实的冲突',
            'manual_required': '待人工判断', 'due': '已到期', 'not_due': '未到期'}
KINDS = {'numeric_threshold': '数值阈值', 'numeric_compare': '两期观测比较',
         'date_due': '检查日期', 'manual_review': '人工复核'}


def iso_date(value, label):
    try:
        result = date.fromisoformat(value)
        if result.isoformat() != value:
            raise ValueError()
        return value
    except (TypeError, ValueError):
        raise MacroError(f'{label}请填写 YYYY-MM-DD。') from None


def decimal_string(value):
    if not isinstance(value, str) or not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)', value.strip()):
        raise MacroError('数值请填写有限的十进制数字，不含千分位或指数。')
    if len(value) > 100:
        raise MacroError('数值过长。')
    try:
        number = Decimal(value)
        normalized = format(number, 'f')
        if '.' in normalized:
            normalized = normalized.rstrip('0').rstrip('.')
        return '0' if not number else normalized
    except InvalidOperation:
        raise MacroError('数值无效。') from None


def slot(value):
    if not isinstance(value, dict):
        raise MacroError('请填写观测范围和口径。')
    scope = validate_scope(text(value.get('scope'), '观测范围', 110))
    start = iso_date(value.get('start'), '期间开始')
    end = iso_date(value.get('end'), '期间结束')
    basis, consolidation = value.get('basis'), value.get('consolidation')
    if basis not in BASES or consolidation not in CONSOLIDATION:
        raise MacroError('请选择统计方式和合并范围。')
    if start > end or (basis == 'point' and start != end):
        raise MacroError('期间顺序不正确。时点数据的开始和结束应为同一天。')
    currency = text(value.get('currency', ''), '币种', 3, empty=True).upper()
    if currency and not re.fullmatch(r'[A-Z]{3}', currency):
        raise MacroError('币种请使用三位字母，如 CNY。无币种的指标可留空。')
    return {'scope': scope, 'metric': text(value.get('metric'), '指标名称', 100),
            'definition': text(value.get('definition'), '指标定义', 500),
            'unit': text(value.get('unit'), '原单位', 100), 'currency': currency,
            'basis': basis, 'consolidation': consolidation, 'start': start, 'end': end}


def condition(value):
    if not isinstance(value, dict):
        raise MacroError('请填写检查条件。')
    kind = value.get('kind')
    if kind not in KINDS:
        raise MacroError('请选择支持的条件类型。')
    result = {'kind': kind, 'title': text(value.get('title'), '条件名称', 120)}
    if kind == 'date_due':
        return result | {'date': iso_date(value.get('date'), '检查日期')}
    if kind == 'manual_review':
        return result | {'question': text(value.get('question'), '人工检查事项', 2000)}
    op = value.get('op')
    if op not in OPERATORS:
        raise MacroError('请选择比较符。')
    result |= {'op': op, 'left': slot(value.get('left'))}
    if kind == 'numeric_threshold':
        return result | {'threshold': decimal_string(value.get('threshold'))}
    if value.get('relation') not in {'previous_period', 'year_over_year'}:
        raise MacroError('请选择期间关系。')
    return result | {'right': slot(value.get('right')), 'relation': value['relation']}


def comparable(left, right, relation):
    if any(left[key] != right[key] for key in left if key not in {'start', 'end'}):
        return False
    if relation == 'previous_period':
        if left['basis'] != 'single':
            return False
        a, b, c, d = (date.fromisoformat(slot[key]) for slot in (left, right) for key in ('start', 'end'))
        if a.day != 1 or c.day != 1 or not (_month_end(b) and _month_end(d)):
            return False
        ia, ib, ic, id_ = (p.year * 12 + p.month for p in (a, b, c, d))
        return ia == id_ + 1 and ib - ia == id_ - ic
    for key in ('start', 'end'):
        a, b = date.fromisoformat(left[key]), date.fromisoformat(right[key])
        if (a.year, a.month) != (b.year + 1, b.month):
            return False
        if a.day != b.day and not (_month_end(a) and _month_end(b)):
            return False
    return True


def _month_end(day):
    return day.day == monthrange(day.year, day.month)[1]


def evaluate(rule, observations, as_of):
    """Evaluate a saved rule against active, verified observations from one read snapshot."""
    kind = rule['kind']
    if kind == 'manual_review':
        return {'status': 'manual_required', 'detail': rule['question'], 'inputs': []}
    if kind == 'date_due':
        due = as_of.astimezone(CHINA).date().isoformat() >= rule['date']
        return {'status': 'due' if due else 'not_due', 'detail': '检查日期 ' + rule['date'], 'inputs': []}

    selectors = [rule['left']]
    if kind == 'numeric_compare':
        selectors.append(rule['right'])
        if not comparable(*selectors, rule['relation']):
            return {'status': 'not_comparable', 'detail': '比较范围、指标定义、单位、币种或报告期不一致。',
                    'inputs': []}
    matches = [[obs for obs in observations if obs['slot'] == selector] for selector in selectors]
    inputs = [item for group in matches for item in group]
    if any(len({item['value'] for item in group}) > 1 for group in matches):
        return {'status': 'conflict', 'detail': '同一指标口径与期间下有不同的已核验值。', 'inputs': inputs}
    if not all(matches):
        # Explain an incompatible observed value without substituting it for the requested one.
        near = [obs for selector, group in zip(selectors, matches) if not group for obs in observations
                if all(obs['slot'][key] == selector[key] for key in ('scope', 'metric', 'start', 'end'))]
        return {'status': 'not_comparable' if near else 'insufficient_data',
                'detail': '现有同名观测口径不同。' if near else '缺少指定期间及口径的已核验观测。',
                'inputs': inputs + near}
    left = matches[0][0]['value']
    right = matches[1][0]['value'] if kind == 'numeric_compare' else rule['threshold']
    sign, compare = OPERATORS[rule['op']]
    return {'status': 'satisfied' if compare(Decimal(left), Decimal(right)) else 'not_satisfied',
            'detail': f"{left} {sign} {right}（{rule['left']['unit']}）", 'inputs': inputs}
