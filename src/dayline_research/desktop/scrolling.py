"""Explicit wheel handoff from chart controls to the containing page."""
from PySide6.QtCore import QPointF
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication,QComboBox,QScrollArea


def scroll_page(widget,event):
    # Ignoring a wheel event alone does not reliably retarget an active Qt
    # wheel stream. Forward it once to the page viewport with fresh coordinates.
    parent=widget.parentWidget()
    while parent is not None and not isinstance(parent,QScrollArea):
        parent=parent.parentWidget()
    if parent is None:
        event.ignore()
        return
    viewport=parent.viewport()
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
