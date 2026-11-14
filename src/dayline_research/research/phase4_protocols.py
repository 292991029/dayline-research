"""Protocol drafts for research that does not run or activate a model."""
from .experiments.contracts import digest, inside, lock, now, read, write


DRAFTS = {
    'event_increment': {
        'question': '公告进展及已核验数值在相同期点是否增加可用信息',
        'universe': '现有固定 H20 股票组，缺失事件记未知',
        'baseline': '现用 H20 快照与联合研究固定对照',
        'comparison': '同一横截面加入原始披露已核验事件，保留空缺与重叠事件',
        'label': '次日开盘进入、决策日后第21个市场交易日开盘退出，相对510300毛超额',
        'research_only': True,
    },
    'market_state': {
        'question': 'H20 的描述性结果是否随市场状态变化',
        'universe': '现有固定 H20 股票组',
        'baseline': '同一窗口未分层 H20 快照',
        'comparison': '按510300收盘相对MA60及MA60近20日方向分层',
        'label': '既有 H20，全部分层和空层记录',
        'research_only': True,
    },
    'universe_extension': {'question': '扩展证券池是否增加覆盖与可比样本',
                           'comparison': '新旧证券池分别报告，按交易状态及上市历史分层'},
    'horizon_extension': {'question': '其他期限是否提供独立增量',
                          'comparison': '同决策日冻结不同期限标签，各期限分别成熟'},
    'text_features': {'question': '经核验的文本特征是否包含额外信息',
                      'comparison': '只使用截止前已取得的文本，冻结词表、版本与缺失规则'},
}


def register(root):
    root = inside(root, 'research_extensions')
    written = {}
    with lock(root / 'catalog.lock'):
        for key, draft in DRAFTS.items():
            body = {'schema_version': 1, 'protocol_id': key + '_v1', 'state': 'draft',
                    'point_in_time': '实际采集、核验与冻结均须早于决策截止；此后数据用于兑现检验',
                    'observations': '沿用独立版本化输入；缺失、失败与去重规则按登记范围披露',
                    'evaluation': '样本覆盖、时期和组内结果、重叠标签与不确定性一并披露',
                    'freeze_before': '确定事件定义、期限、样本量、费用和停止条件后才启动研究',
                    **draft}
            path = inside(root, body['protocol_id'] + '.json')
            if path.is_file():
                saved = read(path)
                if saved['contract_hash'] != digest(body):
                    raise ValueError('协议草案内容已变，请登记新版本')
            else:
                write(path, {**body, 'contract_hash': digest(body), 'created_at': now()})
            written[key] = str(path)
    return written
