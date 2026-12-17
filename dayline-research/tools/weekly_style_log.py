"""Record weekly board-relative style exposures and reproduce three-size portfolio checks."""
import argparse
import hashlib
from pathlib import Path

import numpy as np
import pandas as pd

from weekly_fullpool import ROOT, data


LOG = ROOT.parent / 'Dayline周度同步包' / '研究日志'
PORTFOLIO = ('old', 0, 4, 0, 7000, 2, 0, 1, 0.)


def record_week(day, boards, model_date, actions_date):
    rows = []
    for board, pool in boards.items():
        if pool.empty:
            continue
        top = pool.head(10)
        for column in ['mom20','close','turn','vol','mom120']:
            percentile = pool[column].rank(pct=True)
            raw = np.expm1(pool[column]) if column == 'turn' else pool[column]
            rows.append(dict(board=board, factor=column, count=len(pool), picked=len(top),
                             pool_median=raw.median(), top_median=raw.loc[top.index].median(),
                             median_percentile=percentile.loc[top.index].median(),
                             bottom_quintile=int((percentile.loc[top.index]<=.20).sum()),
                             top_below_5=int((top.close<5).sum()), pool_below_5=int((pool.close<5).sum()),
                             negative_20d=int((top.mom20<0).sum()),
                             picks=' '.join(top.symbol), model_date=str(model_date), actions_date=str(actions_date)))
    LOG.mkdir(parents=True,exist_ok=True)
    payload=pd.DataFrame(rows).to_csv(index=False,float_format='%.9g').encode('utf-8-sig')
    key=hashlib.sha256(payload).hexdigest()[:12]
    path=LOG/f'{day}-板块风格-{key}.csv'
    if not path.exists():
        path.write_bytes(payload)
    report = path.with_suffix('.md')
    if rows and not report.exists():
        lines = [f'# {day} 周榜研究日志', '',
                 f'模型系数日期 {model_date}。各项分位均以当周本板块通过筛选的股票为参照。科创板仅供观察。', '',
                 '| 板块 | 候选/合格池 | 候选/全池股价中位数（元） | 候选/全池20日收益中位数 | 跌幅最深两成（只） | 成交额最低两成（只） |',
                 '|---|---:|---:|---:|---:|---:|']
        for board, group in pd.DataFrame(rows).groupby('board', sort=False):
            factors = group.set_index('factor')
            price, momentum, amount = (factors.loc[key] for key in ('close', 'mom20', 'turn'))
            lines.append(f"| {board} | {price.picked}/{price['count']} | "
                         f"{price.top_median:.2f}/{price.pool_median:.2f} | "
                         f"{momentum.top_median:.1%}/{momentum.pool_median:.1%} | "
                         f"{momentum.bottom_quintile} | {amount.bottom_quintile} |")
        lines.extend(['', f'逐项分位和入选代码见[同周快照]({path.name})。'])
        report.write_text('\n'.join(lines)+'\n', encoding='utf-8')


def capital_study():
    import risk50_review as review
    import aggressive_30k as experiment
    from functools import lru_cache

    results=[]; historical=[]
    LOG.mkdir(parents=True,exist_ok=True)
    for era in ('early','bridge','modern'):
        engine=review.engine(era)
        source=experiment.SOURCE
        panel=pd.read_pickle(source/'features.pkl')[['session','asset','mom20']]
        ranks, heads=engine.ranks('old',0)
        for pos,group in panel[panel.session.isin(engine.sessions)].groupby('session'):
            week=engine.week[pos]
            group=group[group.asset.map(lambda asset: ranks[week,asset]>0 and engine.kinds[asset]==0)].set_index('asset')
            if group.empty:continue
            selected=heads[week,0][:10]
            group['price']=engine.bars[group.index.to_numpy(),1,pos]
            group['amount']=engine.amount[week,group.index.to_numpy()]
            for factor in ['mom20','price','amount']:
                pct=group[factor].rank(pct=True).loc[selected]
                historical.append(dict(era=era,day=engine.cal[pos],factor=factor,
                                       median_percentile=pct.median(),bottom_quintile=(pct<=.2).mean()))

        @lru_cache(maxsize=None)
        def amounts(asset):
            symbol=engine.uni.symbol.iloc[asset]
            path=source/f'extract/vipdoc/{symbol[:2]}/lday/{symbol}.day'
            records=np.fromfile(path,dtype=data.DAY_DTYPE)
            index=pd.to_datetime(records['date'].astype(str),format='%Y%m%d')
            return pd.Series(records['amount'].astype(float),index=index).reindex(engine.cal).fillna(0).rolling(20).mean().fillna(0).to_numpy()

        windows=[(era,engine.start,len(engine.cal)-1)]
        if era=='modern':
            windows.append(('recent',engine.cut,len(engine.cal)-1))
        for label,first,last in windows:
            for capital in (30000,300000,3000000):
                for cap in (0,.01):
                    def order_limit(asset,signal):
                        return cap*amounts(asset)[signal]
                    stats,_,trades=engine.run(PORTFOLIO,first,last,slip=.001,trace=True,
                                              capital=capital,order_limit=order_limit if cap else None)
                    requested=[];exceeds=0
                    for stamp,symbol,order,fill,raw,price,fee,cash in trades:
                        if fill:
                            idx=engine.uni.index[engine.uni.symbol==symbol][0]
                            adv=amounts(idx)[engine.cal.get_loc(stamp)-1]
                            if adv>0:
                                ratio=abs(fill)*price/adv
                                requested.append(ratio);exceeds+=ratio>.01000001
                    if cap:assert exceeds==0
                    results.append(dict(period=label,from_date=engine.cal[first],to_date=engine.cal[last],capital=capital,
                                        variant='original',adv_cap=cap,max_participation=max(requested,default=0),over_one_pct=exceeds,**stats))
        liquid_ranks = np.zeros_like(ranks)
        liquid_heads = dict(heads)
        for (pos,kind), group in engine.groups.items():
            if kind != 'stock':
                continue
            wk = engine.week[pos]
            candidates = group.loc[group.turn.rank(pct=True)>.20].sort_values(
                ['old','asset'],ascending=[False,True])
            assets = candidates.asset.to_numpy()
            liquid_heads[wk,0] = assets[:60]
            liquid_ranks[wk,assets] = np.ceil(np.arange(len(assets),0,-1)*10000/len(assets))
        engine.maps['liquid_control',0] = liquid_ranks
        engine.tops['liquid_control',0] = liquid_heads
        for label,first,last in windows:
            for capital in (30000,300000,3000000):
                stats,_,_=engine.run(('liquid_control',*PORTFOLIO[1:]),first,last,slip=.001,capital=capital,
                                     order_limit=lambda asset,signal:.01*amounts(asset)[signal])
                results.append(dict(period=label,from_date=engine.cal[first],to_date=engine.cal[last],capital=capital,
                                    variant='exclude_bottom_liquidity_quintile',adv_cap=.01,**stats))
        amounts.cache_clear()
    pd.DataFrame(results).to_csv(LOG/'2026-11-23-资金规模复核.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(historical).to_csv(LOG/'2026-11-23-历史每周风格.csv',index=False,encoding='utf-8-sig')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('command',choices=['capital'])
    parser.parse_args()
    capital_study()
