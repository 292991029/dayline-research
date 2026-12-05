"""Interactive saved-report chart; no data fetching or recalculation on gestures."""
from PySide6.QtCore import Qt,QRectF,QPointF,Signal
from PySide6.QtGui import QColor,QPainter,QPen,QFont
from PySide6.QtWidgets import QWidget,QApplication
from dayline_research.desktop.themes import LIGHT
from dayline_research.desktop.scrolling import scroll_page

class CandleChart(QWidget):
    rangeChanged=Signal(int)
    def __init__(self, *, scroll_workbench=False):
        super().__init__()
        self.scroll_workbench=scroll_workbench
        self.setMinimumSize(420,410)
        self.view_count=120
        self.view_end=None
        self.drag_start=None
        self.colors=LIGHT
        self.rows=[]
        self.levels={}
        self.cost=None
        self.hover_index=None
        self.show_references=False
        self.setMouseTracking(True)
        self.setObjectName('chart')

    def set_data(self,rows,levels,cost=None):
        self.rows,self.levels,self.cost=rows,levels,cost
        self.view_end=None
        self.hover_index=None
        self.update()

    def set_colors(self,colors):
        self.colors=colors
        self.update()

    def set_references(self,visible):
        self.show_references=visible
        self.update()

    def visible_rows(self):
        end=len(self.rows) if self.view_end is None else self.view_end
        return self.rows[max(0,end-self.view_count):end]

    def set_range(self,count):
        self.view_count=max(20,int(count))
        self.view_end=None
        self.hover_index=None
        self.rangeChanged.emit(self.view_count)
        self.update()

    def wheelEvent(self,event):
        if self.scroll_workbench and not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            scroll_page(self,event,outermost=True)
            return
        # Qt can keep delivering an active wheel stream to its original target.
        # Use the current global position and visible region, not focus or the
        # original receiver, so leaving the chart restores page scrolling.
        point=self.mapFromGlobal(event.globalPosition().toPoint())
        steps=event.angleDelta().y()
        if not self.rows or not self.visibleRegion().contains(point) or not steps:
            scroll_page(self,event)
            return
        self.view_count=max(20,min(len(self.rows),round(self.view_count*(.8 if steps>0 else 1.25))))
        if self.view_end is not None:self.view_end=max(self.view_end,min(self.view_count,len(self.rows)))
        self.hover_index=None
        self.rangeChanged.emit(self.view_count)
        self.update()
        event.accept()

    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton and self.rows and hasattr(self,'plot_area') and self.plot_area.contains(event.position()):
            self.drag_start=(event.position().x(),len(self.rows) if self.view_end is None else self.view_end)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseReleaseEvent(self,event):
        self.drag_start=None
        self.unsetCursor()

    def mouseDoubleClickEvent(self,event):
        self.set_range(120)

    def paintEvent(self,event):
        rows=self.visible_rows()
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(),QColor(self.colors['surface']))
        p.setFont(QFont(QApplication.font().family(),9))
        if not rows:
            p.setPen(QColor(self.colors['muted']))
            p.drawText(self.rect(),Qt.AlignmentFlag.AlignCenter,'暂无日线图表\n添加关注证券，更新分析后查看真实行情')
            return
        area=QRectF(12,45,max(20,self.width()-142),max(20,self.height()-174))
        values=[r[k] for r in rows for k in ('low','high','ma20','ma60') if r.get(k) is not None]
        low,high=min(values),max(values)
        spread=max(high-low,high*.01)
        low-=spread*.07
        high+=spread*.07
        self.plot_area=area
        self.low,self.high=low,high
        y=lambda v:area.bottom()-(v-low)/(high-low)*area.height()
        step=area.width()/len(rows)
        # A fixed OHLC row replaces popups covering the candles.
        row=rows[self.hover_index if self.hover_index is not None else -1]
        p.setPen(QColor(self.colors['text']))
        p.drawText(QPointF(12,23),f"{row['date']}   开 {row['open']:.3f}   高 {row['high']:.3f}   低 {row['low']:.3f}   收 {row['close']:.3f}")
        for j in range(5):
            v=low+(high-low)*j/4
            p.setPen(QPen(QColor(self.colors['grid']),1))
            p.drawLine(QPointF(area.left(),y(v)),QPointF(area.right(),y(v)))
            p.setPen(QColor(self.colors['muted']))
            p.drawText(QRectF(area.right()+8,y(v)-9,112,20),Qt.AlignmentFlag.AlignLeft,f'{v:.3f}')
        for j in range(5):
            x=area.left()+area.width()*j/4
            p.setPen(QPen(QColor(self.colors['grid']),1,Qt.PenStyle.DotLine))
            p.drawLine(QPointF(x,area.top()),QPointF(x,area.bottom()))
        p.save()
        p.setClipRect(area.adjusted(-1,-1,1,1))
        for i,r in enumerate(rows):
            x=area.left()+(i+.5)*step
            color=QColor(self.colors['up'] if r['close']>=r['open'] else self.colors['down'])
            p.setPen(QPen(color,1.2))
            p.drawLine(QPointF(x,y(r['high'])),QPointF(x,y(r['low'])))
            p.fillRect(QRectF(x-step*.33,min(y(r['open']),y(r['close'])),max(1,step*.66),max(1.5,abs(y(r['open'])-y(r['close'])))),color)
        for name,color in [('ma20',self.colors['ma20']),('ma60',self.colors['ma60'])]:
            p.setPen(QPen(QColor(color),1.25))
            previous=None
            for i,r in enumerate(rows):
                if r.get(name) is not None:
                    point=QPointF(area.left()+(i+.5)*step,y(r[name]))
                    if previous is not None:p.drawLine(previous,point)
                    previous=point
                else:previous=None
        if self.hover_index is not None:
            x=area.left()+(self.hover_index+.5)*step
            p.setPen(QPen(QColor(self.colors['crosshair']),1,Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x,area.top()),QPointF(x,area.bottom()))
        reference=[]
        if self.show_references:
            reference=[('支撑',self.levels.get('support'),self.colors['support']),('压力',self.levels.get('resistance'),self.colors['resistance']),
                       ('止损',self.levels.get('stop'),self.colors['stop']),('止盈',self.levels.get('target'),self.colors['target']),('均价',self.cost,self.colors['cost'])]
        latest=rows[-1]
        last_color=self.colors['up'] if latest['close']>=latest['open'] else self.colors['down']
        reference.append(('收盘' if latest['date']==self.rows[-1]['date'] else '区间末',latest['close'],last_color))
        tags=[]
        for label,value,color in reference:
            if value is None or not low<=value<=high:continue
            p.setPen(QPen(QColor(color),.8,Qt.PenStyle.DashLine))
            p.drawLine(QPointF(area.left(),y(value)),QPointF(area.right(),y(value)))
            tags.append([y(value),label,value,color])
        p.restore()
        # Place reference labels in a separate gutter, never on top of candles.
        tags.sort(key=lambda tag:tag[0])
        centers=[]
        for tag in tags:centers.append(max(area.top()+11,tag[0],centers[-1]+24 if centers else area.top()+11))
        if centers and centers[-1]>area.bottom()-11:
            centers[-1]=area.bottom()-11
            for i in range(len(centers)-2,-1,-1):centers[i]=min(centers[i],centers[i+1]-24)
        for tag,center in zip(tags,centers):
            original,label,value,color=tag
            p.setPen(QPen(QColor(color),.8))
            p.drawLine(QPointF(area.right(),original),QPointF(area.right()+7,center))
            rect=QRectF(area.right()+7,center-10,120,21)
            p.fillRect(rect,QColor(color if label in ('收盘','区间末') else self.colors['raised']))
            p.setPen(QColor(self.colors['marker_text'] if label in ('收盘','区间末') else color))
            p.drawText(rect,Qt.AlignmentFlag.AlignCenter,f'{label} {value:.3f}')
        volume_area=QRectF(area.left(),area.bottom()+25,area.width(),55)
        volumes=[r.get('volume') for r in rows]
        p.setPen(QColor(self.colors['muted']))
        if all(v is not None for v in volumes):
            vmax=max(max(volumes),1)
            for i,(r,v) in enumerate(zip(rows,volumes)):
                color=self.colors['up' if r['close']>=r['open'] else 'down']
                p.fillRect(QRectF(area.left()+(i+.17)*step,volume_area.bottom()-55*v/vmax,max(1,step*.66),55*v/vmax),QColor(color))
            p.drawText(QPointF(12,volume_area.top()+11),'成交量（源文件单位）')
        else:
            p.drawText(QPointF(12,volume_area.top()+24),'旧报告未保存成交量；新行情分析后可见')
        p.setPen(QColor(self.colors['muted']))
        p.drawText(QPointF(area.left(),volume_area.bottom()+21),rows[0]['date'])
        p.drawText(QPointF(max(area.left(),area.right()-80),volume_area.bottom()+21),rows[-1]['date'])
        for x,text,color in [(12,'━ MA20',self.colors['ma20']),(102,'━ MA60',self.colors['ma60']),(192,'● 红涨',self.colors['up']),(266,'● 绿跌',self.colors['down'])]:
            p.setPen(QColor(color))
            p.drawText(QPointF(x,self.height()-7),text)
        p.setPen(QColor(self.colors['muted']))
        p.drawText(QPointF(345,self.height()-7),'按报告日价格坐标归一')

    def mouseMoveEvent(self,event):
        rows=self.visible_rows()
        if self.drag_start is not None:
            origin,old_end=self.drag_start
            delta=round((event.position().x()-origin)/max(1,self.plot_area.width())*min(self.view_count,len(self.rows)))
            self.view_end=max(min(self.view_count,len(self.rows)),min(len(self.rows),old_end-delta))
            self.hover_index=None
            self.update()
            return
        if not rows or not hasattr(self,'plot_area'):return
        point=event.position()
        if self.plot_area.contains(point):
            ratio=(point.x()-self.plot_area.left())/self.plot_area.width()
            self.hover_index=max(0,min(len(rows)-1,int(ratio*len(rows))))
        else:self.hover_index=None
        self.update()

    def leaveEvent(self,event):
        self.hover_index=None
        self.update()
        super().leaveEvent(event)
