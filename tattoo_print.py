"""
Печать временных татуировок через CUPS: CLI и HTTP API.

Использование:
    # CLI, только сборка preview.pdf, принтер не трогается
    python tattoo_print.py design.png --size 60x80 --copies 8 --dry-run

    # HTTP API
    uvicorn tattoo_print:app --host 0.0.0.0 --port 8000
    curl -F "image=@design.png" -F "size_mm=60x80" -F "copies=8" \
         http://localhost:8000/v1/tattoo-jobs

Установка:
    sudo apt install cups python3-pip libcups2-dev
    pip install pillow reportlab pycups fastapi uvicorn "python-multipart"

    lpstat -p                      # узнать имя принтера в очереди
    export TATTOO_PRINTER=ИМЯ      # подставить его
"""

import argparse
import io
import os
import tempfile

from PIL import Image, ImageOps
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

A4_W_MM, A4_H_MM = 210, 297
GAP_MM = 5
MARGIN_MM = 10
TARGET_DPI = 300

TATTOO_PRINTER = os.environ.get("TATTOO_PRINTER", "")


def load_and_flatten(image_bytes: bytes) -> Image.Image:
    """PNG с прозрачностью сводится на белый фон — иначе PDF отрендерит её чёрной."""
    img = Image.open(io.BytesIO(image_bytes))
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        img = img.convert("RGBA")
        background = Image.new("RGB", img.size, (255, 255, 255))
        background.paste(img, mask=img.split()[-1])
        return background
    return img.convert("RGB")


def check_dpi(img: Image.Image, width_mm: float, height_mm: float) -> float:
    dpi_x = img.width / (width_mm / 25.4)
    dpi_y = img.height / (height_mm / 25.4)
    return min(dpi_x, dpi_y)


def build_pdf(image_bytes: bytes, width_mm: float, height_mm: float, copies: int) -> bytes:
    img = load_and_flatten(image_bytes)

    dpi = check_dpi(img, width_mm, height_mm)
    if dpi < TARGET_DPI:
        print(f"[warn] эффективное разрешение {dpi:.0f} dpi < {TARGET_DPI} dpi — линии могут расплыться")

    # waterslide-декаль переносится лицом вниз — зеркалим изображение
    mirrored = ImageOps.mirror(img)

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)

    usable_w = A4_W_MM - 2 * MARGIN_MM
    usable_h = A4_H_MM - 2 * MARGIN_MM
    cols = max(1, int((usable_w + GAP_MM) // (width_mm + GAP_MM)))
    rows = max(1, int((usable_h + GAP_MM) // (height_mm + GAP_MM)))
    per_page = cols * rows

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        mirrored.save(tmp.name)
        tmp_path = tmp.name

    placed = 0
    while placed < copies:
        for row in range(rows):
            for col in range(cols):
                if placed >= copies:
                    break
                x = (MARGIN_MM + col * (width_mm + GAP_MM)) * mm
                y = (A4_H_MM - MARGIN_MM - (row + 1) * height_mm - row * GAP_MM) * mm
                c.drawImage(tmp_path, x, y, width=width_mm * mm, height=height_mm * mm)
                placed += 1
        c.showPage()

    os.unlink(tmp_path)
    c.save()
    return buf.getvalue()


def send_to_cups(pdf_bytes: bytes, printer_name: str) -> str:
    import cups

    conn = cups.Connection()
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(pdf_bytes)
        tmp_path = tmp.name

    options = {
        "media": "A4",
        "MediaType": "Glossy",
        "print-quality": "5",
        "sides": "one-sided",
        "fit-to-page": "false",
    }
    job_id = conn.printFile(printer_name, tmp_path, "tattoo-job", options)
    os.unlink(tmp_path)
    return f"request id is {printer_name}-{job_id} (1 file(s))"


def main():
    parser = argparse.ArgumentParser(description="Печать временных татуировок через CUPS")
    parser.add_argument("image", help="Путь к PNG/JPEG")
    parser.add_argument("--size", required=True, help="Размер в мм, напр. 60x80")
    parser.add_argument("--copies", type=int, default=1)
    parser.add_argument("--dry-run", action="store_true", help="Собрать preview.pdf, не печатать")
    args = parser.parse_args()

    width_mm, height_mm = (float(x) for x in args.size.lower().split("x"))

    with open(args.image, "rb") as f:
        image_bytes = f.read()

    pdf_bytes = build_pdf(image_bytes, width_mm, height_mm, args.copies)

    if args.dry_run:
        with open("preview.pdf", "wb") as f:
            f.write(pdf_bytes)
        print("Собрано preview.pdf — распечатайте на обычной бумаге и проверьте линейкой")
        return

    if not TATTOO_PRINTER:
        raise SystemExit("Не задан TATTOO_PRINTER — см. lpstat -p")

    result = send_to_cups(pdf_bytes, TATTOO_PRINTER)
    print(f'{{"status":"queued","job":"{result}"}}')


try:
    from fastapi import FastAPI, UploadFile, Form
    from fastapi.responses import JSONResponse

    app = FastAPI()

    @app.post("/v1/tattoo-jobs")
    async def create_job(
        image: UploadFile,
        size_mm: str = Form(...),
        copies: int = Form(1),
        dry_run: bool = Form(False),
    ):
        width_mm, height_mm = (float(x) for x in size_mm.lower().split("x"))
        image_bytes = await image.read()
        pdf_bytes = build_pdf(image_bytes, width_mm, height_mm, copies)

        if dry_run or not TATTOO_PRINTER:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False, dir=tempfile.gettempdir()) as tmp:
                tmp.write(pdf_bytes)
            return JSONResponse({"status": "queued", "job": f"dry-run PDF at {tmp.name}"})

        result = send_to_cups(pdf_bytes, TATTOO_PRINTER)
        return JSONResponse({"status": "queued", "job": result})

except ImportError:
    pass  # fastapi не установлен — доступен только CLI-режим


if __name__ == "__main__":
    main()
