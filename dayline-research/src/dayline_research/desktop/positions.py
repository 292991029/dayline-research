"""Manual ledger, moving average cost and FIFO date eligibility; no orders."""
from __future__ import annotations
from datetime import date
from decimal import Decimal, InvalidOperation


def position(rows, calendar, as_of, quote=None):
    shares=0
    book=Decimal('0')
    realized=Decimal('0')
    lots=[]
    for r in sorted(rows,key=lambda r:(r['day'],r.get('id') or 10**12)):
        if r.get('deleted'): continue
        try:
            day=date.fromisoformat(r['day'])
            price=Decimal(str(r['price']))
            fees=Decimal(str(r.get('fees',0)))
            quantity=int(r['quantity'])
        except (ValueError,InvalidOperation,TypeError) as exc:
            raise ValueError('日期、价格、数量或费用格式不正确') from exc
        if str(quantity)!=str(r['quantity']) or quantity<=0 or not price.is_finite() or price<=0 or not fees.is_finite() or fees<0:
            raise ValueError('数量须为正整数；价格须为正数；费用不可为负')
        if day>date.today():raise ValueError('不能录入未来发生的交易')
        if r['day'] not in calendar:raise ValueError('买卖日期不在当前已验证的市场交易日历内')
        if r['side']=='buy':
            book+=price*quantity+fees
            shares+=quantity
            lots.append({'day':r['day'],'quantity':quantity})
        elif r['side']=='sell':
            eligible=sum(l['quantity'] for l in lots if l['day']<r['day'])
            if quantity>eligible:raise ValueError('卖出数量超过已有可卖数量；新买证券不能当日卖出')
            avg=book/shares
            realized+=price*quantity-fees-avg*quantity
            book-=avg*quantity
            shares-=quantity
            rest=quantity
            for lot in lots:
                if lot['day']>=r['day']:continue
                taken=min(rest,lot['quantity'])
                lot['quantity']-=taken
                rest-=taken
                if not rest:break
        else:raise ValueError('不支持的记录类型')
    remaining=[l for l in lots if l['quantity']]
    first=remaining[0]['day'] if remaining else None
    age=sum(first<d<=as_of for d in calendar) if first else 0
    average=book/shares if shares else Decimal('0')
    unrealized=Decimal(str(quote))*shares-book if quote is not None else None
    quote_precedes_trade=any(r['day']>as_of for r in rows if not r.get('deleted'))
    if quote_precedes_trade:unrealized=None
    return {'quantity':shares,'average_cost':float(average),'book_cost':float(book),
            'realized':float(realized),'unrealized':float(unrealized) if unrealized is not None else None,
            'return':float(unrealized/book) if unrealized is not None and book else None,
            'eligible_quantity':sum(l['quantity'] for l in remaining if l['day']<as_of),
            'first_day':first,'holding_sessions':age,'quote_precedes_trade':quote_precedes_trade}
