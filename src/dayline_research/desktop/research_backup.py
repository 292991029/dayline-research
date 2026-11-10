"""Allowlisted research backups, per-database snapshots and isolated validated recovery."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import tempfile
import uuid
import zipfile
from dayline_research.research.task_lock import research_lock

ARTIFACTS = {
    "calendar.csv",
    "code_fingerprints.json",
    "corporate_actions.csv.gz",
    "data_quality.json",
    "final_models.json",
    "manifest.json",
    "panel_10.csv.gz",
    "panel_20.csv.gz",
    "panel_30.csv.gz",
    "selection.json",
    "test_results.json",
    "universe.json",
    "validation_candidates.json",
    "validation_models.json",
    "validation_probability_metrics.json",
    "verification.json",
    "validation_status.json",
    "stock_ml_ledger.json",
    "stock_ml_cost_stress_ledger.json",
    "stock_passive20_ledger.json",
    "stock_trend20_ledger.json",
    "etf_ml_ledger.json",
    "etf_ml_cost_stress_ledger.json",
    "etf_passive20_ledger.json",
    "etf_trend20_ledger.json",
    "stock_test_predictions.csv.gz",
    "etf_test_predictions.csv.gz",
}
MAX_TOTAL = 10 * 1024**3


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_path(name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name or "\x00" in name:
        raise ValueError("备份路径非法")
    p = PurePosixPath(name)
    if (
        p.is_absolute()
        or p.as_posix() != name
        or any(x in {".", ".."} or x.endswith((" ", ".")) for x in p.parts)
    ):
        raise ValueError("备份路径越界")
    if any(re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", x) for x in p.parts):
        raise ValueError("备份路径包含保留设备名")
    return p


def allowed(name):
    parts = safe_path(name).parts
    if name == "alpha/registry.json":
        return True
    if len(parts) == 3 and parts[:2] == ("alpha", "observations"):
        return bool(re.fullmatch(r"[a-f0-9]{64}\.json", parts[2]))
    if (
        len(parts) >= 4
        and parts[:2] == ("alpha", "releases")
        and re.fullmatch(r"alpha_h20_[a-z0-9_]+", parts[2])
    ):
        return (
            len(parts) == 4
            and parts[3]
            in {
                "model.json",
                "groups.json",
                "release.json",
                "manifest.json",
                "research_report.md",
                "ic_metrics.csv",
                "portfolio_metrics.csv",
                "historical_gates.json",
            }
        ) or (
            len(parts) == 5
            and parts[3] == "charts"
            and parts[4] in {"six_fold_results.png", "annual_nav.png"}
        )
    if name in {
        "desktop/research.sqlite3",
        "shadow/observations.sqlite3",
        "context/data_quality_reviews.json",
        "reports/策略审阅.md",
        "reports/研究首页.html",
    }:
        return True
    if len(parts) >= 3 and parts[0] == "experiments" and re.fullmatch("[A-Za-z0-9_-]+", parts[1]):
        return (len(parts) == 3 and parts[2] in ARTIFACTS) or (
            len(parts) == 4
            and parts[2] == "bars"
            and bool(re.fullmatch(r"(sh|sz)\.[0-9]{6}\.csv\.gz", parts[3]))
        )
    if len(parts) == 3 and parts[0] == "inputs" and re.fullmatch("[a-f0-9]{64}", parts[1]):
        return bool(
            re.fullmatch(
                r"(sh|sz)[0-9]{6}\.day|gbbq|gbbq_reader\.py\.reference|experiment_v1\.toml",
                parts[2],
            )
        )
    if len(parts) == 3 and parts[0] == "code" and re.fullmatch("[a-f0-9]{64}", parts[1]):
        return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\.py", parts[2]))
    if (
        len(parts) == 3
        and parts[0] == "reports"
        and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", parts[1])
    ):
        return parts[2] in {"observations.json", "observations.md"}
    return False


def database_check(path, kind):
    c = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if (
            c.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or c.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise ValueError("备份数据库完整性检查失败")
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = (
            {
                "watch",
                "reports",
                "trades",
                "snapshots",
                "settings",
                "plans",
                "outcomes",
                "plan_events",
                "trade_audit",
                "position_notes",
            }
            if kind == "desktop"
            else {"predictions", "outcomes"}
        )
        if not required <= tables:
            raise ValueError("备份数据库不是所选数据类型")
        selected = required | ({"review_actions", "quality_events"} & tables)
        return {
            t: c.execute('SELECT count(*) FROM "' + t + '"').fetchone()[0] for t in sorted(selected)
        }
    finally:
        c.close()


def database_snapshot(source, target, kind):
    source = Path(source)
    if source.is_symlink():
        raise ValueError("不能备份链接数据库")
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    dest = sqlite3.connect(target)
    try:
        src.backup(dest)
    finally:
        dest.close()
        src.close()
    return database_check(target, kind)


@contextmanager
def desktop_lock(store):
    from PySide6.QtCore import QLockFile

    lock = QLockFile(str(store.root / "batch.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise ValueError("桌面加工正在运行，请完成后再备份或处理复核")
    try:
        yield
    finally:
        lock.unlock()


def experiments(project):
    folder = Path(project) / "var/research"
    if not folder.exists():
        return []
    return sorted(
        p.name
        for p in folder.iterdir()
        if p.is_dir()
        and not p.is_symlink()
        and re.fullmatch("[A-Za-z0-9_-]+", p.name)
        and (p / "selection.json").is_file()
    )


def create_bundle(
    project, store, destination, experiment="longonly_v1", source_root=None, progress=lambda x: None
):
    try:
        return _create_bundle(project, store, destination, experiment, source_root, progress)
    except Exception as exc:
        store.set_setting(
            "last_research_backup",
            {
                "status": "failed",
                "path": str(destination),
                "error": str(exc),
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        raise


def _create_bundle(
    project, store, destination, experiment="longonly_v1", source_root=None, progress=lambda x: None
):
    project = Path(project).resolve()
    destination = Path(destination).resolve()
    if destination.suffix.lower() != ".zip":
        raise ValueError("备份文件必须使用.zip扩展名")
    if experiment and not re.fullmatch("[A-Za-z0-9_-]+", experiment):
        raise ValueError("实验ID非法")
    if destination.is_relative_to(project / "var/research"):
        raise ValueError("备份文件不能写入研究源目录")
    if source_root is None:
        from dayline_research.desktop.paths import market_paths

        source_root = market_paths(project)[0]
    source_root = Path(source_root).resolve()
    if destination.is_relative_to(source_root):
        raise ValueError("行情源目录只读，不能保存备份")
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with (
            research_lock(project, "backup"),
            desktop_lock(store),
            tempfile.TemporaryDirectory(dir=destination.parent) as tmp,
        ):
            stage = Path(tmp)
            entries = []
            stable = []
            missing = []
            omitted = []
            counts = {}

            def add(source, relative, kind, expected=None):
                if not allowed(relative):
                    raise ValueError("文件不在备份允许范围：" + relative)
                if source.is_symlink() or not (
                    source.resolve().is_relative_to(project)
                    or source.resolve().is_relative_to(source_root)
                ):
                    raise ValueError("拒绝备份越界文件或链接")
                if sum(e["bytes"] for e in entries) + source.stat().st_size > MAX_TOTAL:
                    raise ValueError("备份超过10GB限制")
                target = stage / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                before = (source.stat().st_size, source.stat().st_mtime_ns)
                shutil.copyfile(source, target)
                sha = digest(target)
                if expected and sha != expected:
                    raise ValueError("冻结输入在复制前发生变化")
                if before != (source.stat().st_size, source.stat().st_mtime_ns) or sha != digest(
                    source
                ):
                    raise ValueError("备份期间源文件发生变化：" + source.name)
                entries.append(
                    dict(path=relative, bytes=target.stat().st_size, sha256=sha, kind=kind)
                )
                stable.append((source, before, sha))
                return target

            progress("创建桌面数据库一致性快照")
            counts["desktop"] = database_snapshot(
                store.path, stage / "desktop/research.sqlite3", "desktop"
            )
            db = stage / "desktop/research.sqlite3"
            entries.append(
                dict(
                    path="desktop/research.sqlite3",
                    bytes=db.stat().st_size,
                    sha256=digest(db),
                    kind="desktop",
                )
            )
            shadow = project / "var/research/observations.sqlite3"
            if shadow.exists():
                if not shadow.resolve().is_relative_to(project):
                    raise ValueError("影子数据库路径越界")
                progress("创建影子观察快照")
                target = stage / "shadow/observations.sqlite3"
                counts["shadow"] = database_snapshot(shadow, target, "shadow")
                entries.append(
                    dict(
                        path="shadow/observations.sqlite3",
                        bytes=target.stat().st_size,
                        sha256=digest(target),
                        kind="shadow",
                    )
                )
            else:
                missing.append({"layer": "shadow", "reason": "未发现影子观察数据库"})
            context = project / "docs/data_quality_reviews.json"
            alpha = project / "var/research/alpha_formal"
            if alpha.exists():
                progress("复制正式模型版本与采用历史")
                for source in sorted(alpha.rglob("*")):
                    if source.is_file():
                        relative = "alpha/" + source.relative_to(alpha).as_posix()
                        if allowed(relative):
                            add(source, relative, "alpha_model")
                for source in sorted((store.root / "alpha_observations").glob("*.json")):
                    add(source, "alpha/observations/" + source.name, "alpha_observation")
            if context.is_file():
                add(context, "context/data_quality_reviews.json", "review_context")
            exp = project / "var/research" / experiment if experiment else None
            if exp and exp.exists():
                if exp.is_symlink() or not exp.resolve().is_relative_to(project / "var/research"):
                    raise ValueError("实验目录链接越界")
                if not all(
                    (exp / name).is_file()
                    for name in [
                        "selection.json",
                        "final_models.json",
                        "test_results.json",
                        "code_fingerprints.json",
                    ]
                ):
                    raise ValueError("实验尚未完成冻结产物，请结束实验后再备份")
                inventory = sorted(str(x.relative_to(exp)) for x in exp.rglob("*") if x.is_file())
                progress("复制冻结实验与研究面板")
                for relative in inventory:
                    source = exp / relative
                    name = f"experiments/{experiment}/" + Path(relative).as_posix()
                    if allowed(name):
                        add(source, name, "experiment")
                    else:
                        omitted.append(Path(relative).as_posix())
                manifest = (
                    json.loads((exp / "manifest.json").read_text("utf8"))
                    if (exp / "manifest.json").exists()
                    else {}
                )
                for record in manifest.get("sources", []):
                    source = Path(record["path"])
                    base = source.name
                    if base == "experiment_v1.toml":
                        source = project / "config/experiment_v1.toml"
                    elif base == "gbbq_reader.py.reference":
                        source = project / "var/research/references/gbbq_reader.py.reference"
                    approved = (
                        (
                            bool(re.fullmatch(r"(sh|sz)[0-9]{6}\.day", base))
                            and source.parent.resolve()
                            in {source_root / "vipdoc/sh/lday", source_root / "vipdoc/sz/lday"}
                        )
                        or (
                            base == "gbbq"
                            and source.resolve() == source_root / "T0002/hq_cache/gbbq"
                        )
                        or source
                        in {
                            project / "config/experiment_v1.toml",
                            project / "var/research/references/gbbq_reader.py.reference",
                        }
                    )
                    expected = record.get("sha256", "")
                    if (
                        not approved
                        or not (
                            source.resolve().is_relative_to(project)
                            or source.resolve().is_relative_to(source_root)
                        )
                        or not re.fullmatch("[a-f0-9]{64}", expected)
                        or not source.is_file()
                        or source.is_symlink()
                        or digest(source) != expected
                    ):
                        missing.append(
                            {
                                "layer": "raw_input",
                                "name": base,
                                "reason": "未授权、缺失或与冻结摘要不符",
                            }
                        )
                        continue
                    rel = f"inputs/{expected}/{base}"
                    if not any(e["path"] == rel for e in entries):
                        add(source, rel, "raw_input", expected)
                fingerprints = json.loads((exp / "code_fingerprints.json").read_text("utf8"))
                for record in fingerprints:
                    raw = record["path"].replace("\\", "/")
                    suffix = raw.split("/src/", 1)[-1]
                    source = (
                        project / "src" / suffix
                        if "/src/" in raw
                        else project / "tools" / Path(raw).name
                    )
                    approved = (
                        source.parent.resolve() == project / "src/dayline_research/research"
                        or source == project / "tools/run_experiment.py"
                    )
                    expected = record.get("sha256", "")
                    if (
                        not approved
                        or not (
                            source.resolve().is_relative_to(project)
                            or source.resolve().is_relative_to(source_root)
                        )
                        or not re.fullmatch("[a-f0-9]{64}", expected)
                        or not source.is_file()
                        or source.is_symlink()
                        or digest(source) != expected
                    ):
                        missing.append(
                            {
                                "layer": "historical_code",
                                "name": source.name,
                                "reason": "历史代码版本缺失或摘要不同",
                            }
                        )
                        continue
                    rel = f"code/{expected}/{source.name}"
                    if not any(e["path"] == rel for e in entries):
                        add(source, rel, "historical_code", expected)
                if inventory != sorted(
                    str(x.relative_to(exp)) for x in exp.rglob("*") if x.is_file()
                ):
                    raise ValueError("实验文件集合在备份中发生变化")
            elif experiment:
                missing.append(
                    {"layer": "experiment", "name": experiment, "reason": "指定实验不存在"}
                )
            for name in ["策略审阅.md", "研究首页.html"]:
                if (project / name).is_file():
                    add(project / name, "reports/" + name, "report")
            reports = project / "var/reports"
            if reports.exists():
                for source in reports.glob("*/*"):
                    rel = "reports/" + source.relative_to(reports).as_posix()
                    if source.is_file() and allowed(rel):
                        add(source, rel, "report")
            for source, before, sha in stable:
                if (
                    before != (source.stat().st_size, source.stat().st_mtime_ns)
                    or digest(source) != sha
                ):
                    raise ValueError("备份期间研究文件变化，未发布备份")
            manifest = dict(
                format=2,
                created_at=datetime.now(timezone.utc).isoformat(),
                experiment=experiment,
                entries=entries,
                counts=counts,
                missing=missing,
                omitted=omitted,
                reproducibility="存在缺失项，请查看清单"
                if missing or omitted
                else "已归档声明范围的输入与代码；不保证外部依赖永久可得",
                privacy="不包含凭据配置；包含个人研究/持仓数据，仅供本地备份",
                storage_note="同盘快照不能替代异盘备份",
            )
            if sum(e["bytes"] for e in entries) > MAX_TOTAL or len(entries) > 50000:
                raise ValueError("备份大小或条目数量超过限制")
            archive = stage / "bundle.zip"
            progress("生成校验清单与备份包")
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
                for entry in entries:
                    z.write(stage / entry["path"], entry["path"])
                z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            os.replace(archive, destination)
        store.set_setting(
            "last_research_backup",
            {
                "status": "success",
                "path": str(destination),
                "created_at": manifest["created_at"],
                "files": len(entries),
                "missing": missing,
            },
        )
        return dict(path=str(destination), manifest=manifest)
    except Exception as exc:
        store.set_setting(
            "last_research_backup",
            {
                "status": "failed",
                "path": str(destination),
                "error": str(exc),
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        raise


def inspect_bundle(archive_path):
    with zipfile.ZipFile(archive_path) as z:
        infos = z.infolist()
        if len(infos) > 50001:
            raise ValueError("备份条目过多")
        names = [i.filename for i in infos]
        if len(names) != len(set(n.casefold() for n in names)) or "manifest.json" not in names:
            raise ValueError("备份包含重复文件或缺少清单")
        for item in infos:
            safe_path(item.filename)
            if item.is_dir() or stat.S_ISLNK(item.external_attr >> 16):
                raise ValueError("备份包含目录或符号链接条目")
        if z.getinfo("manifest.json").file_size > 5 * 1024**2:
            raise ValueError("备份清单过大")
        manifest = json.loads(z.read("manifest.json"))
        if type(manifest.get("format")) is int and manifest.get("format") == 1:
            if set(names) != {"manifest.json", "research.sqlite3"}:
                raise ValueError("旧桌面备份包含未知条目")
            info = z.getinfo("research.sqlite3")
            if info.file_size > MAX_TOTAL:
                raise ValueError("备份过大")
            h = hashlib.sha256()
            with z.open(info) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    h.update(chunk)
            return dict(
                format=2,
                legacy=True,
                created_at=manifest.get("created_at", "未知"),
                missing=[{"layer": "legacy", "reason": "旧包无原始文件摘要；仅包含桌面数据库"}],
                entries=[
                    dict(
                        path="desktop/research.sqlite3",
                        archive_path="research.sqlite3",
                        bytes=info.file_size,
                        sha256=h.hexdigest(),
                        kind="desktop",
                    )
                ],
            )
        if type(manifest.get("format")) is not int or manifest["format"] != 2:
            raise ValueError("不支持的研究备份版本")
        entries = manifest["entries"]
        paths = [e["path"] for e in entries]
        if len(paths) != len(set(p.casefold() for p in paths)) or set(names) != set(paths) | {
            "manifest.json"
        }:
            raise ValueError("备份内容与清单不一致")
        total = 0
        for entry in entries:
            name = entry["path"]
            if entry.get("kind") not in {
                "desktop",
                "shadow",
                "review_context",
                "experiment",
                "raw_input",
                "historical_code",
                "report",
                "alpha_model",
                "alpha_observation",
            }:
                raise ValueError("备份数据层类型非法")
            if not allowed(name) or not re.fullmatch("[a-f0-9]{64}", entry["sha256"]):
                raise ValueError("备份条目不在允许范围")
            if (
                type(entry["bytes"]) is not int
                or entry["bytes"] < 0
                or entry["bytes"] != z.getinfo(name).file_size
            ):
                raise ValueError("备份大小不符")
            total += entry["bytes"]
        if total > MAX_TOTAL:
            raise ValueError("备份超过10GB恢复限制")
        if "desktop/research.sqlite3" not in paths:
            raise ValueError("缺少桌面数据层")
        return manifest


def restore_isolated(archive_path, destination, progress=lambda x: None):
    destination = Path(destination).resolve()
    if destination.exists():
        raise ValueError("隔离恢复目标必须是尚不存在的新目录")
    manifest = inspect_bundle(archive_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    total = sum(e["bytes"] for e in manifest["entries"])
    if total > shutil.disk_usage(destination.parent).free:
        raise ValueError("隔离恢复空间不足")
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp) / "restored"
        stage.mkdir()
        with zipfile.ZipFile(archive_path) as z:
            for i, entry in enumerate(manifest["entries"]):
                progress(f"验证并恢复 {i + 1}/{len(manifest['entries'])}")
                target = stage / entry["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                h = hashlib.sha256()
                with (
                    z.open(entry.get("archive_path", entry["path"])) as src,
                    target.open("wb") as out,
                ):
                    for chunk in iter(lambda: src.read(1024 * 1024), b""):
                        h.update(chunk)
                        out.write(chunk)
                if h.hexdigest() != entry["sha256"] or target.stat().st_size != entry["bytes"]:
                    raise ValueError("备份文件摘要不符：" + entry["path"])
        counts = {"desktop": database_check(stage / "desktop/research.sqlite3", "desktop")}
        if (stage / "shadow/observations.sqlite3").exists():
            counts["shadow"] = database_check(stage / "shadow/observations.sqlite3", "shadow")
        summary = dict(
            manifest=manifest,
            counts=counts,
            archive=str(Path(archive_path).resolve()),
            destination=str(destination),
            validated_at=datetime.now(timezone.utc).isoformat(),
        )
        (stage / "restore-summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), "utf8"
        )
        os.replace(stage, destination)
    return summary


def apply_desktop_preview(preview, store):
    """Only desktop state is activated; models/research remain isolated for explicit adoption."""
    preview = Path(preview)
    summary = json.loads((preview / "restore-summary.json").read_text("utf8"))
    entry = next(
        e for e in summary["manifest"]["entries"] if e["path"] == "desktop/research.sqlite3"
    )
    database = preview / entry["path"]
    if digest(database) != entry["sha256"]:
        raise ValueError("隔离副本已变化，请重新恢复验证")
    database_check(database, "desktop")
    with desktop_lock(store), tempfile.TemporaryDirectory(dir=store.root) as tmp:
        archive = Path(tmp) / "desktop.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(database, "research.sqlite3")
            z.writestr("manifest.json", json.dumps({"format": 1}))
        store.restore(archive)
    return dict(
        status="restored",
        preview=str(preview),
        research_layers="仍保留在隔离目录，未替换模型或影子观察",
    )
