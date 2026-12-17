"""Offline research, no broker connections."""
import hashlib
import json
import re
import sys
from pathlib import Path

import pandas as pd
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from dayline_research.research import data

OUT = ROOT/'var/research/weekly_fullpool_v2'
# BEGIN PATH-REDACTED: TDX_ROOT; see docs/PATH_REDACTION.md
SOURCE = ROOT / 'market-data'
# END PATH-REDACTED: TDX_ROOT
FEATURES = ['mom5','mom20','mom60','mom120','vol','draw','activity','gap','intraday','turn']

def save(name,value):
    (OUT/name).write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False),'utf8')

def prepare(quote_root=None, opening_only=False):
    quote_root = SOURCE if quote_root is None else quote_root
    cache=SOURCE/'T0002/hq_cache'
    def table(name): return pd.read_csv(cache/name,header=None,encoding='gb18030',dtype=str).fillna('')
    etfs={(r[0],r[1]):r[2:4] for r in table('specetfdata.txt').itertuples(index=False,name=None)}
    lofs=set(table('speclofdata.txt')[1]); actions=data.decrypt_gbbq(cache/'gbbq',ROOT/'var/research/references/gbbq_reader.py.reference')
    actions={key:grp for key,grp in actions[actions.category.isin([1,11,12])].groupby(['market','code'])}
    bench=data.read_day(quote_root/'vipdoc/sh/lday/sh000300.day',100); cal=bench.index; bench[['open','close']].to_csv(OUT/'benchmark.csv')
    weeks=np.flatnonzero(cal.to_period('W-FRI')[:-1]!=cal.to_period('W-FRI')[1:]); sources=[]; excluded=[]; panels=[]; bars=[]
    blocked_indices={idx for (_,fund),(idx,_) in etfs.items() if idx and fund.startswith(('511','513','517','518','588','589'))}
    for market in ('sh','sz'):
        mid=int(market=='sh'); names=data.read_names(SOURCE,market)
        for path in sorted((quote_root/f'vipdoc/{market}/lday').glob('*.day')):
            code=path.stem[2:]; name=names.get(code,''); track=etfs.get((str(mid),code))
            if re.fullmatch(r'60[0135]\d{3}' if mid else r'(00[0123]|30[01])\d{3}',code): kind='stock'
            elif track and code not in lofs and 'ETF' in name.upper() and track[1] in ('0','1','62') and track[0] and track[0] not in blocked_indices and not re.search('债|港|恒生|海外|全球|货币|商品|黄金|豆粕|科创|双创|北证|美国|纳指|日经|沙特|中概|短融|能源化工|期货|有色金属期|中韩|东南亚|跨境',name): kind='etf'
            else: continue
            try: raw=data.read_day(path,1000 if kind=='etf' else 100)
            except ValueError as exc: excluded.append([path.stem,str(exc)]); continue
            raw=raw.loc[cal[0]:cal[-1]]
            if len(raw)<121: excluded.append([path.stem,'<121 bars']); continue
            raw=raw.reindex(cal); price=raw.close; previous=price.ffill().shift(); opening=raw.open; amount=raw.amount
            cash=np.zeros(len(cal)); bonus=cash.copy(); bad=cash.astype(bool); history=actions.get((mid,code))
            if history is not None:
                for event in history.itertuples():
                    day=pd.Timestamp(str(event.date)); pos=cal.searchsorted(day)
                    if day<cal[0] or pos>=len(cal): continue
                    if event.category==1 and event.rights==0 and min(event.cash,event.bonus)>=0: cash[pos]+=event.cash/10; bonus[pos]+=event.bonus/10
                    elif event.category==11 and kind=='etf' and .01<event.bonus<100: bonus[pos]=(1+bonus[pos])*event.bonus-1
                    else: bad[pos]=True
            ref=(previous-cash)/(1+bonus); factor=(previous/ref).where((cash!=0)|(bonus!=0),1).fillna(1).cumprod(); adj=price*factor; ret=adj.pct_change(fill_method=None)
            bad|=(ret.abs()>(.35 if kind=='etf' else .25)).fillna(False).to_numpy()
            feat=pd.DataFrame({f'mom{k}':adj/adj.shift(k)-1 for k in (5,20,60,120)}); feat['vol']=ret.rolling(20).std(); feat['draw']=adj/adj.rolling(60).max()-1
            feat['activity']=amount.rolling(5).mean()/amount.rolling(60).mean()-1; feat['gap']=(opening/ref-1).rolling(10).mean(); feat['intraday']=(price/opening-1).rolling(10).mean(); feat['turn']=np.log1p(amount.rolling(20).mean())
            feat=feat.replace([np.inf,-np.inf],np.nan); flag=pd.Series(bad,index=cal); feat.loc[flag.rolling(121,min_periods=1).max().astype(bool)|(amount<=0)]=np.nan
            adjopen=opening*factor; target=(adjopen.shift(-21)/adjopen.shift(-1)-1).mask(flag.rolling(21).max().shift(-21)>0)
            limit=.10 if kind=='etf' else (.20 if code.startswith(('300','301')) else .05); tick=.001 if kind=='etf' else .01
            up=opening>=np.floor(ref*(1+limit)/tick+.500001)*tick-tick*.01; down=opening<=np.floor(ref*(1-limit)/tick+.500001)*tick+tick*.01; valid=(amount>0)&(raw.volume>0)&(~bad)&ref.notna()
            if opening_only:
                valid=(opening>0)&(amount>0)&(raw.volume>0)&ref.notna()
            asset=len(sources); sources.append([path.stem,name,kind,track[0] if track else '',hashlib.sha256(path.read_bytes()).hexdigest()]); fields=feat.iloc[weeks].copy(); fields['target']=target.iloc[weeks]; fields['asset']=asset; fields['session']=weeks; panels.append(fields.dropna(subset=FEATURES))
            bars.append(np.array([opening,price,cash,bonus,valid&~up,valid&~down,bad],dtype='float32'))
    pd.DataFrame(sources,columns=['symbol','name','kind','index','sha256']).to_csv(OUT/'universe.csv',index=False,encoding='utf-8-sig'); save('exclusions.json',excluded); pd.concat(panels).to_pickle(OUT/'features.pkl'); np.save(OUT/'bars.npy',np.stack(bars)); print('prepared',len(bars),flush=True)

def basis(ranks):
    return np.column_stack([ranks,ranks**2,ranks[:,1]*ranks[:,4],ranks[:,2]*ranks[:,6],ranks[:,0]*ranks[:,9]])

def scores(panel,uni,start,end):
    out=[]; models={}
    for kind in ('stock','etf'):
        part=panel[panel.asset.isin(uni.index[uni.kind==kind]) & (panel.session<end)].copy()
        ranks=part.groupby('session')[FEATURES].rank(pct=True).to_numpy(dtype=float)-.5
        matrix=basis(ranks); eligible=(part.session.to_numpy()+21<start)&part.target.notna().to_numpy()
        train=part.loc[eligible]; label=train.groupby('session').target.rank(pct=True).to_numpy()-.5
        weights=1/train.groupby('session').asset.transform('count').to_numpy(); design=matrix[eligible]; gram=design.T@(design*weights[:,None]); resp=design.T@(weights*label)
        coeff=np.linalg.solve(gram+np.eye(len(gram))*.05*weights.sum()/12,resp); models[kind]={'coeff':coeff.tolist(),'train_rows':len(train),'last_label_session':int(train.session.max()+21)}
        part['ml']=matrix@coeff; part['momentum']=ranks[:,2]-.5*ranks[:,4]; part['blend']=part.groupby('session').ml.rank(pct=True)+part.groupby('session').momentum.rank(pct=True)
        part['kind']=kind; out.append(part.loc[(part.session>=start)&(part.turn>=np.log1p(3e6)),['session','kind','asset','ml','blend','momentum']])
    allscores=pd.concat(out,ignore_index=True); save(f'model_{start}.json',{'features':FEATURES,'models':models}); allscores.to_csv(OUT/f'signals_{start}.csv.gz',index=False)
    books={}
    for method in ['ml','momentum','blend']:
        book={}
        for (session,kind),grp in allscores.sort_values([method,'asset'],ascending=[False,True]).groupby(['session','kind'],sort=False):
            ordered=grp.asset.to_numpy(); book[session,kind]=(ordered[:150],set(ordered[:max(8,len(ordered)//5)]),set(ordered[:max(8,len(ordered)//2)]))
        books[method]=book
    return books

def simulate(cfg,books,uni,bars,bench,start,end,slip=0.,capacity=None,exit_age=None,policy=None,stale_after=None):
    method,ns,ne,patience,gate=cfg; book=books[method]; cal=bench.index; cash=300000.; held={}; nav=[(cal[start],cash,cash,0)]; logs=[]; warns=[]
    symbols=uni.symbol.to_numpy(); kinds=uni.kind.to_numpy(); tracks=uni['index'].to_numpy(); trend=bench.close.rolling(100).mean(); marks={}; scheduled={idx+1 for idx,kind in book}; sbudget=ns+ne
    entered={}; missing={}
    for day in range(start+1,end):
        cash*=(1.009)**((cal[day]-cal[day-1]).days/365.25)
        for asset in list(held):
            dividend,bonus=map(float,bars[asset,2:4,day]); cash+=held[asset]*dividend; held[asset]=int(np.floor(held[asset]*(1+bonus)+.0001)); marks[asset]=(marks[asset]-dividend)/(1+bonus)
            if bars[asset,6,day]: warns.append([str(cal[day].date()),symbols[asset],'unsupported action/jump while held'])
        if day in scheduled:
            if policy is not None:
                method,ns,ne,patience,gate=policy[day-1]
                book=books[method]; sbudget=ns+ne
            signal=day-1; budget=nav[-1][1]/sbudget; risk=not gate or bench.close.iloc[signal]>=trend.iloc[signal]; desired=[]
            expiring={asset for asset in held if exit_age is not None and day-entered[asset]>=exit_age}
            for kind,slots in [('stock',ns),('etf',ne)]:
                ranked,short,long=book.get((signal,kind),([],set(),set())); keep=short if patience==1 else long
                chosen=[asset for asset in held if kinds[asset]==kind and asset in keep and asset not in expiring][:slots] if risk else []; seen={tracks[asset] for asset in chosen}
                if risk:
                    for asset in ranked:
                        if len(chosen)>=slots: break
                        if asset in chosen or asset in expiring or (kind=='etf' and tracks[asset] in seen): continue
                        chosen.append(asset); seen.add(tracks[asset])
                desired+=chosen
            for asset in list(held):
                if asset in desired: continue
                px=float(bars[asset,0,day]); qty=held[asset]; fee=0.; status='blocked'
                if bars[asset,5,day]:
                    px*=1-slip
                    if capacity is not None: qty=min(qty,int(capacity.get((signal,asset),0)/(px*100))*100)
                    if qty:
                        fee=qty*px*.005+5; cash+=qty*px-fee; held[asset]-=qty; status='filled'
                        if not held[asset]: del held[asset]
                logs.append((cal[day],symbols[asset],'sell',status,qty,px,fee))
            for asset in desired:
                if asset in held: continue
                px=float(bars[asset,0,day]); fee=0.; status='blocked'; qty=0
                if bars[asset,4,day] and len(held)<sbudget:
                    px*=1+slip; prior=float(bars[asset,1,signal]); qty=min(int(max(0,budget-5)/(prior*1.005*100)),int(max(0,cash-5)/(px*1.005*100)))*100
                    if capacity is not None: qty=min(qty,int(capacity.get((signal,asset),0)/(px*100))*100)
                    if qty:
                        fee=qty*px*.005+5; cash-=qty*px+fee; held[asset]=qty; marks[asset]=px; entered[asset]=day; missing[asset]=0; status='filled'
                    else: status='insufficient_cash'
                logs.append((cal[day],symbols[asset],'buy',status,qty,px,fee))
        for asset in held:
            close=float(bars[asset,1,day]); marks[asset]=close if np.isfinite(close) else marks[asset]
            missing[asset]=0 if np.isfinite(close) else missing[asset]+1
            if stale_after is not None and missing[asset]>=stale_after: marks[asset]=0.
        assert cash>=-.001 and all(qty>=0 for qty in held.values()); nav.append((cal[day],cash+sum(qty*marks[asset] for asset,qty in held.items()),cash,len(held)))
    curve=pd.DataFrame(nav,columns=['date','nav','cash','positions']).set_index('date'); curve['benchmark']=bench.close.reindex(curve.index)/bench.close.iloc[start]*300000
    years=(curve.index[-1]-curve.index[0]).days/365.25; cagr=(curve.nav.iloc[-1]/300000)**(1/years)-1; bcagr=(curve.benchmark.iloc[-1]/300000)**(1/years)-1
    ledger=pd.DataFrame(logs,columns=['date','symbol','side','status','shares','price','fee']); gross=ledger.loc[ledger.status=='filled']; dd=(curve.nav/curve.nav.cummax()-1).min()
    stats=dict(cagr=cagr,benchmark_cagr=bcagr,excess=cagr-bcagr,drawdown=dd,final_nav=curve.nav.iloc[-1],trades=len(gross),fees=gross.fee.sum(),mean_cash=(curve.cash/curve.nav).mean(),held_warnings=len(warns),blocked=int((ledger.status=='blocked').sum()))
    return stats,curve,ledger,warns

def train():
    bench=pd.read_csv(OUT/'benchmark.csv',index_col=0,parse_dates=True); cal=bench.index; uni=pd.read_csv(OUT/'universe.csv',dtype={'index':str}).fillna(''); bars=np.load(OUT/'bars.npy',mmap_mode='r'); panel=pd.read_pickle(OUT/'features.pkl')
    weeks=sorted(panel.session.unique()); val=next(idx for idx in weeks if cal[idx]>=pd.Timestamp('2023-05-01')); test=next(idx for idx in weeks if cal[idx]>=pd.Timestamp('2025-01-01'))
    books=scores(panel,uni,val,test); results=[]
    for method in ['ml','blend','momentum']:
        for ns,ne in [(4,2),(8,2),(2,4),(4,0),(0,4)]:
            for patience in [1,2]:
                for gate in [False,True]:
                    cfg=(method,ns,ne,patience,gate); stats,*_=simulate(cfg,books,uni,bars,bench,val,test+1); results.append({'cfg':cfg,**stats,'objective':stats['excess']+.35*stats['drawdown']})
    frame=pd.DataFrame(results).sort_values('objective',ascending=False); frame.to_csv(OUT/'validation.csv',index=False)
    winner=frame.iloc[0].cfg; mix=frame[frame.cfg.map(lambda cfg:cfg[1]>0 and cfg[2]>0)].iloc[0].cfg; etf=frame[frame.cfg.map(lambda cfg:cfg[1]==0)].iloc[0].cfg
    save('locked_selection.json',{'winner':winner,'mix':mix,'etf':etf,'validation_start':str(cal[val].date()),'test_start':str(cal[test].date())}); books=scores(panel,uni,test,len(cal)); report={}
    for label,cfg in [('winner',winner),('mix',mix),('etf',etf),('simple',('momentum',4,2,1,False))]:
        stats,curve,ledger,warns=simulate(cfg,books,uni,bars,bench,test,len(cal)); curve.to_csv(OUT/f'{label}_nav.csv'); ledger.to_csv(OUT/f'{label}_orders.csv',index=False); save(f'{label}_warnings.json',warns)
        rolling=[]
        for first in curve.groupby(curve.index.to_period('M')).head(1).index:
            last=curve.index.searchsorted(first+pd.DateOffset(years=1));
            if last<len(curve): rolling.append(float(curve.nav.iloc[last]/curve.nav.loc[first]-1))
        report[label]={'cfg':cfg,**stats,'rolling_1y':rolling};
    restarts=[]
    for first in pd.Series(weeks,index=cal[weeks]).loc[cal[test]:].groupby(lambda day:day.to_period('M')).head(1):
        last=cal.searchsorted(cal[first]+pd.DateOffset(years=1));
        if last>=len(cal): continue
        stats,curve,_,_=simulate(winner,books,uni,bars,bench,first,last+1); restarts.append({'start':str(cal[first].date()),'end':str(cal[last].date()),**stats})
    pd.DataFrame(restarts).to_csv(OUT/'monthly_restarts.csv',index=False)
    report['slippage_20bp_each_side']=simulate(winner,books,uni,bars,bench,test,len(cal),slip=.002)[0]
    save('test_report.json',report); print(json.dumps(report,indent=2))

if __name__=='__main__':
    OUT.mkdir(parents=True,exist_ok=True)
    if sys.argv[1]=='prepare': prepare()
    elif sys.argv[1]=='train': train()
