# NOAA DWML → Signal Output

Tiny Python script to fetch a NOAA DWML XML feed and emit compact signal-focused forecast data (JSON/YAML/XML) while dropping noisy metadata.

## Usage

```bash
python3 noaa_dwml_signal.py \
  --lat 32.9945 \
  --lon -96.6732 \
  --format json \
  --max-hours 72

# Optional: pretty-print output (JSON/XML)
python3 noaa_dwml_signal.py --lat 32.9945 --lon -96.6732 --format json --pretty

# Optional: redirect terminal output to a file
python3 noaa_dwml_signal.py --lat 32.9945 --lon -96.6732 --format json > forecast.signal.json
```

Optional: use `--url` to override the generated NOAA URL.

`--lat` and `--lon` are required.
`--format` supports `json`, `yaml`, `xml` and defaults to `json`.
Output is compact by default; add `--pretty` for pretty-printed output.

## Output shape (JSON/YAML)

```yaml
schema: noaa_dwml_signal_v1
source_url: ...
generated_at: ...
timezone_offset: "-06:00"
location:
  name: ...
  lat: ...
  lon: ...
days:
  -
    day: 2026-02-18
    hours:
      -
        hour: "18:00"
        temperature_f: 53
        precip_probability_pct: 20
        precip_in: 0.01
        humidity_pct: 62
        wind_speed_mph: 11
        wind_gust_mph: 18
        cloud_cover_pct: 74
        summary: Mostly Cloudy
```

## Notes

- The parser intentionally ignores most DWML boilerplate.
- Missing values are omitted from each hourly row.
- `--max-hours` trims long feeds for tighter LLM context windows.
