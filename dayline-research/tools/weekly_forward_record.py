"""Record what was actually published and when it first became available."""
from hashlib import sha256
from datetime import datetime, time, timedelta
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from dayline_research.desktop.freshness import TZ, is_session


def next_open(day):
    session=day+timedelta(days=1)
    while not is_session(session):
        session+=timedelta(days=1)
    return datetime.combine(session,time(9,30),tzinfo=TZ)


def ordered_board_picks(day, boards):
    order = ['sz00','sh60','sz30']
    offset = (day.isocalendar().week-1) % len(order)
    order = order[offset:] + order[:offset]
    picks = [boards[board].symbol.iloc[rank]
             for rank in range(10) for board in order if rank < len(boards[board])]
    return picks[:4]


def record_version(directory, label, payload, timestamp):
    directory.mkdir(exist_ok=True, parents=True)
    digest = sha256(payload).hexdigest()
    name = f'{label}-{digest[:16]}'
    target = directory / (name+'.json')
    if target.exists():
        old = json.loads(target.read_text('utf8'))
        if old['sha256'] != digest:
            raise ValueError('周度快照摘要冲突')
        return target
    content = dict(first_saved=timestamp.isoformat(), sha256=digest, record=json.loads(payload))
    with NamedTemporaryFile(mode='w', encoding='utf8', dir=directory, delete=False) as out:
        json.dump(content,out,ensure_ascii=False,indent=2,allow_nan=False)
    temp = Path(out.name)
    try:
        if os.name == 'nt':
            temp.rename(target)
        else:
            target.hardlink_to(temp)
    except FileExistsError:
        pass
    finally:
        temp.unlink(missing_ok=True)
    return target


def encode(record):
    return json.dumps(record,sort_keys=True,ensure_ascii=False,allow_nan=False).encode('utf8')


def save_signals(folder, day, pool, boards, model_cut, selected, now, board_styles=None):
    def rows(frame):
        return [{'symbol':str(r.symbol),'rank':int(r.rank),'score':float(r.score),'close':float(r.close)}
                for r in frame.head(10).itertuples()]
    value = dict(signal=day.isoformat(),model_cut=str(model_cut),boards={b:rows(f) for b,f in boards.items()},
                 full_pool_top10=rows(pool),mechanical_four=selected,weight_per_slot=.25,
                 original_new_money_priority=list(pool.head(4).symbol),rule='板内名次优先，周号轮换板序；四仓各25%，35%再平衡带宽')
    if board_styles is not None:
        value['style_by_symbol']={str(sym):flags for b,frame in boards.items()
                                  for sym,flags in zip(frame.head(10).symbol,board_styles[b][:10])}
    return record_version(folder/'冻结记录','候选',encode(value),now)


def save_feedback(folder, feedback_row, now):
    return record_version(folder/'反馈版本','确认',encode(feedback_row),now)


def release_status(version, day):
    saved=datetime.fromisoformat(json.loads(version.read_text('utf8'))['first_saved'])
    try:
        opening=next_open(day)
    except ValueError:
        return '已留档，待核验后续交易日历后判定是否开盘前发布'
    return '已在下个交易日开盘前留档' if saved<opening else '开盘后补记，未来表现从下一次按时留档起跟踪'
