"""Desktop controls for the independent local research workflow."""
import json
from threading import Event

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton,
    QSplitter, QTabWidget, QVBoxLayout, QWidget)

from . import rules
from .core import MacroError
from .local_reports import local_time, report, source_lines
from .tracking import ACTIONS, JUDGMENTS, LIFECYCLE, PROFILE_FIELDS, Tracking, evidence_fact
from .ui import Form, fill, selected, table
from .worksheets import save_markdown


def line(value='', placeholder=''):
    field = QLineEdit(value)
    field.setPlaceholderText(placeholder)
    return field


def memo(value='', height=64):
    field = QPlainTextEdit(value)
    field.setFixedHeight(height)
    return field


def choice(options, value=None):
    field = QComboBox()
    field.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    field.setMinimumContentsLength(16)
    for key, label in options.items():
        field.addItem(label, key)
        field.setItemData(field.count() - 1, label, Qt.ItemDataRole.ToolTipRole)
    index = field.findData(value)
    if index >= 0:
        field.setCurrentIndex(index)
    return field


def form_values(fields):
    return {key: widget.currentData() if isinstance(widget, QComboBox)
            else widget.toPlainText() if isinstance(widget, QPlainTextEdit)
            else widget.text() for key, _, widget in fields}


def on_accept(dialog, operation, parent):
    while dialog.exec() == QDialog.DialogCode.Accepted:
        try:
            return operation()
        except (MacroError, OSError) as exc:
            parent.error(exc)
    return None


def select_many(parent, caption, entries, values):
    grid = QListWidget()
    grid.setMinimumHeight(260)
    for ident, name in entries:
        item = QListWidgetItem(name)
        item.setData(Qt.ItemDataRole.UserRole, ident)
        item.setCheckState(Qt.CheckState.Checked if ident in values else Qt.CheckState.Unchecked)
        grid.addItem(item)
    dialog = Form(caption, [('items', '', grid)], parent)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return [grid.item(i).data(Qt.ItemDataRole.UserRole) for i in range(grid.count())
            if grid.item(i).checkState() == Qt.CheckState.Checked]


def pick_button(parent, caption, entries, values=()):
    picked = list(values)
    button = QPushButton()
    def refresh():
        button.setText(f'{caption}（{len(picked)}）')
    def edit():
        chosen = select_many(parent, caption, entries, picked)
        if chosen is not None:
            picked[:] = chosen
            refresh()
    refresh()
    button.clicked.connect(edit)
    return button, picked


def slot_fields(default):
    return [
        ('metric', '指标名称', line(default.get('metric', ''))),
        ('definition', '指标口径定义', line(default.get('definition', ''))),
        ('currency', '币种', line(default.get('currency', ''), 'CNY 等，无币种可留空')),
        ('basis', '统计方式', choice(rules.BASES, default.get('basis'))),
        ('consolidation', '统计主体', choice(rules.CONSOLIDATION, default.get('consolidation'))),
        ('start', '期间开始', line(default.get('start', ''), 'YYYY-MM-DD')),
        ('end', '期间结束', line(default.get('end', ''), 'YYYY-MM-DD')),
    ]


def set_fields(fields, values):
    for key, _, widget in fields:
        if key not in values:
            continue
        if isinstance(widget, QComboBox):
            index = widget.findData(values[key])
            if index >= 0:
                widget.setCurrentIndex(index)
        else:
            widget.setText(values[key])


def describe_slot(slot):
    if not slot:
        return '尚未设置'
    return (f"{slot['metric']} · {slot['start']} 至 {slot['end']} · {slot['unit']} "
            f"· {rules.BASES[slot['basis']]} · {rules.CONSOLIDATION[slot['consolidation']]}")


class LocalCheckThread(QThread):
    done = Signal(str, str, str)

    def __init__(self, tracking, scope, parent):
        super().__init__(parent)
        self.tracking, self.scope = tracking, scope
        self.ident = None
        self.cancel_event = Event()

    def run(self):
        ident = ''
        try:
            ident, created = self.tracking.check(self.scope, self.cancel_event)
            message = '本地检查完成。' if created else '输入和到期状态未变，沿用上次检查。'
        except MacroError as exc:
            message = str(exc)
        except Exception as exc:
            message = f'本地检查失败（{type(exc).__name__}）。已保存的检查仍可查看。'
        self.done.emit(self.scope, ident, message)


class TrackingPanel(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.store = window.store
        self.tracking = Tracking(self.store)
        self.pages = QTabWidget()
        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        layout.addWidget(self.pages, 1)
        self.profile_grid, self.profile_detail = self.page(
            '证券档案', ['版本', '证券类型', '保存时间', '保存理由'],
            [('编辑档案', self.edit_profile), ('查看证据', self.profile_evidence)])
        self.hyp_grid, self.hyp_detail = self.page(
            '假设与条件', ['假设', '状态', '人工判断', '版本'],
            [('新建假设', lambda: self.edit_hypothesis(None)),
             ('修订选中', self.edit_selected), ('版本历史', self.hypothesis_history),
             ('查看证据', self.hypothesis_evidence)])
        self.review_grid, self.review_detail = self.page(
            '待复核', ['假设', '检查条件', '结果', '处理'],
            [('处理选中', self.review_selected), ('查看证据', self.review_evidence),
             ('查看假设', self.jump_to_hypothesis)])
        self.run_grid, self.run_detail = self.page(
            '本地简报', ['检查时间', '输入指纹', '比较基线'],
            [('取消检查', window.cancel_local),
             ('导出简报', self.export), ('查看证据', self.run_evidence)])
        self.pages.currentChanged.connect(self.refresh)

    @property
    def scope(self):
        return self.window.scope

    def page(self, title, headers, actions):
        page = QWidget()
        layout = QVBoxLayout(page)
        bar = QHBoxLayout()
        for caption, callback in actions:
            button = QPushButton(caption)
            button.clicked.connect(callback)
            bar.addWidget(button)
        bar.addStretch()
        layout.addLayout(bar)
        split = QSplitter(Qt.Orientation.Vertical)
        grid, detail = table(headers), QPlainTextEdit()
        grid.horizontalHeader().setStretchLastSection(False)
        grid.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        detail.setReadOnly(True)
        split.addWidget(grid)
        split.addWidget(detail)
        split.setSizes([160, 380])
        layout.addWidget(split, 1)
        self.pages.addTab(page, title)
        grid.itemSelectionChanged.connect(self.detail)
        return grid, detail

    def refresh(self):
        status, outstanding = self.tracking.overview(self.scope)
        self.summary.setText(f'{status} · 待复核 {outstanding}')
        self.profiles = self.tracking.profiles(self.scope)
        self.hypotheses = self.tracking.hypotheses(self.scope)
        self.reviews = self.tracking.reviews(self.scope)
        self.runs = self.tracking.runs(self.scope)
        fill(self.profile_grid, [(r['version'], [r['version'], '股票' if r['payload']['kind'] == 'stock' else 'ETF',
                                                 local_time(r['created_at']), r['payload']['reason']]) for r in self.profiles])
        fill(self.hyp_grid, [(r['id'], [r['payload']['title'], LIFECYCLE[r['payload']['lifecycle']],
                                        JUDGMENTS[r['payload']['judgment']], r['version']]) for r in self.hypotheses])
        fill(self.review_grid, [(r['id'], [r['payload']['title'], r['payload']['rule']['title'],
                                           rules.STATUSES[r['payload']['status']],
                                           ACTIONS.get(r['action'], '待处理' if r['active'] else '历史事项')])
                                for r in self.reviews])
        fill(self.run_grid, [(r['id'], [local_time(r['as_of']), r['fingerprint'][:12],
                                       r['previous_id'][:8] if r['previous_id'] else '首次检查']) for r in self.runs])
        self.detail()

    def select_run(self, ident):
        self.pages.setCurrentIndex(3)
        self.refresh()
        for index, row in enumerate(self.runs):
            if row['id'] == ident:
                self.run_grid.selectRow(index)
                break

    def row(self, grid, rows, key='id'):
        ident = selected(grid)
        return next((row for row in rows if row[key] == ident), None)

    def rendered_run(self):
        ident = selected(self.run_grid)
        key = self.scope, ident
        if getattr(self, '_rendered_key', None) == key:
            return self._rendered
        run = self.tracking.run_detail(self.scope, ident) if ident else None
        if not run:
            return None, ''
        previous = self.tracking.run_detail(self.scope, run['previous_id']) if run['previous_id'] else None
        self._rendered = run, report(run, previous)
        self._rendered_key = key
        return self._rendered

    def detail(self):
        index = self.pages.currentIndex()
        if index == 0:
            row = self.row(self.profile_grid, self.profiles, 'version')
            if row:
                p = row['payload']
                fields = PROFILE_FIELDS[p['kind']] | {'watch_reason': '关注理由', 'questions': '固定跟踪问题', 'reason': '保存理由'}
                value = f"档案 v{row['version']} · 历史只读\n\n" + '\n\n'.join(
                    f"{name}\n{p[key] or '未填写'}" for key, name in fields.items())
            else:
                value = '当前范围没有结构化证券档案。请选择已确认类型的证券后建档。'
            self.window._detail(self.profile_detail, value)
        elif index == 1:
            row = self.row(self.hyp_grid, self.hypotheses)
            value = self.hypothesis_text(row) if row else '尚无研究假设。'
            self.window._detail(self.hyp_detail, value)
        elif index == 2:
            row = self.row(self.review_grid, self.reviews)
            if row:
                p = row['payload']
                value = (f"{p['title']} · 假设 v{p['hypothesis_version']}\n{p['rule']['title']}\n"
                         f"{rules.STATUSES[p['status']]} · {p['detail']}\n检查记录 {row['run_id']}\n")
                if row['action']:
                    value += (f"\n{ACTIONS[row['action']]} · 假设 v{row['version']} · "
                              f"{local_time(row['reviewed_at'])}\n{row['note']}")
            else:
                value = '尚无复核事项。'
            self.window._detail(self.review_detail, value)
        else:
            _, value = self.rendered_run()
            self.window._detail(self.run_detail, value or '尚无本地简报。点击“本地检查”生成。')

    @staticmethod
    def hypothesis_text(row):
        p = row['payload']
        lines = [f"{p['title']} · v{row['version']} · {local_time(row['created_at'])}",
                 f"{LIFECYCLE[p['lifecycle']]} · 人工判断 {JUDGMENTS[p['judgment']]}",
                 '', p['thesis'], '', '人工意见', p['opinion'] or '未填写', '', '保存理由', p['reason'], '', '检查条件']
        for r in p['conditions']:
            lines.append(f"• {r['title']} · {rules.KINDS[r['kind']]}")
            if 'left' in r:
                right = describe_slot(r['right']) if 'right' in r else f"{r['threshold']} {r['left']['unit']}"
                lines.append(f"  {describe_slot(r['left'])} {rules.OPERATORS[r['op']][0]} {right}")
            elif 'date' in r:
                lines.append('  ' + r['date'])
            else:
                lines.append('  ' + r['question'])
        return '\n'.join(lines)

    def entries(self):
        return [(r['id'], json.loads(r['payload'])['title'] + ' · ' + r['scope'])
                for r in self.store.facts(self.store.scopes(self.scope))
                if r['status'] in {'confirmed', 'superseded', 'archived'}]

    def edit_profile(self):
        if not self.scope.startswith('security:'):
            self.window.error('请先在左侧选择股票或 ETF。')
            return
        scope = self.scope
        item = next((i for i in self.store.instruments() if i['id'] == scope[9:]), None)
        if not item or item['kind'] not in PROFILE_FIELDS:
            self.window.error('请先确认证券类型。')
            return
        versions = self.tracking.profiles(scope)
        row = versions[0] if versions else None
        p = row['payload'] if row else {}
        labels = {'watch_reason': '关注理由'} | PROFILE_FIELDS[item['kind']] | {'questions': '固定跟踪问题'}
        fields = [(k, name, memo(p.get(k, ''), 50)) for k, name in labels.items()]
        fields.append(('reason', '保存理由', line()))
        evidence_button, refs = pick_button(self.window, '选择已核验事实', self.entries(), p.get('evidence', []))
        dialog = Form('编辑证券档案', fields + [('evidence', '证据', evidence_button)], self.window)
        result = on_accept(dialog, lambda: self.tracking.save_profile(
            scope, form_values(fields) | {'evidence': refs}, row['version'] if row else 0), self.window)
        if result is not None:
            self.window.refresh()

    def manual_fact(self, document):
        fields = [('title', '标题', line(document['title'][:200])),
                  ('statement', '事实陈述', memo()),
                  ('quote', '原文摘录', memo(self.window.document_detail.textCursor().selectedText().replace('\u2029', '\n'))),
                  ('value', '数值', line('', '文字事实留空')),
                  ('unit', '原单位', line()),
                  ('effective_at', '生效时间', line('', '未知可留空，填写时须带时区'))]
        dialog = Form('从原文录入事实候选', fields, self.window)
        ident = on_accept(dialog, lambda: self.store.add_manual_fact(
            self.scope, document['id'], **form_values(fields)), self.window)
        if ident:
            self.window.refresh()
            self.window.tabs.setCurrentWidget(self.window.facts_page)
            for index, row in enumerate(self.window.fact_rows):
                if row['id'] == ident:
                    self.window.facts.selectRow(index)
                    break

    def record_observation(self, fact):
        p = json.loads(fact['payload'])
        if fact['status'] not in {'confirmed', 'superseded'} or not p['value']:
            self.window.error('请选择已经核验的数值事实。')
            return
        rows = [r for r in self.tracking.observations(fact['scope'])
                if r['scope'] == fact['scope'] and r['slot']['unit'] == p['unit']]
        template = choice({None: '手工填写口径'} | {r['id']: describe_slot(r['slot']) for r in rows})
        fields = slot_fields({})
        template.currentIndexChanged.connect(lambda: set_fields(fields, next(
            (r['slot'] for r in rows if r['id'] == template.currentData()), {})))
        reviewed = QCheckBox('已核对原文的期间、主体、统计方式、币种和单位')
        reason = line('', '更正时说明依据')
        replace = QPushButton('选择被替代的旧值（0）')
        replaces = []
        def choose_old():
            entries = [(r['id'], describe_slot(r['slot']) + ' · ' + r['value']) for r in rows]
            picked = select_many(self.window, '选择被更正的旧观测', entries, replaces)
            if picked is not None:
                replaces[:] = picked
                replace.setText(f'选择被替代的旧值（{len(replaces)}）')
                if replaces:
                    set_fields(fields, next(r['slot'] for r in rows if r['id'] == replaces[0]))
        replace.clicked.connect(choose_old)
        dialog = Form('核对数值口径', [('template', '沿用观测口径', template),
                      ('value', '已确认原值', QLabel(p['value'] + ' ' + p['unit']))] + fields +
                      [('replace', '更正', replace), ('reason', '备注或更正依据', reason),
                       ('reviewed', '', reviewed)], self.window)
        ident = on_accept(dialog, lambda: self.tracking.record_observation(
            fact['id'], form_values(fields), reviewed=reviewed.isChecked(),
            replaces=replaces, reason=reason.text()), self.window)
        if ident:
            self.window.status.setText('已保存数值口径，可运行本地检查。')
            self.window.refresh()

    def select_slot(self, existing):
        scope_options = {scope: scope for scope in self.store.scopes(self.scope)}
        existing = existing or {}
        scope_field = choice(scope_options, existing.get('scope', self.scope))
        observations = self.tracking.observations(self.scope, active=False)
        choices = {r['slot_key']: r['slot'] for r in observations}
        template = choice({None: '手工填写或沿用当前条件'} |
                          {key: f"{s['scope']} · {describe_slot(s)}" for key, s in choices.items()})
        fields = [('scope', '观测所属范围', scope_field),
                  ('unit', '原单位', line(existing.get('unit', '')))] + slot_fields(existing)
        template.currentIndexChanged.connect(lambda: set_fields(fields, choices.get(template.currentData(), {})))
        dialog = Form('选择观测口径和报告期', [('template', '已有观测', template)] + fields, self.window)
        return on_accept(dialog, lambda: rules.slot(form_values(fields)), self.window)

    def condition_dialog(self, existing=None):
        r = existing or {}
        kind = choice(rules.KINDS, r.get('kind', 'manual_review'))
        title = line(r.get('title', ''))
        lhs, rhs = QPushButton(), QPushButton()
        slots = {'left': r.get('left'), 'right': r.get('right')}
        def caption(widget, value):
            description = describe_slot(value)
            widget.setToolTip(description)
            widget.setText(description if len(description) <= 44 else description[:43] + '…')
        def edit_slot(key, widget):
            value = self.select_slot(slots[key])
            if value is not None:
                slots[key] = value
                caption(widget, value)
        for key, widget in [('left', lhs), ('right', rhs)]:
            caption(widget, slots[key])
            widget.clicked.connect(lambda checked=False, key=key, widget=widget: edit_slot(key, widget))
        op = choice({k: item[0] for k, item in rules.OPERATORS.items()}, r.get('op'))
        relation = choice({'year_over_year': '同比（左边为新期间）',
                           'previous_period': '相邻等长单期（左边为新期间）'}, r.get('relation'))
        threshold = line(r.get('threshold', ''))
        date = line(r.get('date', ''), 'YYYY-MM-DD，北京时间')
        question = memo(r.get('question', ''))
        extra = [('left', '左侧观测', lhs), ('op', '比较符', op), ('right', '右侧观测', rhs),
                 ('relation', '期间关系', relation), ('threshold', '同单位阈值', threshold),
                 ('date', '检查日期', date), ('question', '人工核对事项', question)]
        dialog = Form('编辑检查条件', [('title', '名称', title), ('kind', '类型', kind)] + extra, self.window)
        show = {'numeric_threshold': {'left', 'op', 'threshold'}, 'numeric_compare': {'left', 'op', 'right', 'relation'},
                'date_due': {'date'}, 'manual_review': {'question'}}
        def toggle():
            for key, _, widget in extra:
                dialog.layout().setRowVisible(widget, key in show[kind.currentData()])
        kind.currentIndexChanged.connect(toggle)
        toggle()
        def save():
            value = form_values([('title', '', title), ('kind', '', kind), ('op', '', op),
                                 ('relation', '', relation), ('threshold', '', threshold),
                                 ('date', '', date), ('question', '', question)]) | slots
            if kind.currentData().startswith('numeric') and (not slots['left'] or
               (kind.currentData() == 'numeric_compare' and not slots['right'])):
                raise MacroError('请设置需要比较的观测口径和期间。')
            return rules.condition(value) | ({'id': r['id']} if 'id' in r else {})
        return on_accept(dialog, save, self.window)

    def edit_selected(self):
        row = self.row(self.hyp_grid, self.hypotheses)
        if row:
            self.edit_hypothesis(row)

    def edit_hypothesis(self, row, *, item=None, action=None):
        scope = self.scope
        p = row['payload'] if row else {}
        version = row['version'] if row else 0
        ident = row['id'] if row else None
        fields = [('title', '标题', line(p.get('title', ''))),
                  ('thesis', '关注理由与假设', memo(p.get('thesis', ''))),
                  ('lifecycle', '跟踪状态', choice(LIFECYCLE, p.get('lifecycle'))),
                  ('judgment', '人工判断', choice(JUDGMENTS, p.get('judgment'))),
                  ('opinion', '人工研究意见', memo(p.get('opinion', ''))),
                  ('reason', '保存理由', line())]
        support, support_ids = pick_button(self.window, '选择支持证据', self.entries(), p.get('support', []))
        counter, counter_ids = pick_button(self.window, '选择反面证据', self.entries(), p.get('counter', []))
        conditions = list(p.get('conditions', []))
        editor = QWidget()
        layout = QVBoxLayout(editor)
        layout.setContentsMargins(0, 0, 0, 0)
        entries = QListWidget()
        entries.setFixedHeight(94)
        def redraw():
            entries.clear()
            entries.addItems([r['title'] + ' · ' + rules.KINDS[r['kind']] for r in conditions])
        def edit(new=False):
            index = entries.currentRow()
            if not new and index < 0:
                return
            value = self.condition_dialog(None if new else conditions[index])
            if value:
                if new:
                    conditions.append(value)
                    index = len(conditions) - 1
                else:
                    conditions[index] = value
                redraw()
                entries.setCurrentRow(index)
        def remove():
            index = entries.currentRow()
            if index >= 0:
                conditions.pop(index)
                redraw()
        layout.addWidget(entries)
        buttons = QHBoxLayout()
        for name, fn in [('添加', lambda: edit(True)), ('编辑', edit), ('移除', remove)]:
            button = QPushButton(name)
            button.clicked.connect(fn)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        redraw()
        dialog = Form('保存研究假设版本', fields + [('support', '', support), ('counter', '', counter),
                      ('conditions', '检查条件', editor)], self.window)
        def save():
            values = form_values(fields) | {'support': support_ids, 'counter': counter_ids, 'conditions': conditions}
            if item:
                self.tracking.resolve(scope, item['id'], action, values['reason'], expected=version, fields=values)
                return ident
            return self.tracking.save_hypothesis(scope, values, ident, version)
        result = on_accept(dialog, save, self.window)
        if result:
            self.window.refresh()
            for i, h in enumerate(self.hypotheses):
                if h['id'] == result:
                    self.hyp_grid.selectRow(i)
                    break

    def hypothesis_history(self):
        row = self.row(self.hyp_grid, self.hypotheses)
        if not row:
            return
        versions = self.tracking.versions(row['id'])
        dropdown = choice({i: 'v' + str(v['version']) + ' · ' + local_time(v['created_at'])
                           for i, v in enumerate(versions)})
        content = memo('', 380)
        content.setReadOnly(True)
        def redraw():
            content.setPlainText(self.hypothesis_text(versions[dropdown.currentData()]))
        dropdown.currentIndexChanged.connect(redraw)
        redraw()
        Form('假设版本历史', [('version', '版本', dropdown), ('record', '', content)], self.window).exec()

    def review_selected(self):
        item = self.row(self.review_grid, self.reviews)
        if not item or item['action'] or not item['active']:
            return
        row = next((h for h in self.hypotheses if h['id'] == item['hypothesis_id']), None)
        if not row:
            return
        actions = dict(ACTIONS)
        if item['payload']['rule']['kind'] != 'date_due':
            actions.pop('defer')
        action, note, date = choice(actions), memo(), line('', 'YYYY-MM-DD')
        dialog = Form('记录复核处理', [('action', '处理方式', action), ('note', '处理理由', note),
                      ('date', '新的检查日期', date)], self.window)
        def toggle():
            dialog.layout().setRowVisible(note, action.currentData() not in {'revise', 'adjust'})
            dialog.layout().setRowVisible(date, action.currentData() == 'defer')
        action.currentIndexChanged.connect(toggle)
        toggle()
        def save():
            key = action.currentData()
            if key in {'revise', 'adjust'}:
                return key
            self.tracking.resolve(self.scope, item['id'], key, note.toPlainText(), expected=row['version'],
                                  fields={'date': date.text()})
            return 'saved'
        value = on_accept(dialog, save, self.window)
        if value in {'revise', 'adjust'}:
            self.edit_hypothesis(row, item=item, action=value)
        elif value:
            self.window.refresh()

    def jump_to_hypothesis(self):
        row = self.row(self.review_grid, self.reviews)
        if row:
            self.pages.setCurrentIndex(1)
            for i, h in enumerate(self.hypotheses):
                if h['id'] == row['hypothesis_id']:
                    self.hyp_grid.selectRow(i)
                    break

    def show_evidence(self, refs, snapshot=None):
        if snapshot is None:
            with self.store.connect() as conn:
                facts = [evidence_fact(conn, ident) for ident in dict.fromkeys(refs)]
        else:
            by_id = {f['id']: f for f in snapshot['facts']}
            facts = [by_id[ident] for ident in dict.fromkeys(refs) if ident in by_id]
        choices = [(f['payload']['title'], source) for f in facts for source in f['sources']]
        if not choices:
            self.window.error('该项没有关联的原文证据。')
            return
        dropdown = choice({i: title + ' · ' + source['title'] for i, (title, source) in enumerate(choices)})
        content = memo('', 320)
        content.setReadOnly(True)
        def redraw():
            content.setPlainText('\n'.join(source_lines([choices[dropdown.currentData()][1]])))
        dropdown.currentIndexChanged.connect(redraw)
        redraw()
        link = QPushButton('在浏览器中打开原文')
        link.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(choices[dropdown.currentData()][1]['url'])))
        Form('核对证据', [('source', '来源', dropdown), ('body', '', content), ('link', '', link)], self.window).exec()

    def profile_evidence(self):
        row = self.row(self.profile_grid, self.profiles, 'version')
        if row:
            self.show_evidence(row['payload']['evidence'])

    def hypothesis_evidence(self):
        row = self.row(self.hyp_grid, self.hypotheses)
        if row:
            refs = row['payload']['support'] + row['payload']['counter']
            self.show_evidence(refs)

    def review_evidence(self):
        row = self.row(self.review_grid, self.reviews)
        if row:
            run = self.tracking.run_detail(self.scope, row['run_id'])
            self.show_evidence([item['fact_id'] for item in row['payload']['inputs']], run['snapshot'])

    def run_evidence(self):
        ident = selected(self.run_grid)
        run = self.tracking.run_detail(self.scope, ident) if ident else None
        if run:
            self.show_evidence([f['id'] for f in run['snapshot']['facts']], run['snapshot'])

    def export(self):
        run, value = self.rendered_run()
        if not run:
            return
        target, _ = QFileDialog.getSaveFileName(self.window, '导出本地简报', '本地检查简报.md', 'Markdown (*.md)')
        if target:
            from pathlib import Path
            try:
                save_markdown(Path(target), value)
            except OSError as exc:
                self.window.error(f'导出失败（{type(exc).__name__}）。')
