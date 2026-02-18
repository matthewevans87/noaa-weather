#!/usr/bin/env python3
import argparse
import datetime as dt
import json
from xml.dom import minidom
from urllib.parse import urlencode
import sys
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional


def build_dwml_url(lat: float, lon: float) -> str:
    query = urlencode({"lat": lat, "lon": lon, "FcstType": "digitalDWML"})
    return f"https://forecast.weather.gov/MapClick.php?{query}"


def _safe_text(node: Optional[ET.Element]) -> Optional[str]:
    if node is None or node.text is None:
        return None
    text = node.text.strip()
    return text if text else None


def _parse_iso(value: str) -> Optional[dt.datetime]:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError:
        return None


def _format_offset(value: Optional[dt.timedelta]) -> Optional[str]:
    if value is None:
        return None
    total_minutes = int(value.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    total_minutes = abs(total_minutes)
    hours, minutes = divmod(total_minutes, 60)
    return f"{sign}{hours:02d}:{minutes:02d}"


def _normalize_time_layout(root: ET.Element) -> Dict[str, List[Optional[str]]]:
    layouts: Dict[str, List[Optional[str]]] = {}
    for t in root.findall(".//time-layout"):
        key = _safe_text(t.find("layout-key"))
        if not key:
            continue

        starts: List[Optional[str]] = []
        for st in t.findall("start-valid-time"):
            starts.append(_safe_text(st))
        if starts:
            layouts[key] = starts

    return layouts


def _values_for_param(param_node: ET.Element) -> List[Optional[str]]:
    values: List[Optional[str]] = []
    for v in param_node.findall("value"):
        values.append(_safe_text(v))
    return values


def _node_text_value(node: Optional[ET.Element], default: str = "") -> str:
    text = _safe_text(node)
    return text if text is not None else default


def _pair_by_time(
    time_values: List[Optional[str]],
    raw_values: List[Optional[str]],
    *,
    cast,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for i, t in enumerate(time_values):
        if not t:
            continue
        rv = raw_values[i] if i < len(raw_values) else None
        if rv is None:
            continue
        try:
            out[t] = cast(rv)
        except (ValueError, TypeError):
            continue
    return out


def _collect_hazard_by_time(
    parameters_node: ET.Element, layouts: Dict[str, List[Optional[str]]]
) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for hazards in parameters_node.findall("hazards"):
        tk = hazards.get("time-layout")
        if not tk or tk not in layouts:
            continue
        times = layouts[tk]
        hazard_conditions = hazards.findall("hazard-conditions")
        for i, hc in enumerate(hazard_conditions):
            if i >= len(times):
                continue
            timestamp = times[i]
            if not timestamp:
                continue
            labels: List[str] = []
            for h in hc.findall("hazard"):
                desc = h.get("hazardTextURL") or h.get("phenomena") or h.get("significance")
                if desc:
                    labels.append(desc)
            if labels:
                result[timestamp] = ", ".join(labels)
    return result


def _collect_weather_by_time(
    parameters_node: ET.Element, layouts: Dict[str, List[Optional[str]]]
) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for weather in parameters_node.findall("weather"):
        tk = weather.get("time-layout")
        if not tk or tk not in layouts:
            continue
        times = layouts[tk]
        weather_conditions = weather.findall("weather-conditions")
        for i, wc in enumerate(weather_conditions):
            if i >= len(times):
                continue
            timestamp = times[i]
            if not timestamp:
                continue
            value = wc.get("weather-summary")
            if value:
                result[timestamp] = value
    return result


def extract_signal_payload(xml_text: str, source_url: str) -> Dict[str, Any]:
    root = ET.fromstring(xml_text)

    location_name = _node_text_value(root.find(".//location/description"))
    if not location_name:
        location_name = _node_text_value(root.find(".//location/area-description"))
    point = root.find(".//location/point")
    latitude = point.get("latitude") if point is not None else None
    longitude = point.get("longitude") if point is not None else None

    layouts = _normalize_time_layout(root)

    parameters = root.find(".//parameters")
    if parameters is None:
        raise ValueError("No <parameters> section found in DWML")

    hourly: Dict[str, Dict[str, Any]] = {}

    def ensure_time_bucket(timestamp: str) -> Dict[str, Any]:
        if timestamp not in hourly:
            hourly[timestamp] = {}
        return hourly[timestamp]

    param_specs = [
        ("temperature[@type='hourly']", "temperature_f", int),
        ("precipitation[@type='hourly']", "precip_in", float),
        ("probability-of-precipitation", "precip_probability_pct", int),
        ("humidity[@type='relative']", "humidity_pct", int),
        ("wind-speed[@type='sustained']", "wind_speed_mph", int),
        ("wind-speed[@type='gust']", "wind_gust_mph", int),
        ("cloud-amount", "cloud_cover_pct", int),
    ]

    for query, out_key, caster in param_specs:
        for node in parameters.findall(query):
            tk = node.get("time-layout")
            if not tk or tk not in layouts:
                continue
            times = layouts[tk]
            raw_values = _values_for_param(node)
            paired = _pair_by_time(times, raw_values, cast=caster)
            for timestamp, val in paired.items():
                ensure_time_bucket(timestamp)[out_key] = val

    weather_map = _collect_weather_by_time(parameters, layouts)
    hazard_map = _collect_hazard_by_time(parameters, layouts)

    for timestamp, summary in weather_map.items():
        ensure_time_bucket(timestamp)["summary"] = summary

    for timestamp, hazard in hazard_map.items():
        ensure_time_bucket(timestamp)["hazard"] = hazard

    sorted_times = sorted(hourly.keys(), key=lambda x: (_parse_iso(x) is None, _parse_iso(x), x))
    timezone_offset: Optional[str] = None
    days_index: Dict[str, List[Dict[str, Any]]] = {}

    for t in sorted_times:
        parsed = _parse_iso(t)
        if parsed is not None:
            day_key = parsed.date().isoformat()
            hour_str = f"{parsed.hour:02d}:{parsed.minute:02d}"
            if timezone_offset is None:
                timezone_offset = _format_offset(parsed.utcoffset())
        else:
            day_key = t.split("T", 1)[0]
            time_part = t.split("T", 1)[1] if "T" in t else t
            hour_str = time_part[:5] if len(time_part) >= 5 else time_part

        hour_entry: Dict[str, Any] = {"hour": hour_str}
        hour_entry.update(hourly[t])
        days_index.setdefault(day_key, []).append(hour_entry)

    days = [{"day": day, "hours": days_index[day]} for day in sorted(days_index.keys())]

    generated_at = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()

    # Keep top-level schema minimal and highly predictable for downstream LLM tooling.
    return {
        "schema": "noaa_dwml_signal_v1",
        "source_url": source_url,
        "generated_at": generated_at,
        "timezone_offset": timezone_offset,
        "location": {
            "name": location_name,
            "lat": float(latitude) if latitude else None,
            "lon": float(longitude) if longitude else None,
        },
        "days": days,
    }


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)

    text = str(value)
    if text == "":
        return '""'

    needs_quotes = any(ch in text for ch in [":", "#", "\n", "\t", "- ", "{", "}", "[", "]", ",", "&", "*", "!", "|", ">", "'", '"'])
    if text.strip() != text or needs_quotes:
        escaped = text.replace('"', '\\"')
        return f'"{escaped}"'
    return text


def _dump_yaml(data: Any, indent: int = 0) -> str:
    pad = " " * indent
    if isinstance(data, dict):
        lines: List[str] = []
        for key, value in data.items():
            if isinstance(value, (dict, list)):
                lines.append(f"{pad}{key}:")
                lines.append(_dump_yaml(value, indent + 2))
            else:
                lines.append(f"{pad}{key}: {_yaml_scalar(value)}")
        return "\n".join(lines)

    if isinstance(data, list):
        lines = []
        for item in data:
            if isinstance(item, (dict, list)):
                lines.append(f"{pad}-")
                lines.append(_dump_yaml(item, indent + 2))
            else:
                lines.append(f"{pad}- {_yaml_scalar(item)}")
        return "\n".join(lines)

    return f"{pad}{_yaml_scalar(data)}"


def _payload_to_xml(payload: Dict[str, Any], pretty: bool) -> str:
    root = ET.Element("forecast_signal")
    ET.SubElement(root, "schema").text = str(payload.get("schema", ""))
    ET.SubElement(root, "source_url").text = str(payload.get("source_url", ""))
    ET.SubElement(root, "generated_at").text = str(payload.get("generated_at", ""))

    timezone_offset = payload.get("timezone_offset")
    if timezone_offset is not None:
        ET.SubElement(root, "timezone_offset").text = str(timezone_offset)

    location = payload.get("location", {}) or {}
    location_node = ET.SubElement(root, "location")
    for key in ["name", "lat", "lon"]:
        value = location.get(key)
        if value is not None:
            ET.SubElement(location_node, key).text = str(value)

    days_node = ET.SubElement(root, "days")
    for day_block in payload.get("days", []):
        day_node = ET.SubElement(days_node, "day")
        ET.SubElement(day_node, "date").text = str(day_block.get("day", ""))
        hours_node = ET.SubElement(day_node, "hours")
        for hour_data in day_block.get("hours", []):
            hour_node = ET.SubElement(hours_node, "hour")
            for key, value in hour_data.items():
                if value is not None:
                    ET.SubElement(hour_node, key).text = str(value)

    if pretty:
        compact = ET.tostring(root, encoding="utf-8")
        pretty_xml = minidom.parseString(compact).toprettyxml(indent="  ")
        return pretty_xml

    xml_text = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>' + xml_text + "\n"


def serialize_payload(payload: Dict[str, Any], output_format: str, pretty: bool) -> str:
    fmt = output_format.lower()
    if fmt == "json":
        if pretty:
            return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    if fmt == "yaml":
        return _dump_yaml(payload) + "\n"
    if fmt == "xml":
        return _payload_to_xml(payload, pretty)
    raise ValueError(f"Unsupported format: {output_format}")


def fetch_url(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "noaa-dwml-signal/1.0"})
    with urllib.request.urlopen(req, timeout=30) as response:
        return response.read().decode("utf-8", errors="replace")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch NOAA DWML XML and emit compact signal-only output for LLM use."
    )
    parser.add_argument("--lat", type=float, required=True, help="Latitude")
    parser.add_argument("--lon", type=float, required=True, help="Longitude")
    parser.add_argument(
        "--url",
        default=None,
        help="NOAA DWML URL (optional override; defaults to URL built from --lat/--lon)",
    )
    parser.add_argument(
        "--max-hours",
        type=int,
        default=72,
        help="Max number of hourly records to keep (default: 72)",
    )
    parser.add_argument(
        "--format",
        choices=["json", "yaml", "xml"],
        default="json",
        help="Output format (default: json)",
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Pretty-print output instead of compact mode",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    source_url = args.url if args.url else build_dwml_url(args.lat, args.lon)

    try:
        xml_text = fetch_url(source_url)
        payload = extract_signal_payload(xml_text, source_url)

        if args.max_hours > 0:
            kept = 0
            truncated_days = []
            for day_block in payload["days"]:
                if kept >= args.max_hours:
                    break
                hours = day_block["hours"]
                remaining = args.max_hours - kept
                take = hours[:remaining]
                if take:
                    truncated_days.append({"day": day_block["day"], "hours": take})
                    kept += len(take)
            payload["days"] = truncated_days

        output_text = serialize_payload(payload, args.format, args.pretty)
        print(output_text, end="")

        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
