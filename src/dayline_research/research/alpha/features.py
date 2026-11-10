"""Feature formulas transferred without change from frozen alpha study v1."""
import numpy as np
import pandas as pd

FEATURES=['M','mid','R','volume','risk','V']

def prepare_frame(frame,benchmark,calendar):
    a=frame.reindex(calendar).copy()
    ratio=a.amount/(a.volume*a.close)
    a['volume_multiplier']=np.where(ratio.between(50,150),100.,1.)
    a['volume_normalized']=a.volume*a.volume_multiplier
    vwap=a.amount/a.volume_normalized
    unit_ok=vwap.between(a.low*.95,a.high*1.05)
    c=a.adj_close
    m=benchmark.adj_close.reindex(calendar)
    f=pd.DataFrame(index=calendar)
    f['M']=np.log(c/c.shift(20))-np.log(m/m.shift(20))
    f['mid']=np.log(c.shift(5)/c.shift(60))-np.log(m.shift(5)/m.shift(60))
    f['R']=-(np.log(c/c.shift(5))-np.log(m/m.shift(5)))
    f['volume']=np.log(a.volume_normalized/a.volume_normalized.shift().rolling(20).median())
    f['risk']=c.pct_change(fill_method=None).rolling(20).std()
    valid=(a.close>0)&(a.volume>0)&~a.unsupported.fillna(False).astype(bool)&unit_ok
    # No rolling window crosses missing bars or an unsupported reset.
    f.loc[valid.rolling(61,min_periods=61).sum()!=61,:]=np.nan
    a['capacity']=a.amount.shift().rolling(20).mean()*.01
    return a,f.replace([np.inf,-np.inf],np.nan)

def rank_features(f):
    f=f.copy()
    for col in FEATURES[:-1]:
        f[col]=f.groupby(['date','group'])[col].transform(lambda x:2*(x.rank(method='average')-.5)/len(x)-1)
    f['V']=f.M*f.volume.clip(lower=0)
    return f
