# -*- coding: utf-8 -*-
from __future__ import annotations

import io
import os
import queue
import shutil
import subprocess
import sys
import threading
import traceback
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterable

import fitz
from PIL import Image

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    BaseTk = TkinterDnD.Tk
    DND_AVAILABLE = True
except Exception:
    import tkinter as tk

    BaseTk = tk.Tk
    DND_FILES = None
    DND_AVAILABLE = False

import tkinter as tk
from tkinter import filedialog, messagebox, ttk


APP_TITLE = "PDF 批量压缩工具"
OUTPUT_DIR = Path.cwd() / "compressed"


@dataclass(frozen=True)
class CompressionPreset:
    name: str
    description: str
    mode: str
    dpi: int | None = None
    jpeg_quality: int | None = None
    grayscale: bool = False
    target_ratio: float | None = None


PRESETS: dict[str, CompressionPreset] = {
    "light": CompressionPreset(
        name="轻度压缩",
        description="目标约为原文件的 90%，适合只想稍微压小一点。",
        mode="target",
        target_ratio=0.9,
    ),
    "normal": CompressionPreset(
        name="标准压缩",
        description="目标约为原文件的 78%，例如 27 MB 尽量压到 21 MB 左右。",
        mode="target",
        target_ratio=21 / 27,
    ),
    "strong": CompressionPreset(
        name="强力压缩",
        description="110 DPI 图片重建，体积更小，清晰度会下降。",
        mode="raster",
        dpi=110,
        jpeg_quality=58,
    ),
    "tiny": CompressionPreset(
        name="极小体积",
        description="72 DPI 灰度图片重建，优先压到很小，适合预览或归档。",
        mode="raster",
        dpi=72,
        jpeg_quality=35,
        grayscale=True,
    ),
}


def human_size(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} GB"


def unique_output_path(source: Path, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / f"{source.stem}_compressed.pdf"
    if not target.exists():
        return target

    index = 2
    while True:
        candidate = output_dir / f"{source.stem}_compressed_{index}.pdf"
        if not candidate.exists():
            return candidate
        index += 1


def is_pdf_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() == ".pdf"


def collect_pdfs(paths: Iterable[str | Path]) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()

    for raw in paths:
        path = Path(raw).expanduser()
        try:
            path = path.resolve()
        except OSError:
            continue

        candidates: Iterable[Path]
        if path.is_dir():
            candidates = path.rglob("*.pdf")
        else:
            candidates = [path]

        for candidate in candidates:
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if is_pdf_file(resolved) and resolved not in seen:
                files.append(resolved)
                seen.add(resolved)

    return files


def optimize_pdf(source: Path, target: Path) -> None:
    doc = fitz.open(str(source))
    try:
        doc.save(
            str(target),
            garbage=4,
            deflate=True,
            deflate_images=True,
            deflate_fonts=True,
            clean=True,
        )
    finally:
        doc.close()


def pixmap_to_jpeg_bytes(pix: fitz.Pixmap, quality: int, grayscale: bool) -> bytes:
    if pix.alpha:
        pix = fitz.Pixmap(fitz.csRGB, pix)

    mode = "RGB"
    if pix.colorspace is None:
        image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    elif pix.n == 1:
        image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    else:
        if pix.colorspace != fitz.csRGB:
            pix = fitz.Pixmap(fitz.csRGB, pix)
        image = Image.frombytes(mode, (pix.width, pix.height), pix.samples)

    if grayscale:
        image = image.convert("L")
    elif image.mode != "RGB":
        image = image.convert("RGB")

    stream = io.BytesIO()
    image.save(stream, format="JPEG", quality=quality, optimize=True)
    return stream.getvalue()


TARGET_RASTER_SETTINGS: tuple[tuple[int, int], ...] = (
    (260, 94),
    (240, 92),
    (220, 90),
    (205, 87),
    (190, 84),
    (175, 80),
    (160, 76),
    (145, 70),
    (130, 64),
    (115, 56),
    (100, 48),
    (85, 40),
    (72, 35),
)


def raster_compress_pdf_with_settings(
    source: Path,
    target: Path,
    dpi: int,
    jpeg_quality: int,
    grayscale: bool,
    progress_callback,
) -> None:
    source_doc = fitz.open(str(source))
    output_doc = fitz.open()
    zoom = dpi / 72
    matrix = fitz.Matrix(zoom, zoom)

    try:
        total_pages = max(source_doc.page_count, 1)
        for page_index in range(source_doc.page_count):
            page = source_doc.load_page(page_index)
            pix = page.get_pixmap(matrix=matrix, alpha=False, annots=True)
            jpg = pixmap_to_jpeg_bytes(pix, jpeg_quality, grayscale)

            new_page = output_doc.new_page(
                width=page.rect.width,
                height=page.rect.height,
            )
            new_page.insert_image(new_page.rect, stream=jpg)

            progress_callback((page_index + 1) / total_pages)

        output_doc.save(str(target), garbage=4, deflate=True)
    finally:
        output_doc.close()
        source_doc.close()


def raster_compress_pdf(
    source: Path,
    target: Path,
    preset: CompressionPreset,
    progress_callback,
) -> None:
    if preset.dpi is None or preset.jpeg_quality is None:
        raise ValueError("图片重建模式缺少 DPI 或 JPEG 质量设置。")

    raster_compress_pdf_with_settings(
        source,
        target,
        preset.dpi,
        preset.jpeg_quality,
        preset.grayscale,
        progress_callback,
    )


def target_compress_pdf(source: Path, target: Path, preset: CompressionPreset, progress_callback) -> None:
    if preset.target_ratio is None:
        raise ValueError("目标压缩模式缺少目标比例设置。")

    source_size = source.stat().st_size
    target_size = max(1, int(source_size * preset.target_ratio))
    total_steps = len(TARGET_RASTER_SETTINGS) + 1
    candidates: list[tuple[Path, int]] = []
    reported_progress = 0.0

    def report_progress(value: float) -> None:
        nonlocal reported_progress
        reported_progress = max(reported_progress, min(1.0, value))
        progress_callback(reported_progress)

    with TemporaryDirectory(prefix="pdf_compress_", dir=str(target.parent)) as temp_name:
        temp_dir = Path(temp_name)
        optimized = temp_dir / "candidate_optimized.pdf"
        optimize_pdf(source, optimized)
        optimized_size = optimized.stat().st_size
        candidates.append((optimized, optimized_size))
        report_progress(1 / total_steps)

        if optimized_size <= target_size:
            shutil.move(str(optimized), str(target))
            report_progress(1)
            return

        previous_above_setting: tuple[int, int] | None = None

        for step_index, (dpi, quality) in enumerate(TARGET_RASTER_SETTINGS, start=1):
            candidate = temp_dir / f"candidate_{dpi}_{quality}.pdf"

            def pass_progress(page_fraction: float, step: int = step_index) -> None:
                report_progress((step + page_fraction) / total_steps)

            raster_compress_pdf_with_settings(
                source,
                candidate,
                dpi,
                quality,
                preset.grayscale,
                pass_progress,
            )
            candidate_size = candidate.stat().st_size
            candidates.append((candidate, candidate_size))

            if candidate_size <= target_size:
                best_candidate = candidate
                best_size = candidate_size
                lower_setting = (dpi, quality)
                upper_setting = previous_above_setting

                for refine_index in range(3):
                    if upper_setting is None:
                        break

                    refined_setting = (
                        round((upper_setting[0] + lower_setting[0]) / 2),
                        round((upper_setting[1] + lower_setting[1]) / 2),
                    )
                    if refined_setting in (upper_setting, lower_setting):
                        break

                    refined_dpi, refined_quality = refined_setting
                    refined = temp_dir / f"candidate_refined_{refine_index}_{refined_dpi}_{refined_quality}.pdf"

                    raster_compress_pdf_with_settings(
                        source,
                        refined,
                        refined_dpi,
                        refined_quality,
                        preset.grayscale,
                        pass_progress,
                    )
                    refined_size = refined.stat().st_size
                    candidates.append((refined, refined_size))

                    if refined_size <= target_size:
                        lower_setting = refined_setting
                        if abs(refined_size - target_size) < abs(best_size - target_size):
                            best_candidate = refined
                            best_size = refined_size
                    else:
                        upper_setting = refined_setting

                shutil.move(str(best_candidate), str(target))
                report_progress(1)
                return

            previous_above_setting = (dpi, quality)

        smaller_than_source = [candidate for candidate in candidates if candidate[1] < source_size]
        candidates_to_compare = smaller_than_source or candidates
        best_candidate, _best_size = min(
            candidates_to_compare,
            key=lambda candidate: abs(candidate[1] - target_size),
        )
        shutil.move(str(best_candidate), str(target))
        report_progress(1)


def compress_pdf(source: Path, output_dir: Path, preset: CompressionPreset, progress_callback) -> Path:
    target = unique_output_path(source, output_dir)
    if preset.mode == "optimize":
        optimize_pdf(source, target)
        progress_callback(1)
    elif preset.mode == "target":
        target_compress_pdf(source, target, preset, progress_callback)
    else:
        raster_compress_pdf(source, target, preset, progress_callback)
    return target


class PdfCompressorApp(BaseTk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.minsize(980, 680)
        self.geometry("1080x740")

        self.files: list[Path] = []
        self.worker: threading.Thread | None = None
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.output_dir = tk.StringVar(value=str(OUTPUT_DIR))
        self.preset_key = tk.StringVar(value="normal")
        self.status_text = tk.StringVar(value="添加 PDF 后点击“开始压缩”。")

        self._configure_style()
        self._build_ui()
        self._poll_events()

    def _configure_style(self) -> None:
        self.configure(bg="#f7f8fb")
        self.style = ttk.Style(self)
        try:
            self.style.theme_use("clam")
        except tk.TclError:
            pass

        self.style.configure("TFrame", background="#f7f8fb")
        self.style.configure("Panel.TFrame", background="#ffffff")
        self.style.configure("TLabel", background="#f7f8fb", foreground="#1f2937", font=("Microsoft YaHei UI", 10))
        self.style.configure("Panel.TLabel", background="#ffffff", foreground="#1f2937", font=("Microsoft YaHei UI", 10))
        self.style.configure("Title.TLabel", background="#f7f8fb", foreground="#111827", font=("Microsoft YaHei UI", 18, "bold"))
        self.style.configure("Muted.TLabel", background="#f7f8fb", foreground="#6b7280", font=("Microsoft YaHei UI", 9))
        self.style.configure("PanelMuted.TLabel", background="#ffffff", foreground="#6b7280", font=("Microsoft YaHei UI", 9))
        self.style.configure("Accent.TButton", font=("Microsoft YaHei UI", 10, "bold"))
        self.style.configure("Treeview", font=("Microsoft YaHei UI", 9), rowheight=28)
        self.style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=22)
        root.pack(fill=tk.BOTH, expand=True)
        root.columnconfigure(0, weight=3)
        root.columnconfigure(1, weight=2)
        root.rowconfigure(2, weight=1)

        title = ttk.Label(root, text=APP_TITLE, style="Title.TLabel")
        title.grid(row=0, column=0, sticky="w")
        subtitle = ttk.Label(
            root,
            text="支持拖拽、批量选择、文件夹导入和多档压缩。",
            style="Muted.TLabel",
        )
        subtitle.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 18))

        self.drop_frame = ttk.Frame(root, style="Panel.TFrame", padding=24)
        self.drop_frame.grid(row=0, column=1, rowspan=2, sticky="nsew", padx=(18, 0))
        self.drop_frame.columnconfigure(0, weight=1)

        drop_title = ttk.Label(
            self.drop_frame,
            text="拖拽 PDF 到这里",
            style="Panel.TLabel",
            font=("Microsoft YaHei UI", 15, "bold"),
        )
        drop_title.grid(row=0, column=0, pady=(4, 6))
        drop_subtitle = ttk.Label(
            self.drop_frame,
            text="也可以点击下方按钮选择多个文件或整个文件夹",
            style="PanelMuted.TLabel",
        )
        drop_subtitle.grid(row=1, column=0, pady=(0, 14))

        drop_buttons = ttk.Frame(self.drop_frame, style="Panel.TFrame")
        drop_buttons.grid(row=2, column=0)
        ttk.Button(drop_buttons, text="选择 PDF", command=self.add_files).pack(side=tk.LEFT, padx=5)
        ttk.Button(drop_buttons, text="添加文件夹", command=self.add_folder).pack(side=tk.LEFT, padx=5)

        if DND_AVAILABLE:
            self.drop_frame.drop_target_register(DND_FILES)
            self.drop_frame.dnd_bind("<<Drop>>", self._handle_drop)
            for child in self.drop_frame.winfo_children():
                child.drop_target_register(DND_FILES)
                child.dnd_bind("<<Drop>>", self._handle_drop)

        table_frame = ttk.Frame(root)
        table_frame.grid(row=2, column=0, sticky="nsew", pady=(0, 0))
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        columns = ("path", "size", "status")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="extended")
        self.tree.heading("path", text="PDF 文件")
        self.tree.heading("size", text="大小")
        self.tree.heading("status", text="状态")
        self.tree.column("path", width=560, anchor=tk.W)
        self.tree.column("size", width=110, anchor=tk.CENTER)
        self.tree.column("status", width=160, anchor=tk.CENTER)
        self.tree.grid(row=0, column=0, sticky="nsew")

        scrollbar = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scrollbar.set)

        list_buttons = ttk.Frame(root)
        list_buttons.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(list_buttons, text="移除选中", command=self.remove_selected).pack(side=tk.LEFT)
        ttk.Button(list_buttons, text="清空列表", command=self.clear_files).pack(side=tk.LEFT, padx=(8, 0))

        side = ttk.Frame(root, style="Panel.TFrame", padding=18)
        side.grid(row=2, column=1, rowspan=2, sticky="nsew", padx=(18, 0))
        side.columnconfigure(0, weight=1)

        ttk.Label(side, text="压缩档位", style="Panel.TLabel", font=("Microsoft YaHei UI", 12, "bold")).grid(row=0, column=0, sticky="w")
        self.preset_box = ttk.Combobox(
            side,
            state="readonly",
            textvariable=self.preset_key,
            values=list(PRESETS.keys()),
            height=4,
        )
        self.preset_box.grid(row=1, column=0, sticky="ew", pady=(8, 5))
        self.preset_box.bind("<<ComboboxSelected>>", lambda _event: self.update_preset_description())
        self.preset_box["values"] = [preset.name for preset in PRESETS.values()]
        self.preset_box.current(1)

        self.preset_description = ttk.Label(
            side,
            text="",
            style="PanelMuted.TLabel",
            wraplength=340,
            justify=tk.LEFT,
        )
        self.preset_description.grid(row=2, column=0, sticky="w", pady=(0, 20))
        self.update_preset_description()

        ttk.Label(side, text="输出目录", style="Panel.TLabel", font=("Microsoft YaHei UI", 12, "bold")).grid(row=3, column=0, sticky="w")
        output_line = ttk.Frame(side, style="Panel.TFrame")
        output_line.grid(row=4, column=0, sticky="ew", pady=(8, 14))
        output_line.columnconfigure(0, weight=1)
        ttk.Entry(output_line, textvariable=self.output_dir).grid(row=0, column=0, sticky="ew")
        ttk.Button(output_line, text="选择", command=self.choose_output_dir).grid(row=0, column=1, padx=(8, 0))

        self.start_button = ttk.Button(side, text="开始压缩", style="Accent.TButton", command=self.start_compression)
        self.start_button.grid(row=5, column=0, sticky="ew", ipady=5, pady=(4, 8))
        ttk.Button(side, text="打开输出目录", command=self.open_output_dir).grid(row=6, column=0, sticky="ew")

        self.progress = ttk.Progressbar(side, orient=tk.HORIZONTAL, mode="determinate", maximum=100)
        self.progress.grid(row=7, column=0, sticky="ew", pady=(24, 8))
        ttk.Label(side, textvariable=self.status_text, style="PanelMuted.TLabel", wraplength=340).grid(row=8, column=0, sticky="w")

        log_label = ttk.Label(side, text="处理记录", style="Panel.TLabel", font=("Microsoft YaHei UI", 12, "bold"))
        log_label.grid(row=9, column=0, sticky="w", pady=(22, 8))
        self.log = tk.Text(side, height=10, wrap=tk.WORD, bg="#f9fafb", fg="#111827", relief=tk.FLAT, font=("Microsoft YaHei UI", 9))
        self.log.grid(row=10, column=0, sticky="nsew")
        side.rowconfigure(10, weight=1)

    def selected_preset(self) -> CompressionPreset:
        selected_name = self.preset_box.get()
        for preset in PRESETS.values():
            if preset.name == selected_name:
                return preset
        return PRESETS["normal"]

    def update_preset_description(self) -> None:
        preset = self.selected_preset()
        self.preset_description.configure(text=preset.description)

    def add_paths(self, paths: Iterable[str | Path]) -> None:
        new_files = collect_pdfs(paths)
        if not new_files:
            messagebox.showinfo("没有找到 PDF", "请选择 PDF 文件，或选择包含 PDF 的文件夹。")
            return

        existing = set(self.files)
        added = 0
        for file_path in new_files:
            if file_path in existing:
                continue
            self.files.append(file_path)
            existing.add(file_path)
            size = file_path.stat().st_size
            self.tree.insert("", tk.END, iid=str(file_path), values=(str(file_path), human_size(size), "等待压缩"))
            added += 1

        self.status_text.set(f"已添加 {added} 个 PDF，总计 {len(self.files)} 个。")

    def add_files(self) -> None:
        paths = filedialog.askopenfilenames(
            title="选择一个或多个 PDF",
            filetypes=[("PDF 文件", "*.pdf"), ("所有文件", "*.*")],
        )
        if paths:
            self.add_paths(paths)

    def add_folder(self) -> None:
        path = filedialog.askdirectory(title="选择包含 PDF 的文件夹")
        if path:
            self.add_paths([path])

    def _handle_drop(self, event) -> None:
        paths = self.tk.splitlist(event.data)
        self.add_paths(paths)

    def remove_selected(self) -> None:
        selected = list(self.tree.selection())
        if not selected:
            return
        selected_paths = {Path(item) for item in selected}
        self.files = [path for path in self.files if path not in selected_paths]
        for item in selected:
            self.tree.delete(item)
        self.status_text.set(f"已移除选中文件，剩余 {len(self.files)} 个。")

    def clear_files(self) -> None:
        self.files.clear()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.progress["value"] = 0
        self.status_text.set("列表已清空。")

    def choose_output_dir(self) -> None:
        path = filedialog.askdirectory(title="选择输出目录")
        if path:
            self.output_dir.set(path)

    def open_output_dir(self) -> None:
        path = Path(self.output_dir.get()).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])

    def start_compression(self) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("正在处理", "当前批次还在压缩，请稍等。")
            return

        if not self.files:
            messagebox.showinfo("请先添加 PDF", "请拖拽 PDF、选择 PDF，或添加一个包含 PDF 的文件夹。")
            return

        output_dir = Path(self.output_dir.get()).expanduser()
        preset = self.selected_preset()
        files = list(self.files)

        self.start_button.configure(state=tk.DISABLED)
        self.progress["value"] = 0
        self.status_text.set("正在压缩，请不要关闭窗口。")
        self._log(f"开始处理 {len(files)} 个文件，档位：{preset.name}")

        self.worker = threading.Thread(
            target=self._compression_worker,
            args=(files, output_dir, preset),
            daemon=True,
        )
        self.worker.start()

    def _compression_worker(self, files: list[Path], output_dir: Path, preset: CompressionPreset) -> None:
        total = len(files)
        successes = 0

        for index, source in enumerate(files, start=1):
            try:
                self.events.put(("file_status", (source, "处理中")))
                before = source.stat().st_size

                def per_file_progress(page_fraction: float) -> None:
                    total_fraction = ((index - 1) + page_fraction) / total
                    self.events.put(("progress", total_fraction * 100))

                target = compress_pdf(source, output_dir, preset, per_file_progress)
                after = target.stat().st_size
                saved = max(0.0, (1 - after / before) * 100) if before else 0
                message = f"{source.name} -> {target.name}，{human_size(before)} 到 {human_size(after)}，减少 {saved:.1f}%"
                self.events.put(("log", message))
                self.events.put(("file_status", (source, "完成")))
                successes += 1
            except Exception as exc:
                details = "".join(traceback.format_exception_only(type(exc), exc)).strip()
                self.events.put(("file_status", (source, "失败")))
                self.events.put(("log", f"{source.name} 处理失败：{details}"))

        self.events.put(("done", (successes, total)))

    def _poll_events(self) -> None:
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event == "progress":
                    self.progress["value"] = float(payload)
                elif event == "file_status":
                    path, status = payload
                    if self.tree.exists(str(path)):
                        values = list(self.tree.item(str(path), "values"))
                        values[2] = status
                        self.tree.item(str(path), values=values)
                elif event == "log":
                    self._log(str(payload))
                elif event == "done":
                    successes, total = payload
                    self.progress["value"] = 100
                    self.start_button.configure(state=tk.NORMAL)
                    self.status_text.set(f"完成：成功 {successes} 个，失败 {total - successes} 个。")
                    self._log("全部处理完成")
        except queue.Empty:
            pass
        self.after(120, self._poll_events)

    def _log(self, message: str) -> None:
        self.log.insert(tk.END, message + "\n")
        self.log.see(tk.END)


def main() -> None:
    app = PdfCompressorApp()
    app.mainloop()


if __name__ == "__main__":
    main()
