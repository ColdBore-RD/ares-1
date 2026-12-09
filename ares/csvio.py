"""Decoded flight log as CSV (layout: docs/log-format.md, "CSV").

One row per record, in file order. Raw counts are kept as logged (sensor frame unless the
header says otherwise). The accel_*_g and gyro_*_dps columns are in rocket axes with the
header's calibration offsets removed. A record that failed its check is a "corrupt" row.
"""
import io

from . import logformat as lf

COLUMNS = ["type", "offset", "t_ms", "seq", "state", "flags",
           "ax_raw", "ay_raw", "az_raw", "gx_raw", "gy_raw", "gz_raw",
           "pressure_pa", "temp_c", "vbat_v",
           "accel_x_g", "accel_y_g", "accel_z_g", "gyro_x_dps", "gyro_y_dps", "gyro_z_dps",
           "lat_deg", "lon_deg", "gps_alt_m", "sats", "fix", "hdop", "speed_m_s", "course_deg",
           "reset_reason", "resumed_state", "boot_count", "since_launch_ms", "pad_pressure_pa",
           "utc", "utc_read_t_ms"]
HEADER_KEYS = ["format_version", "fw", "flight_id", "imu_odr_hz", "accel_ug_per_lsb",
               "gyro_udps_per_lsb", "log_rate_hz", "slow_rate_hz", "axes_frame", "baro_osr_p",
               "baro_iir", "baro_rate_hz", "source_flags", "accel_offset", "gyro_offset", "pad_pressure_pa",
               "pad_temp_c_x100"]


def _meta_value(v):
    """Lists are written with spaces between the numbers, so the value holds no comma."""
    return " ".join(str(x) for x in v) if isinstance(v, (tuple, list)) else str(v)


def to_csv(log, vehicle, source=""):
    """CSV text for a decoded log (the result of logformat.decode)."""
    h = {**lf.DEFAULT_HEADER, **log["header"]}
    a_scale = h["accel_ug_per_lsb"] * 1e-6
    g_scale = h["gyro_udps_per_lsb"] * 1e-6
    out = io.StringIO()
    out.write("# ares-1 flight log csv 1\n")
    if source:
        out.write("# source=%s\n" % source)
    out.write("# vehicle=%s\n" % vehicle.id)
    out.write("# has_header=%d\n" % (1 if log["header"] else 0))
    out.write("# truncated_bytes=%d\n" % log["truncated"])
    out.write("# build=%s\n" % (log["header"].get("build") or "unknown"))
    for key in HEADER_KEYS:
        if key in log["header"]:
            out.write("# header.%s=%s\n" % (key, _meta_value(log["header"][key])))
    out.write(",".join(COLUMNS) + "\n")
    for r in log["records"]:
        row = dict.fromkeys(COLUMNS, "")
        row["type"], row["offset"] = r["type"], r["offset"]
        if r["type"] == "data":
            a = [r["accel"][i] - h["accel_offset"][i] for i in range(3)]
            g = [r["gyro"][i] - h["gyro_offset"][i] for i in range(3)]
            if h["axes_frame"] == lf.AXES_SENSOR:
                a, g = vehicle.to_rocket(a), vehicle.to_rocket(g)
            row.update(t_ms=r["t_ms"], seq=r["seq"], state=r["state"], flags=r["flags"],
                       ax_raw=r["accel"][0], ay_raw=r["accel"][1], az_raw=r["accel"][2],
                       gx_raw=r["gyro"][0], gy_raw=r["gyro"][1], gz_raw=r["gyro"][2],
                       pressure_pa=r["pressure_pa"], temp_c="%.2f" % (r["temp_c_x100"] / 100),
                       vbat_v="%.3f" % (r["vbat_mv"] / 1000),
                       accel_x_g="%.3f" % (a[0] * a_scale), accel_y_g="%.3f" % (a[1] * a_scale),
                       accel_z_g="%.3f" % (a[2] * a_scale), gyro_x_dps="%.3f" % (g[0] * g_scale),
                       gyro_y_dps="%.3f" % (g[1] * g_scale), gyro_z_dps="%.3f" % (g[2] * g_scale))
        elif r["type"] == "gps":
            row.update(t_ms=r["t_ms"], seq=r["seq"], lat_deg="%.7f" % (r["lat_e7"] / 1e7),
                       lon_deg="%.7f" % (r["lon_e7"] / 1e7),
                       gps_alt_m="" if r["alt_cm"] == lf.ALT_UNKNOWN else "%.2f" % (r["alt_cm"] / 100),
                       sats=r["sats"], fix=r["fix"], hdop="%.2f" % (r["hdop_x100"] / 100),
                       speed_m_s="%.2f" % (r["speed_cm_s"] / 100),
                       course_deg="%.2f" % (r["course_cdeg"] / 100))
        elif r["type"] == "boot":
            row.update(t_ms=r["t_ms"], reset_reason=r["reset_reason"],
                       resumed_state=r["resumed_state"], boot_count=r["boot_count"],
                       since_launch_ms=r["since_launch_ms"], pad_pressure_pa=r["pad_pressure_pa"])
        elif r["type"] == "time":
            row.update(t_ms=r["t_ms"], utc=lf.utc_text(r), utc_read_t_ms=r["read_t_ms"])
        elif r["type"] == "header":
            continue  # the header is in the "# header." lines
        out.write(",".join(str(row[c]) for c in COLUMNS) + "\n")
    return out.getvalue()
