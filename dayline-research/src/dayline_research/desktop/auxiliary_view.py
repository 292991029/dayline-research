"""Saved auxiliary evidence, two explanatory charts and explicit missing states."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt, QRectF, QPointF
from PySide6.QtGui import QColor, QPainter, QPen, QFont
from PySide6.QtWidgets import (QWidget, QFrame, QLabel, QVBoxLayout, QHBoxLayout,
                              QScrollArea, QTextBrowser, QSizePolicy)

from dayline_research.desktop.themes import LIGHT
from dayline_research.research.technical_auxiliary import auxiliary_markdown


class EvidenceCard(QFrame):
    def __init__(self, title):
        super().__init__()
        self.setObjectName('metric')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        label = QLabel(title)
        label.setObjectName('muted')
        self.value = QLabel('等待分析')
        self.value.setWordWrap(True)
        self.value.setFont(QFont('Microsoft YaHei UI', 12, QFont.Weight.DemiBold))
        self.detail = QLabel('选择一份有效报告后显示。')
        self.detail.setObjectName('muted')
        self.detail.setWordWrap(True)
        for widget in (label, self.value, self.detail):
            layout.addWidget(widget)
        layout.addStretch()

    def set_content(self, value, detail):
        self.value.setText(value)
        self.detail.setText(detail)


class EvidenceChart(QWidget):
    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        self.colors = LIGHT
        self.data = None
        self.hit_points = []
        self.setMinimumSize(260, 280)
        self.setMouseTracking(True)
        self.setAccessibleName('估计筹码分布图' if kind == 'chip' else '逆时钟量价轨迹图')

    def set_data(self, data):
        self.data = data
        self.hit_points = []
        self.setToolTip('')
        self.update()

    def set_colors(self, colors):
        self.colors = colors
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(self.colors['surface']))
        self.hit_points = []
        if not self.data or self.data.get('status') != 'available':
            p.setPen(QColor(self.colors['muted']))
            reason = self.data.get('reason', '所选报告尚无辅助图表') if self.data else '所选报告尚无辅助图表'
            p.drawText(QRectF(self.rect()).adjusted(20, 20, -20, -20),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, reason)
        elif self.kind == 'clock':
            self.draw_clock(p)
        else:
            self.draw_chip(p)
        p.end()

    def axes(self, p, box):
        p.setPen(QPen(QColor(self.colors['border']), 1))
        p.drawRect(box)
        p.setPen(QPen(QColor(self.colors['grid']), 1))
        for i in (1, 2, 3):
            y = box.top()+box.height()*i/4
            p.drawLine(QPointF(box.left(), y), QPointF(box.right(), y))

    def draw_clock(self, p):
        points = self.data['points']
        if not points:
            return
        box = QRectF(66, 38, self.width()-86, self.height()-88)
        xs = [point['volume']/10000 for point in points]
        ys = [point['price'] for point in points]
        xpad = max((max(xs)-min(xs))*.12, max(xs)*.015, .001)
        ypad = max((max(ys)-min(ys))*.12, max(ys)*.003, .001)
        xmin, xmax, ymin, ymax = min(xs)-xpad, max(xs)+xpad, min(ys)-ypad, max(ys)+ypad
        self.axes(p, box)
        font = QFont(self.font()); font.setPointSize(9); p.setFont(font)
        p.setPen(QColor(self.colors['muted']))
        p.drawText(QRectF(4, 8, self.width()-8, 24), Qt.AlignmentFlag.AlignLeft, '纵轴：24日均价')
        for fraction in (0, .5, 1):
            y = box.bottom()-fraction*box.height()
            p.drawText(QRectF(0, y-9, 59, 20), Qt.AlignmentFlag.AlignRight,
                       f'{ymin+(ymax-ymin)*fraction:.3f}')
        p.drawText(QRectF(box.left(), box.bottom()+8, box.width(), 20), Qt.AlignmentFlag.AlignLeft, f'{xmin:.1f}')
        p.drawText(QRectF(box.left(), box.bottom()+8, box.width(), 20), Qt.AlignmentFlag.AlignRight, f'{xmax:.1f}')
        p.drawText(QRectF(0, self.height()-23, self.width(), 20), Qt.AlignmentFlag.AlignCenter, '横轴：24日均量（万股/份）')
        locations = [QPointF(box.left()+(x-xmin)/(xmax-xmin)*box.width(),
                            box.bottom()-(y-ymin)/(ymax-ymin)*box.height()) for x, y in zip(xs, ys)]
        for i, (point, location) in enumerate(zip(points, locations)):
            color = QColor(self.colors['up' if point['price_direction'] > 0 else 'down' if point['price_direction'] < 0 else 'accent'])
            if i:
                color.setAlpha(90+int(165*i/max(1, len(points)-1)))
                p.setPen(QPen(color, 1.7))
                p.drawLine(locations[i-1], location)
            p.setPen(Qt.PenStyle.NoPen); p.setBrush(color)
            radius = 4.5 if i == len(points)-1 else 2.2
            p.drawEllipse(location, radius, radius)
            self.hit_points.append((location, f"{point['date']}\n均价 {point['price']:.3f}\n均量 {point['volume']/10000:.2f}万股/份\n{point['label']}"))
        p.setPen(QColor(self.colors['text']))
        p.drawText(QRectF(box.left()+8, box.top()+4, box.width()-16, 20),
                   Qt.AlignmentFlag.AlignLeft, f"{points[0]['date']} → {points[-1]['date']}")

    def draw_chip(self, p):
        data = self.data
        rows = data['histogram']
        if not rows:
            return
        box = QRectF(66, 40, self.width()-86, self.height()-85)
        step = data['grid_step']
        ymin, ymax = rows[0]['price']-step, rows[-1]['price']+step
        span = max(ymax-ymin, step*2)
        self.axes(p, box)
        # Aggregate adjacent grid slots for display only. Statistics always use
        # the full distribution stored in the immutable report.
        count = max(1, int(box.height()/4))
        buckets = {}
        for row in rows:
            bucket = min(count-1, int((row['price']-ymin)/span*count))
            buckets[bucket] = buckets.get(bucket, 0.0)+row['proportion']
        peak = max(buckets.values())
        for bucket, proportion in buckets.items():
            price = ymin+(bucket+.5)/count*span
            y = box.bottom()-(bucket+1)/count*box.height()
            color = self.colors['up'] if price <= data['close'] else self.colors['down']
            p.fillRect(QRectF(box.left(), y, proportion/peak*box.width(), max(1, box.height()/count-1)), QColor(color))
            self.hit_points.append((QPointF(box.left()+proportion/peak*box.width()/2, y+2),
                                    f'价位约 {price:.3f}\n该显示档估计权重 {proportion:.2%}'))
        p.setFont(QFont(self.font().family(), 9))
        p.setPen(QColor(self.colors['muted']))
        for fraction in (0, .5, 1):
            y = box.bottom()-fraction*box.height()
            p.drawText(QRectF(0, y-9, 59, 20), Qt.AlignmentFlag.AlignRight, f'{ymin+span*fraction:.3f}')
        p.drawText(QRectF(0, 8, self.width(), 22), Qt.AlignmentFlag.AlignCenter, '价格分布 · 三角形 / 衰减1.0')
        close_y = box.bottom()-(data['close']-ymin)/span*box.height()
        if box.top() <= close_y <= box.bottom():
            p.setPen(QPen(QColor(self.colors['accent']), 1.5, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(box.left(), close_y), QPointF(box.right(), close_y))
            p.setPen(QColor(self.colors['text']))
            p.drawText(QRectF(box.left()+5, max(box.top(), close_y-22), box.width()-10, 20),
                       Qt.AlignmentFlag.AlignRight, f"现价 {data['close']:.3f}")
        p.setPen(QColor(self.colors['muted']))
        p.drawText(QRectF(0, self.height()-32, self.width(), 28), Qt.AlignmentFlag.AlignCenter,
                   '红：成本≤现价   绿：成本>现价\n横轴：显示档的估计权重')

    def mouseMoveEvent(self, event):
        if not self.hit_points:
            return
        cursor = event.position()
        distance, text = min(((math.hypot(point.x()-cursor.x(), point.y()-cursor.y()), text)
                              for point, text in self.hit_points), key=lambda item: item[0])
        self.setToolTip(text if distance < 28 else '')


class AuxiliaryView(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setAccessibleName('技术辅助：量价、筹码与动量')
        surface = QWidget(); surface.setObjectName('analysisSurface')
        self.setWidget(surface)
        layout = QVBoxLayout(surface)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        self.heading = QLabel('技术辅助 · 等待有效报告')
        self.heading.setFont(QFont('Microsoft YaHei UI', 15, QFont.Weight.DemiBold))
        self.heading.setWordWrap(True); layout.addWidget(self.heading)
        self.basis = QLabel('更新分析后显示量价轨迹、估计成本分布和动量证据。')
        self.basis.setObjectName('notice'); self.basis.setWordWrap(True); layout.addWidget(self.basis)
        cards = QHBoxLayout(); cards.setSpacing(10)
        self.cards = {}
        for key, title in [('clock', '量价状态 / 逆时钟'), ('chip', '成本结构 / 模型估算'), ('momentum', '动量 / MACD')]:
            card = EvidenceCard(title); self.cards[key] = card; cards.addWidget(card, 1)
        layout.addLayout(cards)
        charts = QHBoxLayout(); charts.setSpacing(12)
        self.clock_chart, self.chip_chart = EvidenceChart('clock'), EvidenceChart('chip')
        for title, chart in [('逆时钟轨迹 · 最近60个有效点', self.clock_chart), ('筹码分布 · 估计持仓成本', self.chip_chart)]:
            panel = QFrame(); panel.setObjectName('metric'); column = QVBoxLayout(panel)
            label = QLabel(title); label.setWordWrap(True); label.setObjectName('section')
            column.addWidget(label); column.addWidget(chart)
            charts.addWidget(panel, 1)
        layout.addLayout(charts)
        self.indicator_line = QLabel('MACD / RSI / KDJ / BOLL：等待分析')
        self.indicator_line.setWordWrap(True); self.indicator_line.setObjectName('card'); layout.addWidget(self.indicator_line)
        self.evidence_browser = QTextBrowser()
        self.evidence_browser.setOpenExternalLinks(False)
        self.evidence_browser.setMinimumHeight(330)
        layout.addWidget(self.evidence_browser, 1)
        self.set_payload(None)

    def set_colors(self, colors):
        self.clock_chart.set_colors(colors)
        self.chip_chart.set_colors(colors)

    def set_payload(self, payload):
        a = payload.get('auxiliary') if payload else None
        if not a:
            message = '旧版报告尚无辅助数据；点击“更新全部分析”另存新版本。' if payload else '尚无有效报告；添加关注后更新全部分析。'
            self.heading.setText('技术辅助 · 尚未生成')
            self.basis.setText(message)
            for card in self.cards.values():
                card.set_content('尚无辅助证据', message)
            self.clock_chart.set_data(None); self.chip_chart.set_data(None)
            self.indicator_line.setText('MACD / RSI / KDJ / BOLL：尚无数据')
            self.evidence_browser.setPlainText(message)
            return
        self.heading.setText(a['summary'])
        self.basis.setText(f"行情 {a['data_date']} · {a['version']}\n{a['role']}")
        clock, chip, indicators = a['clock'], a['chip'], a['indicators']
        if clock['status'] == 'available':
            self.cards['clock'].set_content(clock['latest']['label'],
                f"24日均值 · 持续{clock['state_sessions']}日\n均价 {clock['latest']['price']:.3f} / 均量 {clock['latest']['volume']/10000:.2f}万股/份")
        else:
            self.cards['clock'].set_content('量价不可用', clock['reason'])
        if chip['status'] == 'available':
            self.cards['chip'].set_content(chip['label'],
                f"成本中位数 {chip['median_cost']:.3f}\n估计获利比例 {chip['profit_ratio']:.1%} · {chip['sessions']}根日线")
        else:
            self.cards['chip'].set_content('筹码不可用', chip['reason'])
        if indicators['status'] == 'available':
            m, k, b = indicators['macd'], indicators['kdj'], indicators['boll']
            self.cards['momentum'].set_content(m['label'],
                f"DIF {m['dif']:.4f} / DEA {m['dea']:.4f}\n双倍柱 {m['histogram']:+.4f} · RSI14 {indicators['rsi']['value']:.1f}")
            self.indicator_line.setText(
                f"KDJ(9,3,3)   K {k['k']:.1f} / D {k['d']:.1f} / J {k['j']:.1f}     ·     RSI14 {indicators['rsi']['value']:.1f}（{indicators['rsi']['label']}）\n"
                f"BOLL(20,2)   下轨 {b['lower']:.3f} / 中轨 {b['middle']:.3f} / 上轨 {b['upper']:.3f}     ·     带宽 {b['bandwidth']:.1%}")
        else:
            self.cards['momentum'].set_content('动量不可用', indicators['reason'])
            self.indicator_line.setText(indicators['reason'])
        self.clock_chart.set_data(clock); self.chip_chart.set_data(chip)
        self.evidence_browser.setMarkdown(auxiliary_markdown(a))
