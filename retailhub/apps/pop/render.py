"""Page pictures of a PPT for the POP page (system design 8.2): the server has no PowerPoint, so
LibreOffice Impress (headless) turns the deck into a PDF and poppler draws each page as a JPEG.

Previews are for checking the layout only. LibreOffice has no BrownStd, so English shows in a
stand-in font (deploy/fontconfig.conf); printing uses the downloaded PPT.

LibreOffice is heavy: at most settings.POP_RENDER_SLOTS run at a time, across all web worker
processes (one lock file per slot), and each is stopped after settings.POP_RENDER_TIMEOUT
seconds. Every run gets its own LibreOffice profile, so two can run side by side.
"""

import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings

try:
    import fcntl
except ImportError:  # Windows: no slots (development only)
    fcntl = None


class RenderError(Exception):
    """No pictures: what went wrong, in words for the page."""


def available():
    return bool(settings.POP_PREVIEWS and shutil.which("soffice") and shutil.which("pdftoppm"))


def unavailable_note():
    return "这台服务器没有安装 LibreOffice，没有预览图；下载 PPT 查看" if settings.POP_PREVIEWS else "预览图已关闭"



class RenderedLines(list):
    def __init__(self, lines, boxes):
        super().__init__(lines)
        self.boxes = boxes


def _word_boxes(xml):
    import xml.etree.ElementTree as ET
    rows=[]
    for line in ET.fromstring(xml).iter():
        if line.tag.rsplit("}",1)[-1] != "line":
            continue
        text=" ".join((word.text or "") for word in line if word.tag.rsplit("}",1)[-1]=="word")
        if text.strip():
            coords={name:float(line.get(attr))*2.54/72 for name,attr in (("x0","xMin"),("x1","xMax"),("y0","yMin"),("y1","yMax"))}
            rows.append(dict(text=text,**coords))
    return rows

def background(pptx_path, out_dir):
    """Render the single plain reference slide without offer-text extraction."""
    return _render(pptx_path, out_dir, pages=[1]).get(1)


def render(pptx_path, out_dir, pages=None, on_page=None, texts=None):
    return _render(pptx_path, out_dir, pages, on_page, texts)


def _render(pptx_path, out_dir, pages=None, on_page=None, texts=None):
    """{page number: picture path} for `pages` of the deck (1-based; None: every page), drawn one at
    a time into out_dir as <page>.jpg; on_page(done, total) after each. With a dict as `texts`, it
    also gets each page's text as the preview shows it, line by line ({page: [line, ...]}): what
    broken_lines checks. Raises RenderError."""
    if not available():
        raise RenderError(unavailable_note())
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pop-render-") as work:
        with _slot() as slot:
            pdf = _to_pdf(Path(pptx_path), Path(work), slot)
        count = _page_count(pdf)
        wanted = [page for page in (pages or range(1, count + 1)) if 1 <= page <= count]
        made = {}
        for index, page in enumerate(wanted, start=1):
            target = out_dir / f"{page}.jpg"
            _run(["pdftoppm", "-jpeg", "-jpegopt", "quality=85", "-scale-to-x", str(settings.POP_PREVIEW_WIDTH_PX),
                  "-scale-to-y", "-1", "-f", str(page), "-l", str(page), "-singlefile", str(pdf), str(target.with_suffix(""))])
            made[page] = target
            if texts is not None:
                lines = _run(["pdftotext", "-layout", "-f", str(page), "-l", str(page), str(pdf), "-"]).splitlines()
                boxes = _word_boxes(_run(["pdftotext", "-bbox-layout", "-f", str(page), "-l", str(page), str(pdf), "-"]))
                texts[page] = RenderedLines(lines, boxes)
            if on_page:
                on_page(index, len(wanted))
    return made



def copy_lines(pptx_path):
    """The exact lines the writer put in each mixed-language POP box, not guessed from offers."""
    from pptx import Presentation
    return {number: [p.text for shape in slide.shapes if shape.name == "POP 文案" and shape.has_text_frame
                     for p in shape.text_frame.paragraphs if p.text.strip()]
            for number, slide in enumerate(Presentation(pptx_path).slides, start=1)}

_SPACES = re.compile(r"\s+")


def broken_lines(lines, shown):
    """The Chinese lines (as laid out) that the preview doesn't show on one line of their own text:
    LibreOffice broke them in two (system design 8.1, the trial check)."""
    rows = [_SPACES.sub("", row) for row in shown]
    cursor, missing = 0, []
    for line in lines:
        wanted = _SPACES.sub("", line)
        if not wanted:
            continue
        at = next((i for i in range(cursor, len(rows)) if rows[i] == wanted), None)
        if at is None:
            missing.append(line)
        else:
            cursor = at + 1  # repeated text must consume repeated visible instances, in order
    return missing


def _to_pdf(pptx, work, slot):
    source = work / "deck.pptx"
    shutil.copyfile(pptx, source)
    profile = Path(tempfile.gettempdir()) / f"retailhub-libreoffice-{slot}"
    _run([
        "soffice", f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore", "--nologo",
        "--nolockcheck", "--convert-to", "pdf", "--outdir", str(work), str(source),
    ])
    pdf = work / "deck.pdf"
    if not pdf.is_file():
        raise RenderError("LibreOffice 没有生成 PDF，预览图生成失败")
    return pdf


def _page_count(pdf):
    output = _run(["pdfinfo", str(pdf)])
    match = re.search(r"^Pages:\s+(\d+)", output, re.MULTILINE)
    if not match:
        raise RenderError("读不出 PDF 的页数，预览图生成失败")
    return int(match.group(1))


def _run(command):
    """Run a command in its own process group; kill the whole group (LibreOffice starts a child
    process) when it runs past the timeout."""
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
                               env={**os.environ, "HOME": tempfile.gettempdir()})
    try:
        output, _ = process.communicate(timeout=settings.POP_RENDER_TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        raise RenderError(f"预览图生成超过 {settings.POP_RENDER_TIMEOUT} 秒，已停止") from None
    if process.returncode != 0:
        raise RenderError(f"预览图生成失败（{command[0]} 返回 {process.returncode}）")
    return output.decode("utf-8", "replace")


@contextmanager
def _slot():
    """One of POP_RENDER_SLOTS lock files, shared by every web worker process; waits for a free one
    as long as one run may take."""
    if fcntl is None:
        yield 0
        return
    folder = Path(settings.MEDIA_ROOT) / "pop" / "render-slots"
    folder.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + settings.POP_RENDER_TIMEOUT
    while True:
        for slot in range(max(1, settings.POP_RENDER_SLOTS)):
            handle = open(folder / f"{slot}.lock", "w")
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                handle.close()
                continue
            try:
                yield slot
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
                handle.close()
            return
        if time.monotonic() > deadline:
            raise RenderError("预览图排队太久，请稍后再试")
        time.sleep(1)
