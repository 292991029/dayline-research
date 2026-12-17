"""Generate a dated, offline research handoff; never submit orders or write to Notion."""
import argparse
import csv
import hashlib
import json
import math
import re
import struct
import unicodedata
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from weekly_fullpool import ROOT, SOURCE, FEATURES, basis, data
from weekly_style_log import record_week
from weekly_st_register import first_observations, read_names
from weekly_forward_record import ordered_board_picks, release_status, save_feedback, save_signals
from dayline_research.desktop.freshness import TZ, expected_session, is_session

PACK=ROOT.parent/'Dayline周度同步包'
ARCH=ROOT/'var/research/weekly_walk_v3'
FIELDS=['期号','截止日期','可用现金','全部持仓','本周变动','确认状态']


def last_date(root):
    with (root/'vipdoc/sh/lday/sh000300.day').open('rb') as stream:
        stream.seek(-32,2);return struct.unpack('<I',stream.read(4))[0]


def latest_quote_root(roots):
    available = []
    for root in roots:
        try:
            available.append((root, last_date(root)))
        except FileNotFoundError:
            continue
    if not available:
        raise ValueError('缺少沪深300基准日线，请更新本机通达信行情')
    return max(available, key=lambda entry: entry[1])[0]


def period(now):
    day=expected_session(now)
    while any(is_session(day+timedelta(days=step)) for step in range(1,5-day.weekday())):
        day-=timedelta(days=day.weekday()+3)
        while not is_session(day):day-=timedelta(days=1)
    return day,day.strftime('%G-W%V')


def snapshot(path,week,day):
    with path.open(encoding='utf-8-sig',newline='') as stream:
        reader=csv.DictReader(stream)
        if not set(FIELDS)<=set(reader.fieldnames or []):raise ValueError('反馈表字段不全')
        rows=[row for row in reader if row['期号']==week]
    if not rows:return None
    if len(rows)!=1:raise ValueError('同一期存在多份反馈')
    row=rows[0]
    if row['确认状态']!='已确认':return None
    stamp=pd.Timestamp(row['截止日期']).date()
    if not day<=stamp<=datetime.now(TZ).date():raise ValueError('请使用本期收盘后核对的快照')
    cash=float(row['可用现金']);holdings={}
    if not math.isfinite(cash) or cash<0:raise ValueError('现金无效')
    items=row['全部持仓'].strip()
    if items!='空仓':
        for line in re.split(r'[;；\n]+',items):
            match=re.fullmatch(r'\s*((?:sh|sz)?\d{6})[ ,，]+(\d+)(?:[ ,，]+(\d+(?:\.\d+)?))?\s*',line)
            if not match:raise ValueError('持仓格式：sh600000 100 或 sh600000 100 10.50；空仓须明确填写')
            symbol,qty,cost=match.groups()
            if symbol[-6:] in holdings or int(qty)<=0:raise ValueError('持仓重复或数量无效')
            holdings[symbol[-6:]]=(symbol,int(qty),cost)
    return cash,holdings


def risk_name(name):
    if not isinstance(name, str):
        return True
    label = ''.join(unicodedata.normalize('NFKC', name).upper().split())
    return not label or 'ST' in label or '退' in label or '\ufffd' in label


def session_names(day):
    filename = f'{day:%Y%m%d}.zip'
    paths = [ARCH/'packages'/filename, ROOT/'var/desktop/source-downloads/packages'/filename]
    package = next((path for path in paths if path.is_file()), None)
    if package is None:
        raise ValueError(f'缺少 {day} 当日证券简称表，请更新通达信单日包')
    return read_names(package, day)


def eligible_weekly_candidates(scored, known_st=()):
    liquid = scored.loc[scored.turn >= np.log1p(3e6)]
    if liquid.empty or liquid.name.fillna('').eq('').mean() > .05:
        raise ValueError('同日证券简称覆盖不足，请复核风险状态')
    restricted = liquid.name.map(risk_name) | liquid.symbol.isin(known_st)
    eligible = liquid.loc[~restricted].sort_values(
        ['score', 'symbol'], ascending=[False, True], ignore_index=True
    )
    eligible['rank'] = np.arange(1, len(eligible) + 1)
    eligible.attrs['risk_excluded'] = int(restricted.sum())
    return eligible


def style_flags(board):
    """Describe the published scores against all eligible names on that same board."""
    ranks=board[['close','turn','mom20']].rank(pct=True)
    return ['、'.join(label for hit,label in ((price<=.25,'相对低价'),(amount<=.25,'低成交额'),
                (change<=.10,'近月弱势')) if hit) or '—'
            for price,amount,change in ranks.itertuples(index=False,name=None)]


BOARDS = {
    'sz30': '创业板（30xxxx）',
    'sh688': '科创板（688xxx，仅观察）',
    'sh60': '沪市主板（60xxxx）',
    'sz00': '深市主板（00xxxx）',
}


def board_rankings(features, coefficients, known_st=()):
    boards = {}
    for prefix in BOARDS:
        candidates = features.loc[features.symbol.str.startswith(prefix)].copy()
        if candidates.empty:
            boards[prefix] = candidates
            continue
        candidates = candidates.loc[candidates.turn >= np.log1p(3e6)]
        if candidates.empty:
            boards[prefix] = candidates
            continue
        candidates['score'] = 0.
        eligible = eligible_weekly_candidates(candidates, known_st)
        percentiles = eligible[FEATURES].rank(pct=True).to_numpy() - .5
        eligible['score'] = basis(percentiles) @ coefficients
        eligible = eligible.sort_values(['score', 'symbol'], ascending=[False, True], ignore_index=True)
        eligible['rank'] = np.arange(1, len(eligible) + 1)
        boards[prefix] = eligible
    return boards


def rank(day, warning_day=None):
    root=latest_quote_root((SOURCE, ARCH/'extract'))
    cal=data.read_day(root/'vipdoc/sh/lday/sh000300.day',100).loc[:str(day)].tail(150).index
    if cal[-1].date()!=day:raise ValueError(f'基准仅到 {cal[-1].date()}，未到 {day}')
    models=json.loads((ARCH/'models.json').read_text('utf8'))
    model=max((row for row in models if row['kind']=='stock' and row['method']=='expanding' and row['cut']<=str(day)),key=lambda row:row['cut'])
    if (day-pd.Timestamp(model['cut']).date()).days>94:raise ValueError('冻结系数已过期，需更新季度模型')
    universe=pd.read_csv(ARCH/'universe.csv');universe=universe[universe.kind=='stock']
    cache=SOURCE/'T0002/hq_cache/gbbq'
    actions=data.decrypt_gbbq(cache,ROOT/'var/research/references/gbbq_reader.py.reference')
    actions=actions[actions.category.isin([1,11,12]) & actions.date.between(int(cal[0].strftime('%Y%m%d')),int(day.strftime('%Y%m%d')))]
    events={key:grp for key,grp in actions.groupby(['market','code'])}
    current_names=session_names(day)
    warnings=first_observations(warning_day or day)
    rows=[];fresh=0
    stock_symbols = list(universe.symbol)
    observation_symbols = sorted(symbol for symbol in current_names if re.fullmatch(r'sh688\d{3}', symbol))
    for sym in dict.fromkeys(stock_symbols + observation_symbols):
        market=sym[:2];path=root/f'vipdoc/{market}/lday/{sym}.day'
        if not path.exists():continue
        raw=np.frombuffer(data.read_stable(path),dtype=data.DAY_DTYPE)
        dates=raw['date'];cut=dates.searchsorted(int(day.strftime('%Y%m%d')),side='right');raw=raw[max(0,cut-150):cut]
        if len(raw)<121 or raw['date'][-1]!=int(day.strftime('%Y%m%d')):continue
        fresh+=int(not sym.startswith('sh688'))
        sessions=cal.strftime('%Y%m%d').astype(int).to_numpy()
        loc=np.searchsorted(raw['date'],sessions);valid=(loc<len(raw))&(raw['date'][np.minimum(loc,len(raw)-1)]==sessions)
        def field(key,scale):
            arr=np.full(len(cal),np.nan);arr[valid]=raw[key][loc[valid]]/scale;return arr
        price=field('close',100);opening=field('open',100);amount=field('amount',1);high=field('high',100);low=field('low',100)
        if not np.isfinite(price[-1]) or price[-1]<=0 or amount[-1]<=0:continue
        prev=pd.Series(price).ffill().shift().to_numpy();ref=prev.copy();factor=np.ones(len(cal));bad=False
        group=events.get((int(market=='sh'),sym[2:]))
        if group is not None:
            for ev in group.itertuples():
                pos=sessions.searchsorted(ev.date)
                if ev.category!=1 or ev.rights or ev.bonus<0 or ev.cash<0:
                    if pos>=len(cal)-121:bad=True
                elif np.isfinite(prev[pos]):
                    ref[pos]=(prev[pos]-ev.cash/10)/(1+ev.bonus/10)
                    if ref[pos]<=0:bad=True;break
                    factor[pos]=prev[pos]/ref[pos]
        if bad:continue
        factor=np.cumprod(factor);adj=price*factor;ret=adj[1:]/adj[:-1]-1
        if np.any(np.abs(ret[-121:])>.25):continue
        feat=[adj[-1]/adj[-1-k]-1 for k in (5,20,60,120)]+[np.std(ret[-20:],ddof=1),adj[-1]/max(adj[-60:])-1 if np.isfinite(adj[-60:]).all() else np.nan,np.mean(amount[-5:])/np.mean(amount[-60:])-1,np.mean(opening[-10:]/ref[-10:]-1),np.mean(price[-10:]/opening[-10:]-1),np.log1p(np.mean(amount[-20:]))]
        if not np.isfinite(feat).all():continue
        tr=np.maximum(high-low,np.maximum(abs(high-ref),abs(low-ref)))*factor/factor[-1]
        atr=float(np.mean(tr[-14:]));longma=float(np.nanmean(adj[-120:])/factor[-1]);ma60=float(np.nanmean(adj[-60:])/factor[-1])
        rows.append([sym,current_names.get(sym,''),price[-1],atr,ma60,longma,*feat])
    frame=pd.DataFrame(rows,columns=['symbol','name','close','atr','ma60','ma120',*FEATURES])
    boards=board_rankings(frame,model['coef'],warnings)
    frame=frame.loc[~frame.symbol.str.startswith('sh688')].copy()
    if len(frame)<2500 or fresh<.8*len(universe):raise ValueError('全池覆盖不足，不发布排名')
    ranked=frame[FEATURES].rank(pct=True).to_numpy()-.5;frame['score']=basis(ranked)@model['coef']
    frame=eligible_weekly_candidates(frame,warnings)
    frame.attrs['session_names']=current_names
    frame.attrs['known_st']=warnings
    return frame,model['cut'],datetime.fromtimestamp(cache.stat().st_mtime,TZ).date(),boards


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--feedback',type=Path);args=parser.parse_args()
    day,week=period(datetime.now(TZ));folder=PACK/'每周'/week;folder.mkdir(parents=True,exist_ok=True)
    canonical=folder/'我的反馈.csv'
    if not canonical.exists():
        with canonical.open('x',encoding='utf-8-sig',newline='') as stream:
            writer=csv.writer(stream);writer.writerow(FIELDS);writer.writerow([week,str(day),'','','','待填写'])
    account=snapshot(args.feedback or canonical,week,day)
    if args.feedback and account is None:raise ValueError('导入文件中没有本期已确认记录；未覆盖本地反馈')
    if args.feedback:
        backup=folder/'反馈版本';backup.mkdir(exist_ok=True)
        with args.feedback.open(encoding='utf-8-sig',newline='') as stream:
            row=next(row for row in csv.DictReader(stream) if row['期号']==week)
        previous=canonical.read_bytes();(backup/(hashlib.sha256(previous).hexdigest()[:12]+'.csv')).write_bytes(previous)
        with canonical.open('w',encoding='utf-8-sig',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=FIELDS,extrasaction='ignore');writer.writeheader();writer.writerow(row)
    if account is not None:
        with canonical.open(encoding='utf-8-sig',newline='') as stream:
            confirmed=next(row for row in csv.DictReader(stream) if row['期号']==week)
        save_feedback(folder,{key:confirmed[key] for key in FIELDS},datetime.now(TZ))
    header=f'# Dayline 周报｜{week}\n\n行情截至 {day}；股票观察版 four-static / expanding；研究参考，不是下单指令。\n'
    pub=folder/'给Dot';pub.mkdir(exist_ok=True)
    warning_day=datetime.now(TZ).date()
    try: frame,cut,aux,boards=rank(day,warning_day)
    except (ValueError,OSError) as error:
        frame=pd.DataFrame();report=header+'\n**阻断：不发交易计划。** '+str(error)
    else:
        record_week(day,boards,cut,aux)
        selected=ordered_board_picks(day,boards)
        board_styles={prefix:style_flags(board) for prefix,board in boards.items()}
        version=save_signals(folder,day,frame,boards,cut,selected,datetime.now(TZ),board_styles)
        report=header+f'\n原策略投资池合格 {len(frame)} 只，模型截点 {cut}，权息文件更新日 {aux}。各板块在自己的合格股票中计算因子百分位，沿用同一组模型系数，分别取前十。科创板使用跨板块模型作研究观察。\n'
        report+=f"\n使用 {day} 证券简称及截至 {warning_day} 本机已收录的历次风险证据。曾观察到 ST 的股票自首次记录起永久排除。可投资全池因历史风险、当期风险或简称异常共剔除 {frame.attrs['risk_excluded']} 只。早期沪市记录有间隔。\n"
        if aux<day:report+='\n**观察版：权息资料落后于行情，须核实本周除权、停牌、ST及涨跌停状态；不开可执行订单。**\n'
        for prefix, title in BOARDS.items():
            board = boards[prefix]
            report+=f'\n## {title}｜合格 {len(board)} 只，列出 {min(10,len(board))} 只\n'
            report+='\n|板内排名|股票|收盘|20日 / 120日涨跌|周内下 / 上观察位|60 / 120日均线|同板风格提示|\n|---:|---|---:|---|---|---|---|\n'
            for row in board.assign(style=board_styles[prefix]).head(10).itertuples():
                report+=f'|{row.rank}|{row.symbol} {row.name}|{row.close:.2f}|{row.mom20:+.1%} / {row.mom120:+.1%}|{max(0,row.close-2*row.atr):.2f} / {row.close+2*row.atr:.2f}|{row.ma60:.2f} / {row.ma120:.2f}|{row.style}|\n'
        report+='\n风格提示按本周同板全部合格股票计算。相对低价、低成交额分别指收盘价、20日平均成交额位于后25%，近月弱势指20日涨幅位于后10%。一只股票可同时出现多个提示。\n'
        report+=f'\n机械四仓跟踪对照为 {"、".join(selected)}。每个席位目标 25%，资金、整手和成交约束可使实际持仓低于目标。本周快照 {version.stem}，{release_status(version,day)}。\n'
        report+='\n下/上位是收盘价 ± 2 × 14日平均真实波幅，供风险与止盈复核，不是预计跌幅、保证止损、目标价或盘中触发单。60/120日均线是趋势背景。实际策略以周末排名判断，下个交易日开盘条件执行。\n'
    if account is None:report+='\n账户反馈未确认。只发观察榜，不推定空仓、现金或买卖。\n'
    else:
        cash,holdings=account
        report+='\n## 已确认账户｜私密：分享本文件将包含账户信息\n'
        report+=f'可用现金 {cash:,.2f} 元；持仓 {len(holdings)} 只。以本周期末快照为准，不从计划反推成交。\n'
        for code,(symbol,qty,cost) in holdings.items():
            lookup=symbol if not symbol.isdigit() else ('sh' if code.startswith('6') else 'sz')+code
            names=frame.attrs.get('session_names',{})
            first_warning=frame.attrs.get('known_st',{}).get(lookup)
            if first_warning:
                report+=f'- {symbol} {qty} 股：已有 {first_warning} 的 ST 证据，列入持仓风险复核，禁止新增或加仓。\n'
                continue
            if lookup in names and risk_name(names[lookup]):
                report+=f'- {symbol} {qty} 股：风险警示、退市或简称异常，单列人工复核，排除新增候选。\n'
                continue
            selected=frame[frame.symbol.str.endswith(code)] if len(frame) else frame
            if len(selected)==1 and (symbol.isdigit() or symbol==selected.iloc[0].symbol):
                row=selected.iloc[0];action='保留' if row['rank']<=math.ceil(.3*len(frame))+1 else '退出复核'
                report+=f'- {symbol} {qty} 股：原策略全池第 {row["rank"]} 名，{action}；收盘 {row.close:.2f}。\n'
            else:report+=f'- {symbol} {qty} 股：不在当期合格池或数据不可核验，请人工复核，不自动卖出。\n'
        report+='\n候补范围为三个可投资板块，实际组合共用四个仓位。科创板只作观察。\n'
    target=pub/'本周策略单.md';tmp=target.with_suffix('.tmp');tmp.write_text(report,'utf8');tmp.replace(target)
    archive=folder/f'{week}-给Dot.zip'
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as bundle:
        bundle.write(target,target.name);bundle.write(PACK/'Dot交接.md','Dot交接.md')
    print(f'本期 {week}：{target}\n填写：{canonical}\n分享前检查账户隐私：{archive}')


if __name__=='__main__':main()
