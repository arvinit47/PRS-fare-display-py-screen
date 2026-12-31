"""Indian Railways fare display, implemented with Pygame and pyserial."""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pygame

try:
    import serial
except ImportError:
    serial = None

try:
    import qrcode
except ImportError:
    qrcode = None

from protocol import SerialFrameParser


ROOT = Path(__file__).resolve().parent
LOGO_PATHS = (
    ROOT / "assets" / "indian-railways-logo.png",
    ROOT / "frontend" / "images" / "indian-railways-logo.png",
)
CONFIG_PATH = ROOT / "config.json"
DEFAULT_SETTINGS: dict[str, Any] = {
    "port": "/dev/ttyUSB0" if sys.platform.startswith("linux") else "COM1",
    "baudRate": 9600,
    "zone": "NCR",
    "station": "NEW DELHI",
    "operator": "ADMIN",
    "operatorCode": "CLIENT",
    "windowNo": "101",
    "shiftNo": "1",
    "message": "Welcome to Indian Railways. Please wait while we process your request.",
}

MAROON = (94, 0, 0)
MAROON_LIGHT = (119, 14, 14)
SILVER = (192, 192, 192)
BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
RED = (237, 43, 47)
MUTED = (112, 112, 112)
GREEN = (45, 135, 71)
BORDER = (218, 218, 218)


def normalize_serial_port(value: Any) -> str:
    port = str(value or "").strip()
    if sys.platform.startswith("linux"):
        if port.upper().startswith("COM"):
            return "/dev/ttyUSB0"
        if port.startswith("tty"):
            return f"/dev/{port}"
    return port


def load_settings() -> dict[str, Any]:
    settings = DEFAULT_SETTINGS.copy()
    try:
        if CONFIG_PATH.exists():
            with CONFIG_PATH.open("r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                settings.update(loaded)
        # Normalize Windows COM names and bare Linux device names on the Pi.
        settings["port"] = normalize_serial_port(settings.get("port", ""))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read {CONFIG_PATH}: {exc}", file=sys.stderr)
    return settings


def save_settings(settings: dict[str, Any]) -> None:
    with CONFIG_PATH.open("w", encoding="utf-8") as handle:
        json.dump(settings, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


class SerialWorker:
    """Background serial reader with settings-aware reconnects."""

    def __init__(self, settings: dict[str, Any], events: queue.Queue[dict[str, Any]]) -> None:
        self.events = events
        self.settings_lock = threading.Lock()
        self.settings = settings.copy()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="serial-reader", daemon=True)
        self.thread.start()

    def update_settings(self, settings: dict[str, Any]) -> None:
        with self.settings_lock:
            self.settings = settings.copy()

    def close(self) -> None:
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=1.5)

    def _snapshot(self) -> dict[str, Any]:
        with self.settings_lock:
            return self.settings.copy()

    def _run(self) -> None:
        active: Any = None
        active_key: tuple[str, int] | None = None
        parser = SerialFrameParser()
        retry_at = 0.0
        last_error = ""

        while not self.stop_event.is_set():
            settings = self._snapshot()
            port_name = normalize_serial_port(settings.get("port", ""))
            try:
                baud_rate = int(settings.get("baudRate", 9600))
            except (TypeError, ValueError):
                baud_rate = 9600
            target = (port_name, baud_rate)

            if active is not None and target != active_key:
                try:
                    active.close()
                except Exception:
                    pass
                active = None
                active_key = None
                parser.reset()
                self.events.put({"type": "serial-status", "status": "disconnected"})
                retry_at = 0.0

            if active is None:
                if serial is None:
                    if last_error != "pyserial is not installed":
                        last_error = "pyserial is not installed; run pip install -r requirements.txt"
                        self.events.put({"type": "serial-error", "message": last_error})
                    self.stop_event.wait(3)
                    continue
                if not port_name:
                    self.events.put({"type": "serial-status", "status": "disconnected"})
                    self.stop_event.wait(1)
                    continue
                if time.monotonic() < retry_at:
                    self.stop_event.wait(min(0.2, retry_at - time.monotonic()))
                    continue
                try:
                    active = serial.Serial(port=port_name, baudrate=baud_rate, timeout=0.2)
                    active_key = target
                    last_error = ""
                    parser.reset()
                    self.events.put({"type": "serial-status", "status": "connected", "port": port_name})
                except Exception as exc:
                    message = str(exc)
                    if message != last_error:
                        self.events.put({"type": "serial-error", "message": message})
                    last_error = message
                    self.events.put({"type": "serial-status", "status": "disconnected"})
                    retry_at = time.monotonic() + 3.0
                    continue

            try:
                chunk = active.read(4096)
                if chunk:
                    self.events.put({"type": "raw-data", "data": chunk.decode("utf-8", errors="replace")})
                    for message in parser.feed(chunk):
                        self.events.put(message)
            except Exception as exc:
                self.events.put({"type": "serial-error", "message": str(exc)})
                try:
                    active.close()
                except Exception:
                    pass
                active = None
                active_key = None
                parser.reset()
                self.events.put({"type": "serial-status", "status": "disconnected"})
                retry_at = time.monotonic() + 3.0

        if active is not None:
            try:
                active.close()
            except Exception:
                pass


class FareDisplay:
    def __init__(self) -> None:
        pygame.init()
        pygame.display.set_caption("Indian Railways | Ticket Information")
        info = pygame.display.Info()
        width = min(max(info.current_w, 1100), 1920)
        height = min(max(info.current_h, 700), 1200)
        self.screen = pygame.display.set_mode((width, height), pygame.RESIZABLE)
        self.clock = pygame.time.Clock()
        self.settings = load_settings()
        self.data: dict[str, Any] = {}
        self.status = "disconnected"
        self.serial_error = ""
        self.page = "dashboard"
        self.fullscreen = False
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self.serial_worker = SerialWorker(self.settings, self.events)
        self.logs: list[tuple[str, str, str]] = []
        self.fields: list[dict[str, Any]] = []
        self.focused: str | None = None
        self.save_message = ""
        self.save_message_until = 0.0
        self.scroll_offset = 0
        self.marquee_offset = 0.0
        self.marquee_text = ""
        self.marquee_surface: pygame.Surface | None = None
        self.logo_scaled_size: tuple[int, int] | None = None
        self.logo_scaled: pygame.Surface | None = None
        self.qr_cache_key: tuple[str, int] | None = None
        self.qr_surface: pygame.Surface | None = None
        self.last_tick = time.monotonic()
        self.logo: pygame.Surface | None = None
        for logo_path in LOGO_PATHS:
            if not logo_path.is_file():
                continue
            try:
                self.logo = pygame.image.load(str(logo_path)).convert_alpha()
                break
            except pygame.error as exc:
                print(f"Could not load railway logo {logo_path}: {exc}", file=sys.stderr)
        self.fonts = self._load_fonts()
        self.text_surface_cache: dict[tuple[int, str, tuple[int, int, int]], pygame.Surface] = {}
        self._layout_settings()

    def _render_text(self, value: str, font: pygame.font.Font,
                     color: tuple[int, int, int]) -> pygame.Surface:
        key = (id(font), value, color)
        rendered = self.text_surface_cache.get(key)
        if rendered is None:
            rendered = font.render(value, True, color)
            if len(self.text_surface_cache) >= 512:
                self.text_surface_cache.pop(next(iter(self.text_surface_cache)))
            self.text_surface_cache[key] = rendered
        return rendered

    def _load_fonts(self) -> dict[str, pygame.font.Font]:
        linux_font_root = Path("/usr/share/fonts/truetype")

        def find(size: int, bold: bool = False, *, hindi: bool = False) -> pygame.font.Font:
            suffix = "Bold" if bold else ""
            file_candidates = []
            if hindi:
                file_candidates.extend([
                    linux_font_root / "noto" / f"NotoSansDevanagari-{suffix or 'Regular'}.ttf",
                    linux_font_root / "noto" / "NotoSansDevanagari-Regular.ttf",
                ])
            file_candidates.extend([
                linux_font_root / "dejavu" / f"DejaVuSans{('-' + suffix) if suffix else ''}.ttf",
                linux_font_root / "liberation2" / f"LiberationSans-{suffix or 'Regular'}.ttf",
                linux_font_root / "liberation" / f"LiberationSans-{suffix or 'Regular'}.ttf",
            ])
            for path in file_candidates:
                if path.is_file():
                    return pygame.font.Font(str(path), size)

            names = (["Noto Sans Devanagari", "Mangal", "Nirmala UI"] if hindi else [])
            names += ["DejaVu Sans", "Liberation Sans", "Arial", "Segoe UI"]
            for name in names:
                path = pygame.font.match_font(name, bold=bold)
                if path:
                    return pygame.font.Font(path, size)
            return pygame.font.Font(None, size)

        return {"title": find(50, True), "large": find(31, True), "medium": find(23, True),
                "small": find(17, True), "tiny": find(14), "dev": find(15), "hindi": find(23, True, hindi=True)}

    def _layout_settings(self) -> None:
        self.fields = [
            {"key": "port", "label": "Serial Port", "kind": "text"},
            {"key": "baudRate", "label": "Baud Rate", "kind": "choice", "choices": ["9600", "115200", "19200", "38400"]},
            {"key": "zone", "label": "Railway Zone", "kind": "text"},
            {"key": "station", "label": "Station Name", "kind": "text"},
            {"key": "operator", "label": "Operator Name", "kind": "text"},
            {"key": "operatorCode", "label": "Operator Code", "kind": "text"},
            {"key": "windowNo", "label": "Window No", "kind": "text"},
            {"key": "shiftNo", "label": "Shift No", "kind": "text"},
            {"key": "message", "label": "Marquee Message", "kind": "text"},
        ]

    def _measure(self) -> tuple[int, int]:
        return self.screen.get_size()

    def _text(self, surface: pygame.Surface, value: Any, rect: pygame.Rect, *, color: tuple[int, int, int] = WHITE,
              font: pygame.font.Font | None = None, align: str = "center", padding: int = 8,
              max_lines: int = 2) -> None:
        text = "" if value is None else str(value)
        if not text:
            return
        font = font or self.fonts["medium"]
        available = max(1, rect.width - padding * 2)
        lines: list[str] = []
        for paragraph in text.splitlines() or [text]:
            current = ""
            for word in paragraph.split():
                attempt = f"{current} {word}".strip()
                if font.size(attempt)[0] <= available or not current:
                    current = attempt
                else:
                    lines.append(current)
                    current = word
            if current or not paragraph:
                lines.append(current)
        if not lines:
            return
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            last = lines[-1]
            while last and font.size(last + "…")[0] > available:
                last = last[:-1]
            lines[-1] = last.rstrip() + "…"
        line_height = font.get_linesize()
        y = rect.centery - (line_height * len(lines)) // 2
        for line in lines:
            rendered = self._render_text(line, font, color)
            if align == "left":
                x = rect.x + padding
            elif align == "right":
                x = rect.right - padding - rendered.get_width()
            else:
                x = rect.centerx - rendered.get_width() // 2
            surface.blit(rendered, (x, y))
            y += line_height

    def _panel(self, rect: pygame.Rect, color: tuple[int, int, int], border: tuple[int, int, int] | None = None) -> None:
        pygame.draw.rect(self.screen, color, rect)
        if border:
            pygame.draw.rect(self.screen, border, rect, max(1, round(self._measure()[1] / 900)))

    def _column_rect(self, x: int, y: int, width: int, height: int, col: int, span: int, *, gap: int = 5) -> pygame.Rect:
        unit = (width - gap * 23) / 24
        left = round(x + col * (unit + gap))
        right = round(x + (col + span) * unit + (col + span - 1) * gap)
        return pygame.Rect(left, y, max(1, right - left), height)

    def _draw_cell(self, col: int, span: int, y: int, height: int, text: Any = "", *, label: bool = False,
                   fare: bool = False, font: pygame.font.Font | None = None, align: str = "center",
                   margin: int = 4, max_lines: int = 2) -> pygame.Rect:
        width, _ = self._measure()
        rect = self._column_rect(margin, y, width - margin * 2, height, col, span)
        bg = WHITE if label else (MAROON if fare else BLACK)
        fg = MAROON if label else WHITE
        self._panel(rect, bg, BORDER if label else (45, 45, 45))
        self._text(self.screen, text, rect, color=fg, font=font or self.fonts["medium"], align=align,
                   padding=max(6, rect.width // 65), max_lines=max_lines)
        return rect

    def _draw_bilingual(self, col: int, span: int, y: int, height: int, english: str, hindi: str = "") -> pygame.Rect:
        width, _ = self._measure()
        rect = self._column_rect(4, y, width - 8, height, col, span)
        self._panel(rect, WHITE, BORDER)
        line_gap = max(1, height // 30)
        eng_font = self.fonts["medium"]
        hin_font = self.fonts["hindi"]
        eng = self._render_text(english, eng_font, MAROON)
        hin = self._render_text(hindi, hin_font, MAROON)
        total = eng.get_height() + (line_gap + hin.get_height() if hindi else 0)
        yy = rect.centery - total // 2
        self.screen.blit(eng, (rect.centerx - eng.get_width() // 2, yy))
        if hindi:
            yy += eng.get_height() + line_gap
            self.screen.blit(hin, (rect.centerx - hin.get_width() // 2, yy))
        return rect

    def _display_values(self) -> dict[str, Any]:
        data = self.data
        is_prs = data.get("protocol") == "PRS"
        if is_prs:
            date = f"{data.get('day', '')}/{data.get('month', '')}" if data.get("day") and data.get("month") else ""
            fare = data.get("total_fare", "")
            source = data.get("from_station", "")
            destination = data.get("to_station", "")
            passengers = data.get("passengers_count", "")
            train = data.get("train_no", "")
            quota = data.get("quota", "")
            ticket_class = data.get("class", "")
            boarding = data.get("boarding_station", "")
            reserved = data.get("reserved_upto", "")
        else:
            date = ""
            if data.get("date") and data.get("month"):
                year = data.get("year", {})
                date = f"{data['date'].get('dateData', '')}/{data['month'].get('monthData', '')}"
                if isinstance(year, dict) and year.get("yearData"):
                    date += f"/{year['yearData']}"
            source_info = data.get("source_station", {})
            dest_info = data.get("destination_station", {})
            source = f"{source_info.get('eng_name', '')} ({source_info.get('station_code', '')})" if source_info else ""
            destination = f"{dest_info.get('eng_name', '')} ({dest_info.get('station_code', '')})" if dest_info else ""
            passengers = data.get("adultData", "")
            train = source_info.get("station_code", "") if source_info else ""
            quota = dest_info.get("station_code", "") if dest_info else ""
            ticket_class = data.get("class", {}).get("Class", "") if isinstance(data.get("class"), dict) else ""
            boarding_info = data.get("type_of_trian", {})
            boarding = f"{boarding_info.get('value', '')} ({boarding_info.get('description', '')})" if boarding_info else ""
            reserved = ""
            fare = data.get("fare", {}).get("fareData", "") if isinstance(data.get("fare"), dict) else ""
            if not fare and isinstance(data.get("thin_client_uts"), dict):
                fare = data["thin_client_uts"].get("data", "")
        return {"source": source, "destination": destination, "train": train, "quota": quota, "date": date,
                "passengers": passengers, "class": ticket_class, "fare": fare, "boarding": boarding,
                "reserved": reserved}

    def _draw_dashboard(self, dt: float) -> None:
        width, height = self._measure()
        self.screen.fill(SILVER)
        header_h = round(height * 0.12)
        pygame.draw.rect(self.screen, WHITE, pygame.Rect(0, 0, width, header_h))
        pygame.draw.rect(self.screen, MAROON, pygame.Rect(0, header_h - max(4, round(height * .005)), width,
                                                          max(4, round(height * .005))))
        title = self.fonts["title"]
        title_text = self._render_text("Ticket Information", title, MAROON)
        self.screen.blit(title_text, (round(width * .025), (header_h - title_text.get_height()) // 2))
        operator_details = self.data.get("operator_details", {})
        operator_code = (self.data.get("operator_code")
                         or (operator_details.get("OperatorCode", "") if isinstance(operator_details, dict) else "")
                         or self.settings.get("operatorCode", ""))
        operator_name = (self.data.get("operator_name")
                         or self.data.get("Operator")
                         or (operator_details.get("Operator", "") if isinstance(operator_details, dict) else "")
                         or self.settings.get("operator", ""))
        code_rect = pygame.Rect(round(width * .65), 0, round(width * .15), header_h)
        self._text(self.screen, f"OPERATOR CODE\n{operator_code}", code_rect, color=MAROON,
                   font=self.fonts["tiny"], max_lines=2)
        if self.logo:
            max_w, max_h = round(width * .18), round(header_h * .84)
            scale = min(max_w / self.logo.get_width(), max_h / self.logo.get_height())
            image_size = (max(1, round(self.logo.get_width() * scale)),
                          max(1, round(self.logo.get_height() * scale)))
            if self.logo_scaled_size != image_size or self.logo_scaled is None:
                self.logo_scaled = pygame.transform.smoothscale(self.logo, image_size)
                self.logo_scaled_size = image_size
            self.screen.blit(self.logo_scaled,
                             (width - max_w - round(width * .025) + (max_w - image_size[0]) // 2,
                              (header_h - image_size[1]) // 2))

        bottom_h = max(42, round(height * .06))
        grid_top = header_h + max(5, round(height * .006))
        grid_bottom = height - bottom_h - max(4, round(height * .005))
        grid_height = grid_bottom - grid_top
        row_gap = max(4, round(height * .006))
        row_h = (grid_height - row_gap * 6) / 7
        rows = [round(grid_top + i * (row_h + row_gap)) for i in range(7)]
        heights = [round(row_h)] * 7
        values = self._display_values()
        # Rows one and two: journey route and train details.
        self._draw_bilingual(0, 4, rows[0], heights[0], "From", "कहाँ से")
        self._draw_cell(4, 8, rows[0], heights[0], values["source"])
        self._draw_bilingual(12, 4, rows[0], heights[0], "To", "कहाँ तक")
        self._draw_cell(16, 8, rows[0], heights[0], values["destination"])
        self._draw_bilingual(0, 4, rows[1], heights[1], "Train No", "गाड़ी संख्या")
        self._draw_cell(4, 8, rows[1], heights[1], values["train"])
        self._draw_bilingual(12, 4, rows[1], heights[1], "Quota", "कोटा")
        self._draw_cell(16, 8, rows[1], heights[1], values["quota"])
        # Row three: date, passenger count, class and fare.
        self._draw_bilingual(0, 4, rows[2], heights[2], "Date", "तारीख")
        self._draw_cell(4, 4, rows[2], heights[2], values["date"])
        self._draw_cell(8, 4, rows[2], heights[2], "PASSENGER\n" + str(values["passengers"]), font=self.fonts["small"])
        self._draw_cell(12, 4, rows[2], heights[2], "CLASS\n" + str(values["class"]), font=self.fonts["small"])
        self._draw_bilingual(16, 4, rows[2], heights[2], "Fare", "भाड़ा")
        self._draw_cell(20, 4, rows[2], heights[2], values["fare"], fare=True, font=self.fonts["large"])
        # Row four: boarding point and reservation details, with the QR panel at right.
        self._draw_cell(0, 5, rows[3], heights[3], "Boarding Point", label=True, font=self.fonts["small"])
        self._draw_cell(5, 5, rows[3], heights[3], values["boarding"])
        self._draw_cell(10, 4, rows[3], heights[3], "Reservation Up To", label=True, font=self.fonts["small"])
        self._draw_cell(14, 4, rows[3], heights[3], values["reserved"])
        # Lower left: passenger table. The final row carries operator and station information.
        table_rect = self._column_rect(4, rows[4], width - 8, round(heights[4] * 2 + row_gap), 0, 14)
        self._draw_passengers(table_rect)
        self._draw_cell(14, 4, rows[4], heights[4], "Payment Mode", label=True, font=self.fonts["small"])
        self._draw_cell(14, 4, rows[5], heights[5], "UPI QR CODE", label=False, font=self.fonts["small"])
        # QR placement spans rows four to six, matching the existing display.
        qr_rect = self._column_rect(4, rows[3], width - 8, rows[5] + heights[5] - rows[3], 18, 6)
        self._panel(qr_rect, WHITE, BORDER)
        self._draw_qr(qr_rect)
        # Operator and station details appear across the final row.
        self._draw_cell(0, 4, rows[6], heights[6], "OPERATOR NAME", label=True, font=self.fonts["small"])
        operator_rect = self._column_rect(4, rows[6], width - 8, heights[6], 4, 12)
        self._panel(operator_rect, BLACK, (45, 45, 45))
        self._text(self.screen, operator_name, operator_rect, font=self.fonts["small"], max_lines=1)
        zone_rect = self._column_rect(4, rows[6], width - 8, heights[6], 16, 8)
        self._panel(zone_rect, WHITE, BORDER)
        self._text(self.screen, f"{self.settings.get('zone', '')}  -  {self.settings.get('station', '')}",
                   zone_rect, color=MAROON, font=self.fonts["small"], max_lines=1)

        marquee_rect = pygame.Rect(0, height - bottom_h, width, bottom_h)
        self._panel(marquee_rect, BLACK)
        message = str(self.settings.get("message", ""))
        marquee_font = self.fonts["large"]
        if self.marquee_text != message or self.marquee_surface is None:
            self.marquee_text = message
            self.marquee_surface = marquee_font.render(message, True, RED)
            self.marquee_offset = 0.0
        message_surf = self.marquee_surface
        marquee_speed = max(30.0, width * 0.055)
        self.marquee_offset += marquee_speed * dt
        cycle = width + message_surf.get_width() + 40
        x = width - (self.marquee_offset % cycle)
        self.screen.set_clip(marquee_rect)
        self.screen.blit(message_surf, (round(x), marquee_rect.centery - message_surf.get_height() // 2))
        if x + message_surf.get_width() < width:
            self.screen.blit(message_surf, (round(x + cycle), marquee_rect.centery - message_surf.get_height() // 2))
        self.screen.set_clip(None)

    def _draw_passengers(self, rect: pygame.Rect) -> None:
        self._panel(rect, BLACK, (45, 45, 45))
        row_h = max(25, rect.height // 8)
        header = pygame.Rect(rect.x, rect.y, rect.width, row_h)
        pygame.draw.rect(self.screen, (34, 34, 34), header)
        columns = [rect.x, rect.x + rect.width * 0.43, rect.x + rect.width * 0.63,
                   rect.x + rect.width * 0.77, rect.right]
        for col in columns[1:-1]:
            pygame.draw.line(self.screen, (58, 58, 58), (round(col), rect.y), (round(col), rect.bottom), 1)
        labels = ("Name", "Gender", "Age", "Status")
        for index, label in enumerate(labels):
            cell = pygame.Rect(round(columns[index]), rect.y, round(columns[index + 1] - columns[index]), row_h)
            self._text(self.screen, label, cell, color=(190, 190, 190), font=self.fonts["small"], align="left", padding=8, max_lines=1)
        passenger_list = []
        for i in range(1, 11):
            name = self.data.get(f"p{i}_name")
            if name:
                passenger_list.append((name, self.data.get(f"p{i}_gender", ""), self.data.get(f"p{i}_age", ""),
                                       self.data.get(f"p{i}_status", "")))
        if not passenger_list:
            self._text(self.screen, "Passenger details will appear here", rect, color=(105, 105, 105),
                       font=self.fonts["small"], max_lines=1)
            return
        self.screen.set_clip(rect)
        for row, passenger in enumerate(passenger_list):
            y = rect.y + row_h * (row + 1)
            row_rect = pygame.Rect(rect.x, y, rect.width, row_h)
            pygame.draw.line(self.screen, (48, 48, 48), (rect.x, y), (rect.right, y), 1)
            for index, value in enumerate(passenger):
                cell = pygame.Rect(round(columns[index]), y, round(columns[index + 1] - columns[index]), row_h)
                self._text(self.screen, value, cell, color=WHITE, font=self.fonts["tiny"], align="left", padding=8, max_lines=1)
        self.screen.set_clip(None)

    def _draw_qr(self, rect: pygame.Rect) -> None:
        value = self.data.get("qr_url")
        payment_message = self.data.get("payment_message")
        if not value and not payment_message:
            return
        if value and qrcode is None:
            self._text(self.screen, value, rect.inflate(-20, -20), color=MAROON, font=self.fonts["tiny"], max_lines=8)
        elif value:
            try:
                side = min(rect.width - 14, rect.height - 14)
                cache_key = (str(value), side)
                if self.qr_cache_key != cache_key or self.qr_surface is None:
                    code = qrcode.QRCode(border=1, box_size=1)
                    code.add_data(str(value))
                    code.make(fit=True)
                    matrix = code.get_matrix()
                    cell = max(1, side // len(matrix))
                    draw_w = cell * len(matrix)
                    cached = pygame.Surface((draw_w, draw_w))
                    cached.fill(WHITE)
                    for row, line in enumerate(matrix):
                        for col, dark in enumerate(line):
                            if dark:
                                pygame.draw.rect(cached, BLACK, (col * cell, row * cell, cell, cell))
                    self.qr_surface = cached
                    self.qr_cache_key = cache_key
                self.screen.blit(self.qr_surface, self.qr_surface.get_rect(center=rect.center))
            except Exception:
                self._text(self.screen, value, rect.inflate(-20, -20), color=MAROON, font=self.fonts["tiny"], max_lines=8)
        if payment_message:
            stripe_h = max(34, self.fonts["small"].get_linesize() + 10)
            stripe = pygame.Rect(rect.x + 3, rect.bottom - stripe_h - 3, rect.width - 6, stripe_h)
            pygame.draw.rect(self.screen, (236, 255, 239), stripe)
            self._text(self.screen, payment_message, stripe, color=GREEN, font=self.fonts["small"], max_lines=2)

    def _draw_settings(self) -> None:
        width, height = self._measure()
        self.screen.fill((232, 232, 232))
        panel_w = min(680, width - 36)
        panel_h = min(height - 36, 800)
        panel = pygame.Rect((width - panel_w) // 2, (height - panel_h) // 2, panel_w, panel_h)
        pygame.draw.rect(self.screen, WHITE, panel, border_radius=8)
        pygame.draw.rect(self.screen, (206, 206, 206), panel, width=1, border_radius=8)
        title = self.fonts["title"].render("Admin Settings", True, MAROON)
        title_rect = title.get_rect(center=(panel.centerx, panel.y + 42))
        self.screen.blit(title, title_rect)
        top = panel.y + 84
        bottom_buttons_h = 92
        available_h = panel.bottom - top - bottom_buttons_h - 16
        item_h = min(72, max(50, available_h // len(self.fields)))
        label_font = self.fonts["small"]
        self._settings_rects = {}
        for index, field in enumerate(self.fields):
            y = top + index * item_h
            label = self._render_text(field["label"], label_font, (48, 48, 48))
            self.screen.blit(label, (panel.x + 28, y + 1))
            box = pygame.Rect(panel.x + 28, y + 24, panel.width - 56, min(38, item_h - 25))
            pygame.draw.rect(self.screen, WHITE, box, border_radius=4)
            pygame.draw.rect(self.screen, MAROON if self.focused == field["key"] else (196, 196, 196), box, 2, border_radius=4)
            val = str(self.settings.get(field["key"], ""))
            self._text(self.screen, val, box, color=(38, 38, 38), font=self.fonts["small"], align="left", padding=10, max_lines=1)
            if field["kind"] == "choice":
                self._text(self.screen, "▼", box, color=MAROON, font=self.fonts["small"], align="right", padding=10, max_lines=1)
            self._settings_rects[field["key"]] = box
        button_y = panel.bottom - 87
        save_rect = pygame.Rect(panel.x + 28, button_y, panel.width - 56, 36)
        back_rect = pygame.Rect(panel.x + 28, button_y + 42, panel.width - 56, 36)
        self._settings_buttons = {"save": save_rect, "back": back_rect}
        pygame.draw.rect(self.screen, MAROON, save_rect, border_radius=5)
        self._text(self.screen, "Save Settings", save_rect, font=self.fonts["small"], max_lines=1)
        pygame.draw.rect(self.screen, (102, 102, 102), back_rect, border_radius=5)
        self._text(self.screen, "Back to Dashboard", back_rect, font=self.fonts["small"], max_lines=1)
        if time.monotonic() < self.save_message_until:
            msg = self.fonts["tiny"].render(self.save_message, True, GREEN if "saved" in self.save_message.lower() else MAROON)
            self.screen.blit(msg, msg.get_rect(center=(panel.centerx, button_y - 10)))

    def _draw_developer(self) -> None:
        width, height = self._measure()
        self.screen.fill((30, 30, 30))
        title = self._render_text("Developer Console", self.fonts["title"], MAROON_LIGHT)
        self.screen.blit(title, (24, 18))
        status_color = GREEN if self.status == "connected" else (244, 67, 54)
        status = self.fonts["medium"].render(f"Status: {self.status}", True, status_color)
        self.screen.blit(status, (28, 82))
        if self.status == "connected":
            port = self.fonts["small"].render(str(self.settings.get("port", "")), True, (175, 175, 175))
            self.screen.blit(port, (status.get_width() + 42, 84))
        log_rect = pygame.Rect(22, 122, width - 44, height - 212)
        pygame.draw.rect(self.screen, BLACK, log_rect)
        pygame.draw.rect(self.screen, (55, 55, 55), log_rect, 1)
        line_h = self.fonts["dev"].get_linesize() + 4
        self.screen.set_clip(log_rect.inflate(-8, -6))
        visible_rows = max(1, log_rect.height // line_h)
        start = max(0, len(self.logs) - visible_rows - self.scroll_offset)
        shown = self.logs[start:start + visible_rows]
        y = log_rect.y + 5
        colors = {"Raw": (33, 150, 243), "Parsed": (76, 175, 80), "Error": (244, 67, 54)}
        for timestamp, kind, value in shown:
            line = f"[{timestamp}] {kind}: {value}"
            surf = self.fonts["dev"].render(line[:400], True, colors.get(kind, (210, 210, 210)))
            self.screen.blit(surf, (log_rect.x + 8, y))
            y += line_h
        self.screen.set_clip(None)
        clear_rect = pygame.Rect(22, height - 70, (width - 54) // 2, 48)
        back_rect = pygame.Rect(clear_rect.right + 10, clear_rect.y, clear_rect.width, clear_rect.height)
        self._dev_buttons = {"clear": clear_rect, "back": back_rect}
        for rect, label in ((clear_rect, "Clear Logs"), (back_rect, "Back to Dashboard")):
            pygame.draw.rect(self.screen, (54, 54, 54), rect, border_radius=4)
            self._text(self.screen, label, rect, font=self.fonts["small"], max_lines=1)

    def _add_log(self, kind: str, value: Any) -> None:
        self.logs.append((datetime.now().strftime("%H:%M:%S"), kind, str(value)))
        self.logs = self.logs[-100:]
        self.scroll_offset = 0

    def _process_messages(self) -> None:
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            kind = event.get("type")
            if kind == "serial-status":
                self.status = event.get("status", "disconnected")
            elif kind == "serial-error":
                self.serial_error = str(event.get("message", ""))
                self._add_log("Error", self.serial_error)
            elif kind == "raw-data":
                self._add_log("Raw", event.get("data", ""))
            elif kind == "serial-data":
                incoming = event.get("data", {})
                if incoming.get("protocol") == "PRS" and incoming.get("type") == "qr_code":
                    amount = parse_qs(urlparse(incoming.get("qr_url", "")).query).get("am", [""])[0]
                    if amount:
                        incoming["total_fare"] = amount
                elif incoming.get("protocol") == "PRS" and incoming.get("type") == "payment_status":
                    incoming["payment_message"] = incoming.get("message", "")
                self.data.update(incoming)
                self._add_log("Parsed", json.dumps(incoming, ensure_ascii=False))
            elif kind == "clear-screen":
                self.data.clear()
                self._add_log("Parsed", "Display cleared")

    def _toggle_fullscreen(self) -> None:
        self.fullscreen = not self.fullscreen
        if self.fullscreen:
            self.screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        else:
            info = pygame.display.Info()
            self.screen = pygame.display.set_mode((min(info.current_w, 1600), min(info.current_h, 900)), pygame.RESIZABLE)
        self._layout_settings()

    def _save(self) -> None:
        try:
            self.settings["port"] = normalize_serial_port(self.settings.get("port", ""))
            try:
                self.settings["baudRate"] = int(self.settings.get("baudRate", 9600))
            except (TypeError, ValueError):
                self.settings["baudRate"] = 9600
            save_settings(self.settings)
            self.serial_worker.update_settings(self.settings)
            self.save_message = "Settings saved successfully!"
        except OSError as exc:
            self.save_message = f"Could not save settings: {exc}"
        self.save_message_until = time.monotonic() + 3.0

    def _handle_text_input(self, event: pygame.event.Event) -> None:
        if not self.focused:
            return
        if event.key == pygame.K_BACKSPACE:
            self.settings[self.focused] = str(self.settings.get(self.focused, ""))[:-1]
        elif event.key == pygame.K_RETURN or event.key == pygame.K_TAB:
            keys = [field["key"] for field in self.fields]
            idx = keys.index(self.focused)
            self.focused = keys[(idx + 1) % len(keys)] if event.key == pygame.K_TAB else None
        elif event.key == pygame.K_ESCAPE:
            self.focused = None
        elif event.unicode and event.unicode.isprintable():
            current = str(self.settings.get(self.focused, ""))
            self.settings[self.focused] = current + event.unicode

    def _handle_mouse(self, pos: tuple[int, int]) -> None:
        if self.page == "settings":
            for field in self.fields:
                rect = self._settings_rects.get(field["key"])
                if rect and rect.collidepoint(pos):
                    self.focused = field["key"]
                    if field["kind"] == "choice":
                        choices = field["choices"]
                        current = str(self.settings.get(field["key"], "9600"))
                        idx = choices.index(current) if current in choices else 0
                        self.settings[field["key"]] = choices[(idx + 1) % len(choices)]
                    return
            if self._settings_buttons["save"].collidepoint(pos):
                self._save()
            elif self._settings_buttons["back"].collidepoint(pos):
                self.page = "dashboard"
                self.focused = None
            else:
                self.focused = None
        elif self.page == "developer":
            if self._dev_buttons["clear"].collidepoint(pos):
                self.logs.clear()
            elif self._dev_buttons["back"].collidepoint(pos):
                self.page = "dashboard"

    def _handle_key(self, event: pygame.event.Event) -> None:
        mods = pygame.key.get_mods()
        if event.key == pygame.K_f and not (mods & pygame.KMOD_CTRL):
            self._toggle_fullscreen()
            return
        if event.key == pygame.K_a and mods & pygame.KMOD_CTRL:
            self.page = "settings"
            self.focused = None
            return
        if event.key == pygame.K_d and mods & pygame.KMOD_CTRL and mods & pygame.KMOD_SHIFT:
            self.page = "developer"
            self.focused = None
            return
        if self.page == "settings":
            if event.key == pygame.K_ESCAPE and not self.focused:
                self.page = "dashboard"
                return
            self._handle_text_input(event)
        elif self.page == "developer":
            if event.key == pygame.K_ESCAPE:
                self.page = "dashboard"
            elif event.key == pygame.K_UP:
                self.scroll_offset = min(len(self.logs), self.scroll_offset + 1)
            elif event.key == pygame.K_DOWN:
                self.scroll_offset = max(0, self.scroll_offset - 1)

    def run(self) -> None:
        running = True
        while running:
            now = time.monotonic()
            dt = min(0.1, now - self.last_tick)
            self.last_tick = now
            self._process_messages()
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                elif event.type == pygame.VIDEORESIZE and not self.fullscreen:
                    self.screen = pygame.display.set_mode(event.size, pygame.RESIZABLE)
                elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    self._handle_mouse(event.pos)
                elif event.type == pygame.MOUSEWHEEL and self.page == "developer":
                    self.scroll_offset = max(0, self.scroll_offset + event.y)
                elif event.type == pygame.KEYDOWN:
                    self._handle_key(event)
            if self.page == "dashboard":
                self._draw_dashboard(dt)
            elif self.page == "settings":
                self._draw_settings()
            else:
                self._draw_developer()
            pygame.display.flip()
            # At 120 updates per second, the time-based marquee advances about half
            # as many pixels per frame while keeping its overall scroll speed.
            self.clock.tick(200)
        self.serial_worker.close()
        pygame.quit()


def main() -> None:
    FareDisplay().run()


if __name__ == "__main__":
    main()

