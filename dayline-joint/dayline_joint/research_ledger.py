"""Cash and equity checks for historical simulations only. No order or account I/O."""

from dataclasses import dataclass, field
from datetime import date
from math import isclose, isfinite


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def amount(value, label):
    v = float(value)
    require(isfinite(v) and v >= -1e-7, label)
    return max(v, 0.0)


@dataclass(frozen=True)
class Costs:
    """A declared scenario. The fixed component is distinct from the minimum."""
    rate: float
    fixed: float = 0.0
    minimum: float = 0.0
    transfer: float = 0.0
    sale_tax: float = 0.0

    def fee(self, gross, *, sale=False):
        gross = amount(gross, '交易金额无效')
        require(all(isfinite(x) and x >= 0 for x in
                    (self.rate, self.fixed, self.minimum, self.transfer, self.sale_tax)), '费用参数无效')
        if not gross:
            return 0.0
        return (self.fixed + max(self.minimum, gross * self.rate)
                + gross * (self.transfer + (self.sale_tax if sale else 0)))


def archived_cost(session, rate, *, stock, fixed=5.0, minimum=0.0):
    """Rates used by the historical Dayline simulations, not a live broker quote."""
    day = date.fromisoformat(str(session))
    return Costs(rate, fixed, minimum,
                 (0.00002 if day < date(2022, 4, 29) else 0.00001) if stock else 0.0,
                 (0.001 if day < date(2023, 8, 28) else 0.0005) if stock else 0.0)


@dataclass(frozen=True)
class BookDay:
    session: date
    cash: float
    marked: float
    receivable: float
    positions: int
    nav: float
    unknown: bool = False

    def check(self):
        for key in ('cash', 'marked', 'receivable', 'nav'):
            amount(getattr(self, key), '估值或现金无效')
        require(type(self.session) is date and type(self.positions) is int and self.positions >= 0, '日期或持仓数量无效')
        require(self.positions or self.marked < 1e-6, '空仓仍有证券市值')
        require(self.nav > 0 and isclose(self.nav, self.cash + self.marked + self.receivable,
                                         abs_tol=1e-5, rel_tol=1e-10), '净值与现金、市值、应收不符')

    @property
    def cleared(self):
        self.check()
        return not (self.unknown or self.positions or self.receivable > 1e-6 or self.marked > 1e-6)


def summarize(capital, days, sessions):
    """Require a complete date grid. No cash CAGR for an unsettled or uncertain path."""
    days = tuple(days)
    wanted = tuple(sessions)
    require(wanted and len(wanted) == len(days)
            and all(day.session == d for day, d in zip(days, wanted)), '缺交易日或日期不一致')
    require(all(a < b for a, b in zip(wanted, wanted[1:])), '交易日不递增')
    peak = amount(capital, '本金无效')
    require(peak > 0, '本金必须为正')
    drawdown = 0.0
    uncertain = False
    for day in days:
        day.check()
        uncertain |= day.unknown
        peak = max(peak, day.nav)
        drawdown = min(drawdown, day.nav / peak - 1)
    last = days[-1]
    cleared = last.cleared and not uncertain
    elapsed = (wanted[-1] - wanted[0]).days
    return dict(days=len(days), max_drawdown=drawdown, marked_nav=last.nav,
                pending=last.receivable, positions=last.positions, cleared=cleared,
                final_cash=last.cash if cleared else None,
                cash_cagr=(last.cash / capital) ** (365.25 / elapsed) - 1 if cleared and elapsed else None)


@dataclass
class PaperCash:
    """Independent reconciliation of simulated events. Inputs are executed quantities only."""
    cash: float
    holdings: dict[str, int] = field(default_factory=dict)
    receivable: float = 0.0
    session: date | None = None
    _sellable: dict[str, int] = field(default_factory=dict, init=False)
    _locked: dict[str, list] = field(default_factory=dict, init=False)

    def __post_init__(self):
        self.cash = amount(self.cash, '本金无效')
        self.receivable = amount(self.receivable, '应收无效')
        self.holdings = dict(self.holdings)
        require(all(k and type(n) is int and n > 0 for k, n in self.holdings.items()), '初始持仓不符')

    def open_day(self, session, interest=0.0):
        require(type(session) is date and (self.session is None or self.session < session), '账本日期不递增')
        balance = amount(self.cash + interest, '利息入账后余额无效')
        self.cash, self.session = balance, session
        self._sellable = dict(self.holdings)
        for code, items in self._locked.items():
            self._locked[code] = [(d, n) for d, n in items if d > session]
            self._sellable[code] = self.holdings.get(code, 0) - sum(n for _, n in self._locked[code])

    def entitlement(self, code, *, dividend=0.0, stock=0, available=None):
        """Ex-date event before opening trades. Cash becomes spendable only on payment."""
        require(self.session and code in self.holdings, '缺少权益登记持仓')
        require(type(stock) is int and stock >= 0, '股数无效')
        require(not stock or (type(available) is date and available >= self.session), '缺送股上市日期')
        self.receivable += amount(dividend, '分红无效')
        if stock:
            self.holdings[code] += stock
            if available == self.session:
                self._sellable[code] += stock
            else:
                self._locked.setdefault(code, []).append((available, stock))

    def pay(self, credit):
        require(self.session, '缺少账本日期')
        credit = amount(credit, '到账金额无效')
        debt = amount(self.receivable - credit, '超额支付应收')
        self.receivable, self.cash = debt, self.cash + credit

    def fill(self, code, quantity, price, costs, *, dividend_tax=0.0, lot=100):
        require(self.session and code and type(quantity) is int and quantity != 0, '没有实际成交')
        require(type(lot) is int and lot > 0 and isfinite(price) and price > 0, '成交单价或每手数量无效')
        sell = quantity < 0
        tax = amount(dividend_tax, '红利税无效')
        if sell:
            require(-quantity <= self._sellable.get(code, 0), '卖出超过 T+1 可用股数')
        else:
            require(quantity % lot == 0 and not tax, '买入股数或税款无效')
        fee = costs.fee(abs(quantity) * price, sale=sell)
        balance = amount(self.cash - quantity * price - fee - tax, '可用现金不足')
        after = self.holdings.get(code, 0) + quantity
        self.cash = balance
        if sell:
            self._sellable[code] += quantity
        if after:
            self.holdings[code] = after
        else:
            self.holdings.pop(code)
        return fee
