"""Review and layered-backup pages over existing desktop services."""

import html
import json
from pathlib import Path
import uuid
from datetime import date, datetime, timedelta, timezone
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QFormLayout,
    QLabel,
    QComboBox,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QTextBrowser,
    QSplitter,
    QFileDialog,
    QMessageBox,
    QDialog,
    QDialogButtonBox,
)
from dayline_research.desktop.reviews import ReviewService
from dayline_research.desktop.task_control import TaskCancelled
from dayline_research.desktop.research_backup import (
    create_bundle,
    inspect_bundle,
    restore_isolated,
    apply_desktop_preview,
    experiments,
)

STATUS = {"pending": "待复核", "deferred": "已暂缓", "resolved": "已核实"}


def local_time(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return value + "（未提供时区）"
        return parsed.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M 北京时间")
    except (ValueError, TypeError):
        return str(value)


class TaskPage(QWidget):
    task_title = '处理本地研究记录'

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.notice = QLabel()
        self.notice.setWordWrap(True)

    def execute(self, fn, done, exclusive=False):
        if self.host.busy or self.host.jobs:
            self.notice.setText("请等待当前后台任务结束后再操作。")
            return
        if exclusive:
            self.host.busy = True
            self.host.update_button.setEnabled(False)
        self.notice.setText(f"{self.task_title} · 执行中")

        def work(progress):
            try:
                return {"ok": True, "value": fn(progress)}
            except TaskCancelled:
                raise
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        def finish(result):
            if not result["ok"]:
                if hasattr(self, "refresh_status"):
                    self.refresh_status()
                self.notice.setText("未完成：" + result["error"])
                self.host.status_label.setText(self.notice.text())
                return
            self.notice.setText("已完成")
            done(result["value"])

        self.host.submit(work, finish, title=self.task_title, operation=exclusive)

    def text_dialog(self, title, text, markdown=False):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(850, 650)
        layout = QVBoxLayout(dialog)
        view = QTextBrowser()
        (view.setMarkdown if markdown else view.setPlainText)(text)
        layout.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()


class ReviewPage(TaskPage):
    task_title = '核对研究复盘'

    def __init__(self, host):
        super().__init__(host)
        self.service = ReviewService(host.project, host.store)
        self.events = []
        self.selected = None
        outer = QVBoxLayout(self)
        filters = QHBoxLayout()
        self.state = QComboBox()
        for label, value in [
            ("未解决", "unresolved"),
            ("待复核", "pending"),
            ("已暂缓", "deferred"),
            ("已核实", "resolved"),
            ("全部", "all"),
        ]:
            self.state.addItem(label, value)
        self.origin = QComboBox()
        self.origin.addItem("全部来源", "all")
        self.origin.addItem("桌面", "desktop")
        self.origin.addItem("实验审计", "experiment")
        self.query = QLineEdit()
        self.query.setPlaceholderText("证券代码")
        self.start = QLineEdit()
        self.start.setPlaceholderText("起日 YYYY-MM-DD")
        self.start.setMaximumWidth(160)
        self.end = QLineEdit()
        self.end.setPlaceholderText("止日 YYYY-MM-DD")
        self.end.setMaximumWidth(160)
        for item in [self.state, self.origin, self.query, self.start, self.end]:
            filters.addWidget(item)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh)
        filters.addWidget(refresh)
        outer.addLayout(filters)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["证券", "事件日", "状态", "来源", "首次发现"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self.show_selected)
        self.details = QTextBrowser()
        self.details.setOpenLinks(False)
        self.details.anchorClicked.connect(self.open_reference)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.table)
        split.addWidget(self.details)
        outer.addWidget(split, 1)
        form = QFormLayout()
        self.actor = QLineEdit("本机用户")
        self.evidence = QPlainTextEdit()
        self.evidence.setMaximumHeight(75)
        self.source = QLineEdit()
        self.source.setPlaceholderText("来源URL、文件名或可定位的核实记录")
        self.note = QPlainTextEdit()
        self.note.setMaximumHeight(65)
        for label, widget in [
            ("处理人说明", self.actor),
            ("核实依据", self.evidence),
            ("来源", self.source),
            ("补充说明 / 暂缓原因", self.note),
        ]:
            form.addRow(label, widget)
        outer.addLayout(form)
        actions = QHBoxLayout()
        for label, status in [
            ("保存说明", "note"),
            ("确认已核实", "resolved"),
            ("暂缓处理", "deferred"),
            ("重新待复核", "pending"),
        ]:
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, s=status: self.save(s))
            actions.addWidget(button)
        outer.addLayout(actions)
        outer.addWidget(self.notice)
        for combo in [self.state, self.origin]:
            combo.currentIndexChanged.connect(self.filter_rows)
        for field in [self.query, self.start, self.end]:
            field.textChanged.connect(self.filter_rows)
        self.notice.setText(
            "确认只记录核实决定，不会自动消除行情异常或改写报告。旧JSON依据保留为历史来源。"
        )

    def refresh(self):
        self.execute(lambda _: self.service.listing(), self.loaded)

    def loaded(self, result):
        self.events = result["events"]
        self.selected = None
        self.details.clear()
        self.filter_rows()
        self.notice.setText(f"未解决 {result['pending']} 项；实验与桌面来源合并。")

    def filter_rows(self, *args):
        for value in [self.start.text(), self.end.text()]:
            if value:
                try:
                    date.fromisoformat(value)
                except ValueError:
                    self.notice.setText("日期筛选请填写 YYYY-MM-DD")
                    return
        if self.start.text() and self.end.text() and self.start.text() > self.end.text():
            self.notice.setText("起日不能晚于止日")
            return
        visible = []
        for event in self.events:
            state = self.state.currentData()
            origin = self.origin.currentData()
            if state == "unresolved" and event["status"] == "resolved":
                continue
            if state not in {"all", "unresolved"} and state != event["status"]:
                continue
            if origin != "all" and origin not in event["sources"]:
                continue
            if self.query.text().strip() not in event["instrument"]:
                continue
            if self.start.text() and event["date"] < self.start.text():
                continue
            if self.end.text() and event["date"] > self.end.text():
                continue
            visible.append(event)
        self.table.setRowCount(len(visible))
        for row, event in enumerate(visible):
            observed = min(
                (x["observed_at"] for x in event["desktop_observations"]), default="历史审计未记录"
            )
            values = [
                event["instrument"],
                event["date"],
                STATUS[event["status"]],
                "/".join("桌面" if x == "desktop" else "实验" for x in event["sources"]),
                local_time(observed),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, event)
                self.table.setItem(row, col, item)
        self.selected = None

    def show_selected(self):
        row = self.table.currentRow()
        if row < 0 or not self.table.item(row, 0):
            return
        self.selected = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        event = self.selected
        detail = self.service.details(event)
        esc = lambda x: html.escape(str(x))
        parts = [
            f"<h3>{esc(event['instrument'])} / {esc(event['date'])} / {STATUS[event['status']]}</h3>",
            "<p>原因："
            + esc(
                "；".join(sorted({x["reason"] for x in event["desktop_observations"]}))
                or "历史审计标记，具体原因仍待核实"
            )
            + "</p>",
            "<p>已有账本中跨越事件的完成交易："
            + esc(json.dumps(event["completed_trades_spanning_event"], ensure_ascii=False))
            + "</p>",
            "<p>" + esc(detail["relation_note"]) + "</p>",
            "<h4>正在复核的输入版本</h4>",
        ]
        for obs in event["desktop_observations"]:
            parts.append(
                f"""<p><a href="snapshot:{obs["source_hash"]}">查看输入 {obs["source_hash"][:16]}</a> · {esc(local_time(obs["observed_at"]))}</p>"""
            )
        if event.get("experiment_hash"):
            parts.append("<p>实验审计版本：" + esc(event["experiment_hash"]) + "</p>")
        parts.append("<h4>同证券报告</h4>")
        for r in detail["reports"]:
            parts.append(
                f"""<p><a href="report:{r["id"]}">报告 #{r["id"]} / {esc(r["data_date"])} / {esc(r["version"])}</a></p>"""
            )
        parts.append("<h4>同证券方案</h4>")
        for r in detail["plans"]:
            parts.append(
                f"""<p><a href="plan:{r["id"]}">方案 #{r["id"]} / 报告 #{r["report_id"]}</a></p>"""
            )
        parts.append("<h4>处理历史（保留原文）</h4>")
        legacy = (
            event["last_review"]
            if event["review_origin"] == "legacy"
            else event["last_review"].get("legacy_review")
        )
        if legacy:
            parts.append(
                "<p><b>旧依据（原记录保留）：</b>"
                + esc(legacy.get("evidence", ""))
                + "；来源："
                + esc(legacy.get("source", "历史JSON文件"))
                + "</p>"
            )
        for record in event["review_history"]:
            parts.append(
                "<p><b>"
                + esc(local_time(record["created_at"]))
                + " · "
                + esc(record["actor"])
                + " · "
                + STATUS.get(record["status"], record["status"])
                + "</b><br>依据："
                + esc(record.get("evidence", ""))
                + "<br>来源："
                + esc(record.get("source", ""))
                + "<br>说明："
                + esc(record.get("note", ""))
                + "</p>"
            )
        self.details.setHtml("".join(parts))
        self.evidence.clear()
        self.source.clear()
        self.note.clear()

    def save(self, status):
        if not self.selected:
            self.notice.setText("请先选择事件")
            return
        event = self.selected
        args = (
            event,
            status,
            self.evidence.toPlainText(),
            self.source.text(),
            self.note.toPlainText(),
            self.actor.text(),
        )
        self.execute(lambda _: self.service.decide(*args), lambda _: self.refresh(), exclusive=True)

    def open_reference(self, url):
        if not self.selected:
            return
        kind, value = url.toString().split(":", 1)
        if kind == "report" and value.isdigit():
            report = self.host.store.report(self.selected["instrument"], int(value))
            if report:
                self.text_dialog("历史报告", report["markdown"], True)
        elif kind == "plan" and value.isdigit():
            plan = next(
                (
                    x
                    for x in self.host.store.plans(self.selected["instrument"])
                    if x["id"] == int(value)
                ),
                None,
            )
            if plan:
                self.text_dialog(
                    "冻结方案与时间依据", json.dumps(plan, ensure_ascii=False, indent=2)
                )
        elif kind == "snapshot" and value in {
            x["source_hash"] for x in self.selected["desktop_observations"]
        }:
            import zlib

            with self.host.store.connect() as c:
                row = c.execute("SELECT payload FROM snapshots WHERE hash=?", (value,)).fetchone()
            if row:
                text = zlib.decompress(row["payload"]).decode("utf8")
                self.text_dialog(
                    "原始输入快照",
                    text[:100000]
                    + ("\n（显示截断，完整记录保留在快照中）" if len(text) > 100000 else ""),
                )


class BackupPage(TaskPage):
    task_title = '处理研究备份'

    def __init__(self, host):
        super().__init__(host)
        self.archive = None
        self.preview = None
        outer = QVBoxLayout(self)
        row = QHBoxLayout()
        self.experiment = QComboBox()
        self.experiment.addItem("不附带实验，仅业务/影子记录", "")
        for name in experiments(host.project):
            self.experiment.addItem(name, name)
        if self.experiment.count() > 1:
            self.experiment.setCurrentIndex(1)
        row.addWidget(QLabel("指定实验"))
        row.addWidget(self.experiment, 1)
        create = QPushButton("备份研究数据")
        create.clicked.connect(self.create)
        row.addWidget(create)
        outer.addLayout(row)
        self.last = QLabel()
        self.last.setWordWrap(True)
        outer.addWidget(self.last)
        self.browser = QTextBrowser()
        outer.addWidget(self.browser, 1)
        row = QHBoxLayout()
        for label, fn in [
            ("预览备份清单", self.choose_archive),
            ("恢复到隔离目录", self.recover),
            ("打开隔离目录", self.open_preview),
            ("完整清单", self.full_manifest),
        ]:
            b = QPushButton(label)
            b.clicked.connect(fn)
            row.addWidget(b)
        self.apply_button = QPushButton("替换当前桌面记录")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.apply)
        row.addWidget(self.apply_button)
        outer.addLayout(row)
        outer.addWidget(self.notice)
        self.refresh_status()
        self.notice.setText(
            "先隔离恢复并验证；正式替换仅影响桌面记录且先备份现状。模型/影子/实验保留在隔离目录。备份含个人研究数据，请妥善保存；同盘快照不等于异盘保护。"
        )

    def refresh_status(self):
        value = self.host.store.setting("last_research_backup", {})
        self.last.setText(
            "最近研究备份："
            + (
                "尚无记录"
                if not value
                else ("成功" if value["status"] == "success" else "失败")
                + " · "
                + local_time(value.get("created_at", ""))
                + " · "
                + value.get("path", "")
                + " · "
                + value.get("error", "")
            )
        )

    def full_manifest(self):
        self.text_dialog(
            "备份完整清单",
            json.dumps(getattr(self, "manifest_view", {}), ensure_ascii=False, indent=2),
        )

    def show_manifest(self, value):
        self.manifest_view = value
        manifest = value.get("manifest", value)
        labels = {
            "desktop": "桌面业务记录",
            "shadow": "影子观察",
            "experiment": "冻结实验与面板",
            "review_context": "旧复核依据",
            "raw_input": "行情/研究输入",
            "historical_code": "历史代码",
            "report": "研究报告",
        }
        entries = manifest.get("entries", [])
        groups = {}
        for entry in entries:
            label = labels.get(entry["kind"], entry["kind"])
            groups[label] = groups.get(label, 0) + 1
        lines = [
            "# 研究备份 / 隔离恢复清单",
            f"创建时间：{local_time(manifest.get('created_at', '未知'))}",
            f"文件 {len(entries)} 个；总大小 {sum(x['bytes'] for x in entries) / 1024**2:.2f} MiB。",
            "",
        ]
        for label, count in groups.items():
            lines.append(f"- {label}：{count}个文件")
        count_names = {
            "watch": "关注",
            "reports": "报告",
            "trades": "持仓记账",
            "plans": "冻结方案",
            "outcomes": "成熟反馈",
            "predictions": "影子预测",
            "review_actions": "复核记录版本",
            "quality_events": "异常输入证据",
            "settings": "笔记/设置项",
            "snapshots": "输入快照",
            "plan_events": "方案触及记录",
            "position_notes": "持仓观察",
            "trade_audit": "记账审计",
        }
        for label, counts in value.get("counts", manifest.get("counts", {})).items():
            lines.append(
                "\n"
                + labels.get(label, label)
                + "："
                + "；".join(count_names.get(k, k) + " " + str(v) for k, v in counts.items())
            )
        lines.extend(["", "## 缺失与限制"])
        for item in manifest.get("missing", [])[:100]:
            lines.append(
                "- "
                + item.get("name", labels.get(item.get("layer", ""), item.get("layer", "")))
                + "："
                + item["reason"]
            )
        if not manifest.get("missing"):
            lines.append("当前清单未列缺失；重现能力仍取决于已声明范围及外部依赖。")
        if manifest.get("legacy"):
            lines.append("旧桌面包不含创建时的文件摘要；本次读取计算摘要并在隔离恢复时校验数据库。")
        if manifest.get("omitted"):
            lines.append(f"有 {len(manifest['omitted'])} 个非允许清单文件未复制，详见完整清单。")
        lines.append("同盘备份用于误改恢复；实验/模型恢复到隔离目录，不自动启用。")
        self.browser.setMarkdown("\n\n".join(lines))

    def create(self):
        dest, _ = QFileDialog.getSaveFileName(
            self,
            "备份研究数据",
            str(self.host.project / "var/backups" / f"research_{datetime.now():%Y%m%d_%H%M%S}.zip"),
            "ZIP (*.zip)",
        )
        if not dest:
            return
        self.archive = None
        self.preview = None
        self.apply_button.setEnabled(False)
        experiment = self.experiment.currentData()

        def done(value):
            self.archive = Path(value["path"])
            self.show_manifest(value["manifest"])
            self.refresh_status()
            self.notice.setText("备份完成。请查看missing/缺失项；不能据此默认历史研究可完整重现。")

        self.execute(
            lambda progress: create_bundle(
                self.host.project, self.host.store, Path(dest), experiment, progress=progress
            ),
            done,
            exclusive=True,
        )

    def choose_archive(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "预览研究备份（兼容旧桌面包）",
            str(self.host.project / "var/backups"),
            "ZIP (*.zip)",
        )
        if not path:
            return
        self.archive = None
        self.preview = None
        self.apply_button.setEnabled(False)

        def done(manifest):
            self.archive = Path(path)
            self.show_manifest(manifest)
            self.notice.setText("清单已读取；隔离恢复时将逐文件验证摘要和数据库完整性。")

        self.execute(lambda _: inspect_bundle(Path(path)), done)

    def recover(self):
        if not self.archive:
            self.notice.setText("请先预览备份清单")
            return
        parent = QFileDialog.getExistingDirectory(self, "选择隔离恢复的父目录（将新建子目录）")
        if not parent:
            return
        self.preview = None
        self.apply_button.setEnabled(False)
        destination = Path(parent) / (
            "Dayline恢复_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
        )

        def done(result):
            self.preview = destination
            self.apply_button.setEnabled(True)
            self.show_manifest(result)
            self.notice.setText("隔离恢复并校验完成：" + str(destination))

        self.execute(
            lambda progress: restore_isolated(self.archive, destination, progress),
            done,
            exclusive=True,
        )

    def open_preview(self):
        if self.preview:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.preview)))

    def apply(self):
        if not self.preview:
            return
        text = "仅替换当前桌面关注、持仓、笔记、方案和复核记录；当前桌面数据会先自动备份。影子模型及实验不会自动替换。继续？"
        if QMessageBox.question(self, "确认恢复范围", text) != QMessageBox.StandardButton.Yes:
            return
        self.execute(
            lambda _: apply_desktop_preview(self.preview, self.host.store),
            lambda result: self.applied(result),
            exclusive=True,
        )

    def applied(self, result):
        self.host.maintenance_restored()
        self.show_manifest(result)
        self.notice.setText("桌面记录已恢复；其他研究层仍在隔离目录。")
        self.refresh_status()
