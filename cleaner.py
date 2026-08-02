"""C Drive Safe Cleaner - preview-first Windows temporary-file cleanup."""

from __future__ import annotations

import os
import threading
from fnmatch import fnmatch
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import BooleanVar, StringVar, Tk, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

MIN_AGE_DAYS = 7
MAX_LOG_ITEMS = 300


@dataclass(frozen=True)
class Category:
    key: str
    label: str
    description: str
    roots: tuple[Path, ...]
    min_age_days: int = MIN_AGE_DAYS
    name_patterns: tuple[str, ...] = ()
    selected_by_default: bool = True


@dataclass(frozen=True)
class Candidate:
    category: str
    path: Path
    size: int


def c_drive_path(path: Path) -> bool:
    """Accept paths rooted on C:, avoiding a machine-specific hard-coded user path."""
    return os.path.splitdrive(os.path.abspath(path))[0].upper() == "C:"


def cleanup_categories() -> tuple[Category, ...]:
    local_app_data = Path(os.environ.get("LOCALAPPDATA", r"C:\Users\Default\AppData\Local"))
    program_data = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
    temp = Path(os.environ.get("TEMP", local_app_data / "Temp"))
    return (
        Category("user_temp", "用户临时文件", "当前账户的临时文件（至少 7 天未修改）", (temp,)),
        Category("windows_temp", "Windows 临时文件", "系统临时文件（至少 7 天未修改）", (Path(r"C:\Windows\Temp"),)),
        Category("crash_dumps", "崩溃转储", "应用或系统崩溃后留下的转储文件", (local_app_data / "CrashDumps", Path(r"C:\Windows\Minidump"))),
        Category("wer", "Windows 错误报告", "Windows Error Reporting 的已发送/归档报告", (
            program_data / "Microsoft" / "Windows" / "WER" / "ReportArchive",
            program_data / "Microsoft" / "Windows" / "WER" / "ReportQueue",
            local_app_data / "Microsoft" / "Windows" / "WER" / "ReportArchive",
        )),
        Category(
            "recycle_bin", "回收站", "已移入 C 盘回收站的文件；清理后不可恢复", (Path(r"C:\$Recycle.Bin"),),
            min_age_days=0, selected_by_default=False,
        ),
        Category(
            "thumbnails", "缩略图缓存", "资源管理器缩略图数据库；下次查看图片时会自动重建", (
                local_app_data / "Microsoft" / "Windows" / "Explorer",
            ), min_age_days=0, name_patterns=("thumbcache*.db",), selected_by_default=False,
        ),
        Category(
            "directx_shader", "DirectX 着色器缓存", "图形程序的可重建缓存；首次启动游戏可能稍慢", (
                local_app_data / "D3DSCache",
            ), min_age_days=0, selected_by_default=False,
        ),
    )


def format_size(size: int) -> str:
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return "0 B"


def files_under(root: Path):
    """Yield regular files without following directory links or leaving root."""
    if not root.is_dir() or root.is_symlink() or not c_drive_path(root):
        return
    root_abs = os.path.abspath(root)
    for current, directories, filenames in os.walk(root_abs, followlinks=False):
        directories[:] = [d for d in directories if not Path(current, d).is_symlink()]
        for name in filenames:
            candidate = Path(current, name)
            try:
                if os.path.commonpath((root_abs, os.path.abspath(candidate))) != root_abs:
                    continue
                if candidate.is_file() or candidate.is_symlink():
                    yield candidate
            except (OSError, ValueError):
                continue


def scan(categories: tuple[Category, ...], selected: set[str]) -> tuple[list[Candidate], list[str]]:
    candidates: list[Candidate] = []
    notes: list[str] = []
    for category in categories:
        if category.key not in selected:
            continue
        threshold = datetime.now().timestamp() - timedelta(days=category.min_age_days).total_seconds()
        for root in category.roots:
            if not c_drive_path(root):
                notes.append(f"跳过非 C 盘目录：{root}")
                continue
            for item in files_under(root):
                try:
                    stat = item.lstat()
                    if (category.min_age_days == 0 or stat.st_mtime <= threshold) and (
                        not category.name_patterns or any(fnmatch(item.name.lower(), pattern) for pattern in category.name_patterns)
                    ):
                        candidates.append(Candidate(category.key, item, stat.st_size))
                except OSError:
                    continue
    return candidates, notes


def delete_snapshot(candidates: list[Candidate], allowed_roots: dict[str, tuple[Path, ...]]) -> tuple[int, int, list[str]]:
    deleted_bytes = 0
    skipped = 0
    events: list[str] = []
    for candidate in candidates:
        roots = allowed_roots[candidate.category]
        path_abs = os.path.abspath(candidate.path)
        try:
            if not c_drive_path(candidate.path) or not any(
                os.path.commonpath((os.path.abspath(root), path_abs)) == os.path.abspath(root) for root in roots
            ):
                raise ValueError("路径未通过安全边界检查")
            size = candidate.path.lstat().st_size
            candidate.path.unlink()
            deleted_bytes += size
        except (OSError, ValueError) as error:
            skipped += 1
            if len(events) < MAX_LOG_ITEMS:
                events.append(f"跳过：{candidate.path}（{error}）")
    return deleted_bytes, skipped, events


class CleanerApp:
    def __init__(self, root: Tk) -> None:
        self.root = root
        self.categories = cleanup_categories()
        self.choices = {category.key: BooleanVar(value=category.selected_by_default) for category in self.categories}
        self.snapshot: list[Candidate] = []
        self.status = StringVar(value="选择范围后点击“扫描并预览”。")
        self._build()

    def _build(self) -> None:
        self.root.title("C 盘安全清理器")
        self.root.minsize(760, 540)
        frame = ttk.Frame(self.root, padding=16)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="C 盘安全清理器", font=("Microsoft YaHei UI", 16, "bold")).pack(anchor="w")
        ttk.Label(frame, text=f"仅扫描 C 盘；常规临时文件仅列出至少 {MIN_AGE_DAYS} 天未修改的项目。缓存与回收站默认不勾选；请先预览，再确认永久删除。", wraplength=700).pack(anchor="w", pady=(4, 12))
        choices = ttk.LabelFrame(frame, text="清理范围", padding=10)
        choices.pack(fill="x")
        for category in self.categories:
            ttk.Checkbutton(choices, text=f"{category.label} — {category.description}", variable=self.choices[category.key]).pack(anchor="w", pady=2)
        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=12)
        self.scan_button = ttk.Button(controls, text="扫描并预览", command=self.start_scan)
        self.scan_button.pack(side="left")
        self.clean_button = ttk.Button(controls, text="确认后永久清理", command=self.confirm_cleanup, state="disabled")
        self.clean_button.pack(side="left", padx=8)
        ttk.Label(frame, textvariable=self.status).pack(anchor="w")
        self.output = ScrolledText(frame, height=18, state="disabled", font=("Cascadia Mono", 9))
        self.output.pack(fill="both", expand=True, pady=(8, 0))

    def write(self, text: str) -> None:
        self.output.configure(state="normal")
        self.output.insert("end", text + "\n")
        self.output.see("end")
        self.output.configure(state="disabled")

    def start_scan(self) -> None:
        selected = {key for key, value in self.choices.items() if value.get()}
        if not selected:
            messagebox.showwarning("未选择范围", "请至少选择一个清理范围。")
            return
        self.scan_button.configure(state="disabled")
        self.clean_button.configure(state="disabled")
        self.status.set("正在扫描；不会删除任何文件…")
        threading.Thread(target=self._scan_worker, args=(selected,), daemon=True).start()

    def _scan_worker(self, selected: set[str]) -> None:
        result, notes = scan(self.categories, selected)
        self.root.after(0, self._finish_scan, result, notes)

    def _finish_scan(self, candidates: list[Candidate], notes: list[str]) -> None:
        self.snapshot = candidates
        total = sum(item.size for item in candidates)
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.configure(state="disabled")
        per_category = {category.key: [item for item in candidates if item.category == category.key] for category in self.categories}
        for category in self.categories:
            items = per_category[category.key]
            if items:
                self.write(f"[{category.label}] {len(items)} 个文件，{format_size(sum(x.size for x in items))}")
        for note in notes:
            self.write(note)
        for item in candidates[:MAX_LOG_ITEMS]:
            self.write(f"  {format_size(item.size):>10}  {item.path}")
        if len(candidates) > MAX_LOG_ITEMS:
            self.write(f"… 另有 {len(candidates) - MAX_LOG_ITEMS} 个文件未在此列表展开。")
        self.status.set(f"预览完成：{len(candidates)} 个文件，预计释放 {format_size(total)}。")
        self.scan_button.configure(state="normal")
        self.clean_button.configure(state="normal" if candidates else "disabled")

    def confirm_cleanup(self) -> None:
        total = sum(item.size for item in self.snapshot)
        if not messagebox.askyesno("最终确认", f"将永久删除预览中的 {len(self.snapshot)} 个文件，预计释放 {format_size(total)}。\n\n此操作不可撤销，是否继续？", icon="warning"):
            return
        self.clean_button.configure(state="disabled")
        self.scan_button.configure(state="disabled")
        self.status.set("正在按预览清单清理…")
        roots = {category.key: category.roots for category in self.categories}
        threading.Thread(target=self._cleanup_worker, args=(list(self.snapshot), roots), daemon=True).start()

    def _cleanup_worker(self, snapshot: list[Candidate], roots: dict[str, tuple[Path, ...]]) -> None:
        result = delete_snapshot(snapshot, roots)
        self.root.after(0, self._finish_cleanup, *result)

    def _finish_cleanup(self, deleted_bytes: int, skipped: int, events: list[str]) -> None:
        for event in events:
            self.write(event)
        self.snapshot = []
        self.status.set(f"清理完成：已释放 {format_size(deleted_bytes)}；跳过 {skipped} 个文件。请重新扫描以查看当前状态。")
        self.scan_button.configure(state="normal")


if __name__ == "__main__":
    window = Tk()
    ttk.Style().theme_use("vista") if "vista" in ttk.Style().theme_names() else None
    CleanerApp(window)
    window.mainloop()
