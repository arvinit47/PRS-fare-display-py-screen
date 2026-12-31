"""UTS and PRS serial-frame parsing for the railway fare display."""

from __future__ import annotations

import re
from typing import Any


UTS_CODES: dict[str, tuple[str, str]] = {
    "00": ("Thin Client UTS", "thin_client_uts"),
    "01": ("Source Station", "source_station"),
    "02": ("Destination Station", "destination_station"),
    "03": ("Date", "date"),
    "04": ("Month", "month"),
    "05": ("Adult", "adult"),
    "06": ("Child", "child"),
    "07": ("Type Of Train", "type_of_trian"),
    "08": ("Fare", "fare"),
    "09": ("Class", "class"),
    "10": ("Route/Via", "route_via"),
    "11": ("Distance", "distance"),
    "12": ("Transaction type", "transaction_type"),
    "13": ("To clear Display device", "clear_display_device"),
    "14": ("Cancellation Refund amount", "cancellation_refund_amount"),
}
for _passenger in range(1, 11):
    _base = 15 + (_passenger - 1) * 4
    for _offset, _suffix in enumerate(("name", "gender", "age", "status")):
        UTS_CODES[f"{_base + _offset:02d}"] = (
            f"Passenger {_passenger} {_suffix.title()}",
            f"p{_passenger}_{_suffix}",
        )

UTS_CLASSES = {"II": "Second Class", "I": "First Class", "FC": "First Class", "SL": "Sleeper Class"}
TRAIN_TYPES = {
    "O": ("ORD", "ORDINARY"), "E": ("M/E", "MAIL/EXP"), "S": ("SUP", "SUPERFAST"),
    "T": ("MMT", "MMTS"), "C": ("COM", "COMBINED"), "R": ("RAJ", "RAJDHANI"),
    "D": ("SHT", "SHATABDI"), "M": ("RMT", "RAIL MOTOR"), "H": ("DHI", "DARJILLING HILL"),
    "J": ("JAN", "JAN SHATABDI"), "P": ("PRM", "PREMIUM SPL"),
}
TRANSACTION_TYPES = {
    "SPLC": "SPECIAL CANCEL", "PLAT": "PLATFORM", "NI": "NON-ISSUE", "CANC": "CANCELLATION",
    "ST": "SEASON TICKET", "BPT": "BPT TICKET", "SF": "SUPERFAST TICKET", "JRNY": "JOURNEY",
    "CARD": "I CARD", "MMQT": "MULTIRT MST-QST", "RRTT": "RAIL/TOURIST", "PART": "PARTIAL CANCELLATION",
}
PRS_CODES = {
    "01": "train_no", "02": "day", "03": "month", "04": "from_station", "05": "class",
    "06": "quota", "07": "to_station", "08": "passengers_count", "09": "reserved_upto",
    "10": "boarding_station", "11": "operator_code", "12": "operator_name", "14": "total_fare",
}
PRS_QUOTAS = {
    "GN": "General Quota", "TQ": "Tatkal Quota", "PT": "Premium Tatkal Quota", "SS": "Senior Citizen Quota",
    "LD": "Ladies Quota", "DF": "Defence Quota", "HP": "Physically Handicapped Quota",
    "FT": "Foreign Tourist Quota", "HO": "HQ Quota", "PH": "Parliament House Quota",
    "DP": "Duty Pass Quota", "YU": "Yuva Quota",
}
GENDERS = {"M": "Male", "F": "Female", "T": "Transgender"}
for _passenger in range(1, 11):
    _base = 15 + (_passenger - 1) * 4
    for _offset, _suffix in enumerate(("name", "gender", "age", "status")):
        _key = f"p{_passenger}_{_suffix}"
        PRS_CODES[f"{_base + _offset:02d}"] = _key
        # Some PRS installations send the same fields using binary tags offset by 12.
        PRS_CODES[f"{_base + _offset + 12:02d}"] = _key


def _decode(value: bytes) -> str:
    return value.decode("utf-8", errors="replace").strip()


def _create_uts_value(code: str, data: str) -> Any:
    clean = data[:-1] if data.endswith(":") else data
    if code == "00":
        return {"data": clean}
    if code in {"01", "02", "17", "18", "19", "20"}:
        parts = clean.split(":")
        return {
            "station_code": parts[0] if parts else "",
            "eng_name": parts[1] if len(parts) > 1 else "",
            "hin_name": parts[2] if len(parts) > 2 else "",
        }
    if code == "03":
        return {"dateData": clean}
    if code == "04":
        return {"monthData": clean}
    if code == "05":
        return {"adultData": clean}
    if code == "06":
        return {"childData": clean}
    if code == "07":
        short, description = TRAIN_TYPES.get(clean, (clean, "UNKNOWN"))
        return {"value": short, "description": description}
    if code == "08":
        return {"fareData": clean}
    if code == "09":
        return {"Class": UTS_CLASSES.get(clean, clean)}
    if code == "12":
        return {"transactionType": TRANSACTION_TYPES.get(clean, clean)}
    if code == "13":
        return {"clearDisplay": True}
    if code == "14":
        parts = clean.split(":")
        if len(parts) == 3:
            cancel_code, ticket_type, amount = parts
            return {"code": TRANSACTION_TYPES.get(cancel_code, cancel_code), "type": ticket_type, "amount": amount}
        return {"fareData": clean}
    number = int(code)
    if 15 <= number <= 54:
        return clean
    return {"raw": clean}


def process_uts(raw: str) -> tuple[dict[str, Any], list[Any] | None]:
    """Parse complete UTS '$...^' records from a decoded serial chunk."""
    parsed: dict[str, Any] = {"protocol": "UTS"}
    errors: list[Any] = []
    normalized = raw.replace("\r", "").replace("\n", "")
    frames = re.findall(r"\$[^$^]*?\^", normalized)
    if not frames:
        return parsed, ["no-complete-frames"]

    for frame in frames:
        try:
            frame = re.sub(r"^\${2,}", "$", frame)
            code = frame[1:3]
            if code not in UTS_CODES:
                errors.append({"frame": frame, "code": code, "reason": "unknown-code"})
                continue
            value = _create_uts_value(code, frame[5:-1])
            if value is not None:
                parsed[UTS_CODES[code][1]] = value
        except Exception as exc:  # Keep the display alive when a malformed field arrives.
            errors.append({"frame": frame, "reason": "processing-error", "error": str(exc)})
    return parsed, errors or None


def parse_prs_fields(data: bytes) -> dict[str, str]:
    """Decode tagged PRS field bytes (ASCII '$NN:' or binary tag + ':')."""
    result: dict[str, str] = {}
    current_field: str | None = None
    value = bytearray()
    pos = 0
    while pos < len(data):
        # Text tags such as $06:
        if (pos + 3 < len(data) and data[pos] == 0x24
                and 0x30 <= data[pos + 1] <= 0x39
                and 0x30 <= data[pos + 2] <= 0x39
                and data[pos + 3] == 0x3A):
            if current_field is not None:
                result[current_field] = _decode(bytes(value))
            current_field = data[pos + 1:pos + 3].decode("ascii")
            value.clear()
            pos += 4
            continue
        # Binary tags: byte value followed by ':' (for example 0x01 0x3a).
        if 0x01 <= data[pos] <= 0x3F and pos + 1 < len(data) and data[pos + 1] == 0x3A:
            if current_field is not None:
                result[current_field] = _decode(bytes(value))
            current_field = f"{data[pos]:02d}"
            value.clear()
            pos += 2
            continue
        value.append(data[pos])
        pos += 1
    if current_field is not None:
        result[current_field] = _decode(bytes(value))
    return result


def map_prs_fields(numeric: dict[str, str]) -> dict[str, Any]:
    parsed: dict[str, Any] = {"protocol": "PRS", "type": "journey_details"}
    for code, value in numeric.items():
        key = PRS_CODES.get(code)
        if key:
            if key == "quota":
                parsed[key] = PRS_QUOTAS.get(value, value)
            elif key.endswith("_gender"):
                parsed[key] = GENDERS.get(value, value)
            else:
                parsed[key] = value
        else:
            parsed[f"field_{code}"] = value
    return parsed


class SerialFrameParser:
    """Incremental parser that accepts serial reads split at arbitrary byte offsets."""

    def __init__(self) -> None:
        self.buffer = bytearray()

    def reset(self) -> None:
        self.buffer.clear()

    def feed(self, chunk: bytes) -> list[dict[str, Any]]:
        self.buffer.extend(chunk)
        output: list[dict[str, Any]] = []
        while self.buffer:
            prs_at = self.buffer.find(b"thPRS")
            if prs_at >= 0:
                if prs_at:
                    del self.buffer[:prs_at]
                if len(self.buffer) <= 9:
                    break
                q_at = self.buffer.find(b"Q", len(b"thPRS"))
                if q_at < 0:
                    # A partial header can still be completed by the next serial read.
                    if len(self.buffer) > 64:
                        del self.buffer[:-16]
                    break
                length_end = q_at + 1
                while length_end < len(self.buffer) and 0x30 <= self.buffer[length_end] <= 0x39:
                    length_end += 1
                if length_end == len(self.buffer):
                    break
                digits = bytes(self.buffer[q_at + 1:length_end])
                if not digits:
                    del self.buffer[0]
                    continue
                data_length = int(digits)
                end = length_end + data_length
                if len(self.buffer) < end:
                    break
                #subfunction = chr(self.buffer[9]) if len(self.buffer) > 9 else ""
                subfunction = bytes(self.buffer[prs_at+5:q_at]) if len(self.buffer) > 9 else ""
                print(f"PRS subfunction: {subfunction}")
                payload = bytes(self.buffer[length_end:end])
                if subfunction == b"02111":
                    output.append({"type": "clear-screen"})
                    output.append({"type": "serial-data", "data": map_prs_fields(parse_prs_fields(payload))})
                elif subfunction == b"02112":
                    output.append({"type": "serial-data", "data": {"protocol": "PRS", "type": "qr_code", "qr_url": _decode(payload)}})
                elif subfunction == b"02113":
                    output.append({"type": "serial-data", "data": {"protocol": "PRS", "type": "payment_status", "message": _decode(payload)}})
                del self.buffer[:end]
                continue

            # A complete UTS frame can be handled immediately; retain any partial tail.
            last_end = self.buffer.rfind(b"^")
            if last_end >= 0 and b"$" in self.buffer[:last_end + 1]:
                raw = bytes(self.buffer[:last_end + 1]).decode("utf-8", errors="replace")
                parsed, _errors = process_uts(raw)
                if parsed.get("clear_display_device"):
                    output.append({"type": "clear-screen"})
                elif len(parsed) > 1:
                    output.append({"type": "serial-data", "data": parsed})
                del self.buffer[:last_end + 1]
                continue

            # Bound the pending data if noise or an unrecognized frame is received.
            if len(self.buffer) > 10240:
                self.buffer.clear()
            elif b"$" in self.buffer:
                start = self.buffer.rfind(b"$")
                if start > 0:
                    del self.buffer[:start]
                break
            else:
                # Keep a possible split PRS magic prefix at the end of the chunk.
                keep = min(4, len(self.buffer))
                if keep < len(self.buffer):
                    del self.buffer[:-keep]
                break
        return output

