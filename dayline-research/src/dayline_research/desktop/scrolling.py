"""Explicit wheel handoff from chart controls to the containing page."""
from PySide6.QtCore import QPointF
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication,QComboBox,QScrollArea


def scroll_page(widget,event,*,outermost=False):
    # Ignoring a wheel event alone does not reliably retarget an active Qt
    # wheel stream. Forward it once to the page viewport with fresh coordinates.
    parent=widget.parentWidget()
    area=None
    while parent is not None:
        if isinstance(parent,QScrollArea):
            area=parent
            if not outermost:break
        parent=parent.parentWidget()
    if area is None:
        event.ignore()
        return
    viewport=area.viewport()
    forwarded=QWheelEvent(QPointF(viewport.mapFromGlobal(event.globalPosition().toPoint())),
        event.globalPosition(),event.pixelDelta(),event.angleDelta(),event.buttons(),
        event.modifiers(),event.phase(),event.inverted(),event.source(),event.pointingDevice())
    forwarded.setTimestamp(event.timestamp())
    QApplication.sendEvent(viewport,forwarded)
    event.setAccepted(forwarded.isAccepted())


class ChartRangeSelector(QComboBox):
    """Click/keyboard selects a range; wheel over the toolbar scrolls the page."""
    def wheelEvent(self,event):
        scroll_page(self,event)
