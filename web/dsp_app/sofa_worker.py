#!/usr/bin/env python3
"""Isolated AES69 SimpleFreeFieldHRIR / SingleRoomSRIR .sofa extractor backed by libmysofa.so.1.

Runs in a fresh isolated subprocess (`python3 -I`) with strict OS resource limits set BEFORE
loading untrusted HDF5/SOFA bytes. Bypasses libmysofa 1.3.3's off-grid fixed-delay interpolation
bug (interpolate.c:110) by reading exact nearest measured HRIR/SRIRs and exact sample delays directly.
"""

import ctypes
import ctypes.util
import json
import math
import os
import sys

try:
    import resource
except ImportError:
    resource = None

import numpy as np

_MAX_SOFA_BYTES = 64 * 1024 * 1024
_MAX_M = 20000
_MAX_N = 131072
_MIN_SR = 44100
_MAX_SR = 384000
_MAX_DUR_SEC = 2.5
_MAX_ANG_ERR_DEG = 15.0
_ANG_ERR_EPS_DEG = 1e-3  # float32 trig rounding tolerance at exact boundary (e.g. +-45 deg queried at +-30 deg)
_SIDE_AZ_MIN_DEG = 1.0
_SIDE_AZ_EPS_DEG = 1e-9  # float64 spherical-to-Cartesian wraparound & listener-rotation projection tolerance at +-1 deg
_MAX_LISTENER_ORIGIN_M = 1e-3
_ORIGIN_TOL_M = float(np.nextafter(np.float32(_MAX_LISTENER_ORIGIN_M), np.float32(1.0)))
_MAX_AXIS_TILT_DEG = 1.0
_MIN_AXIS_COS = math.cos(math.radians(_MAX_AXIS_TILT_DEG))
_MAX_ORTHO_DOT = math.sin(math.radians(_MAX_AXIS_TILT_DEG))
_MAX_ABS_SAMPLE = 16.0
_FRAC_HALF_TAPS = 16  # 33-tap Blackman-windowed sinc fractional delay FIR (group delay = 16)


def N_(text: str) -> str:
    """Only marks a text for translation, which the panel does."""
    return text


class _TextError(ValueError):
    """An error whose text and values are reported apart, so that the panel can translate it."""
    def __init__(self, text: str, **values: str | int | float) -> None:
        super().__init__(text)
        self.values = values


class _MYSOFA_ATTRIBUTE(ctypes.Structure):
    pass


_MYSOFA_ATTRIBUTE._fields_ = [
    ("next", ctypes.POINTER(_MYSOFA_ATTRIBUTE)),
    ("name", ctypes.c_char_p),
    ("value", ctypes.c_char_p),
]


class _MYSOFA_ARRAY(ctypes.Structure):
    _fields_ = [
        ("values", ctypes.POINTER(ctypes.c_float)),
        ("elements", ctypes.c_uint),
        ("attributes", ctypes.POINTER(_MYSOFA_ATTRIBUTE)),
    ]


class _MYSOFA_VARIABLE(ctypes.Structure):
    pass


_MYSOFA_VARIABLE._fields_ = [
    ("next", ctypes.POINTER(_MYSOFA_VARIABLE)),
    ("name", ctypes.c_char_p),
    ("value", ctypes.POINTER(_MYSOFA_ARRAY)),
]


class _MYSOFA_HRTF(ctypes.Structure):
    _fields_ = [
        ("I", ctypes.c_uint),
        ("C", ctypes.c_uint),
        ("R", ctypes.c_uint),
        ("E", ctypes.c_uint),
        ("N", ctypes.c_uint),
        ("M", ctypes.c_uint),
        ("ListenerPosition", _MYSOFA_ARRAY),
        ("ReceiverPosition", _MYSOFA_ARRAY),
        ("SourcePosition", _MYSOFA_ARRAY),
        ("EmitterPosition", _MYSOFA_ARRAY),
        ("ListenerUp", _MYSOFA_ARRAY),
        ("ListenerView", _MYSOFA_ARRAY),
        ("DataIR", _MYSOFA_ARRAY),
        ("DataSamplingRate", _MYSOFA_ARRAY),
        ("DataDelay", _MYSOFA_ARRAY),
        ("attributes", ctypes.POINTER(_MYSOFA_ATTRIBUTE)),
        ("variables", ctypes.POINTER(_MYSOFA_VARIABLE)),
    ]


def _apply_rlimits() -> None:
    if resource is None:
        return
    limits = [
        (resource.RLIMIT_CPU, (15, 15)),
        (resource.RLIMIT_FSIZE, (16 * 1024 * 1024, 16 * 1024 * 1024)),
        (resource.RLIMIT_NOFILE, (32, 32)),
        (resource.RLIMIT_CORE, (0, 0)),
        (resource.RLIMIT_AS, (768 * 1024 * 1024, 768 * 1024 * 1024)),
    ]
    for res_id, lim in limits:
        try:
            cur_soft, cur_hard = resource.getrlimit(res_id)
            soft = min(lim[0], cur_soft) if cur_soft > 0 else lim[0]
            hard = min(lim[1], cur_hard) if cur_hard > 0 else lim[1]
            if soft > hard:
                soft = hard
            resource.setrlimit(res_id, (soft, hard))
        except (OSError, ValueError):
            pass


def _load_libmysofa() -> ctypes.CDLL:
    cands = [
        *([os.path.join(os.environ["HIFI_DSP_LIB"], "libmysofa.so.1")] if os.environ.get("HIFI_DSP_LIB") else []),
        "/lib/x86_64-linux-gnu/libmysofa.so.1",
        "/usr/lib/x86_64-linux-gnu/libmysofa.so.1",
        ctypes.util.find_library("mysofa") or "libmysofa.so.1",
    ]
    last_err = None
    for path in cands:
        try:
            lib = ctypes.CDLL(path)
            break
        except OSError as exc:
            last_err = exc
    else:
        raise _TextError(N_("libmysofa shared library not found: {error}"), error=str(last_err))

    lib.mysofa_getversion.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
    lib.mysofa_getversion.restype = None
    maj, minv, pat = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
    lib.mysofa_getversion(ctypes.byref(maj), ctypes.byref(minv), ctypes.byref(pat))
    if maj.value != 1 or minv.value < 3:
        raise _TextError(N_("Unsupported libmysofa version: {major}.{minor}.{patch}"), major=maj.value, minor=minv.value, patch=pat.value)

    lib.mysofa_load.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
    lib.mysofa_load.restype = ctypes.POINTER(_MYSOFA_HRTF)
    lib.mysofa_check.argtypes = [ctypes.POINTER(_MYSOFA_HRTF)]
    lib.mysofa_check.restype = ctypes.c_int
    lib.mysofa_free.argtypes = [ctypes.POINTER(_MYSOFA_HRTF)]
    lib.mysofa_free.restype = None
    lib.mysofa_getAttribute.argtypes = [ctypes.POINTER(_MYSOFA_ATTRIBUTE), ctypes.c_char_p]
    lib.mysofa_getAttribute.restype = ctypes.c_char_p
    return lib


def _fmt_exceed_pair(val: float, limit: float) -> tuple[str, str]:
    """Format val > limit with enough precision that both strings never collapse to equal text."""
    for prec in (10, 17):
        v_s = f"{val:.{prec}g}"
        l_s = f"{limit:.{prec}g}"
        if v_s != l_s:
            return v_s, l_s
    return repr(val), repr(limit)


def _copy_float_array(arr: _MYSOFA_ARRAY, expected_len: int) -> np.ndarray:
    if expected_len <= 0 or arr.elements != expected_len or not arr.values:
        raise _TextError(N_("Unexpected SOFA array length (expected {expected}, found {actual})"), expected=expected_len, actual=arr.elements)
    buf = np.ctypeslib.as_array(arr.values, shape=(expected_len,)).astype(np.float64, copy=True)
    if not np.all(np.isfinite(buf)):
        raise ValueError(N_("SOFA data contains non-finite values (NaN/Inf)"))
    return buf


def _get_attr(lib: ctypes.CDLL, arr: _MYSOFA_ARRAY, key: bytes) -> str | None:
    raw = lib.mysofa_getAttribute(arr.attributes, key)
    if raw is None:
        return None
    return raw.decode("utf-8", errors="replace").strip()


def _require_dim_list(
    lib: ctypes.CDLL,
    arr: _MYSOFA_ARRAY,
    name: str,
    allowed_dims: tuple[str, ...],
    *,
    required: bool = True,
) -> str | None:
    raw = _get_attr(lib, arr, b"DIMENSION_LIST")
    if raw is None or raw == "":
        if required:
            raise _TextError(N_("SOFA {field} is missing the DIMENSION_LIST attribute"), field=name)
        return None
    norm = ",".join(part.strip() for part in raw.split(","))
    if norm not in allowed_dims:
        raise _TextError(
            N_("Unsupported SOFA {field} dimension order ({dims}); only {allowed} is supported"),
            field=name, dims=raw, allowed=" / ".join(allowed_dims),
        )
    return norm


def _allowed_im_dims(m_count: int, els: int, unit_els: int, i_dim: str, m_dim: str, name: str) -> tuple[str, ...]:
    if els not in (unit_els, m_count * unit_els):
        raise _TextError(N_("Unsupported SOFA {field} length ({length})"), field=name, length=els)
    if m_count == 1:
        return (i_dim, m_dim)
    return (i_dim,) if els == unit_els else (m_dim,)


def _validate_coord_attrs(
    lib: ctypes.CDLL,
    arr: _MYSOFA_ARRAY,
    name: str,
    *,
    inherit_type: str | None = None,
    inherit_units: str | None = None,
) -> tuple[str, str]:
    typ_raw = _get_attr(lib, arr, b"Type")
    units_raw = _get_attr(lib, arr, b"Units")
    if typ_raw is None and units_raw is None and inherit_type is not None and inherit_units is not None:
        return inherit_type, inherit_units
    if typ_raw is None or typ_raw == "":
        raise _TextError(N_("SOFA {field} is missing the Type coordinate attribute"), field=name)
    if typ_raw not in ("cartesian", "spherical"):
        raise _TextError(N_("Unsupported SOFA {field} coordinate type ({type})"), field=name, type=typ_raw)
    if units_raw is None or units_raw == "":
        raise _TextError(N_("SOFA {field} is missing the Units attribute"), field=name)
    parts = [p for p in units_raw.lower().replace(",", " ").split() if p]
    if typ_raw == "cartesian":
        if not (len(parts) in (1, 3) and all(p in ("metre", "meter") for p in parts)):
            raise _TextError(N_("Unsupported SOFA {field} Cartesian units ({units}); only metre is supported"), field=name, units=units_raw)
    else:
        if not (len(parts) == 3 and parts[0] == "degree" and parts[1] == "degree" and parts[2] in ("metre", "meter")):
            raise _TextError(N_("Unsupported SOFA {field} spherical units ({units}); only degree, degree, metre is supported"), field=name, units=units_raw)
    return typ_raw, units_raw


def _coords_mc_to_cartesian(raw: np.ndarray, coord_type: str, name: str, *, allow_zero_r: bool) -> np.ndarray:
    if coord_type == "cartesian":
        return raw
    az = np.radians(raw[:, 0])
    el = np.radians(raw[:, 1])
    r = raw[:, 2]
    if allow_zero_r:
        if not np.all(r >= 0.0):
            raise _TextError(N_("SOFA {field} spherical coordinates contain a negative radius"), field=name)
    elif not np.all(r > 0.0):
        raise _TextError(N_("SOFA {field} spherical coordinates contain a non-positive radius"), field=name)
    cos_el = np.cos(el)
    return np.column_stack((r * cos_el * np.cos(az), r * cos_el * np.sin(az), r * np.sin(el)))


def _coords_rcm_to_cartesian(raw: np.ndarray, coord_type: str, name: str, *, allow_zero_r: bool) -> np.ndarray:
    if coord_type == "cartesian":
        return raw
    az = np.radians(raw[:, 0, :])
    el = np.radians(raw[:, 1, :])
    r = raw[:, 2, :]
    if allow_zero_r:
        if not np.all(r >= 0.0):
            raise _TextError(N_("SOFA {field} spherical coordinates contain a negative radius"), field=name)
    elif not np.all(r > 0.0):
        raise _TextError(N_("SOFA {field} spherical coordinates contain a non-positive radius"), field=name)
    cos_el = np.cos(el)
    return np.stack((r * cos_el * np.cos(az), r * cos_el * np.sin(az), r * np.sin(el)), axis=1)


def _apply_fractional_delay(ir: np.ndarray, delay_samples: float, out_len: int) -> np.ndarray:
    """Shift 1-D IR by non-negative fractional delay_samples using symmetric 33-tap Blackman-sinc."""
    int_d = int(round(delay_samples))
    frac = delay_samples - float(int_d)
    if abs(frac) < 1e-9:
        out = np.zeros(out_len, dtype=np.float64)
        start = int_d + _FRAC_HALF_TAPS
        n_copy = min(len(ir), out_len - start)
        if n_copy > 0:
            out[start : start + n_copy] = ir[:n_copy]
        return out
    k = np.arange(-_FRAC_HALF_TAPS, _FRAC_HALF_TAPS + 1, dtype=np.float64)
    x = k - frac
    u = x / float(_FRAC_HALF_TAPS + 1)
    win = np.where(np.abs(u) < 1.0, 0.42 + 0.5 * np.cos(math.pi * u) + 0.08 * np.cos(2.0 * math.pi * u), 0.0)
    h = np.sinc(x) * win
    h_sum = float(np.sum(h))
    if abs(h_sum) > 1e-12:
        h /= h_sum
    conv = np.convolve(ir, h, mode="full")
    out = np.zeros(out_len, dtype=np.float64)
    n_copy = min(len(conv), out_len - int_d)
    if n_copy > 0:
        out[int_d : int_d + n_copy] = conv[:n_copy]
    return out


def _extract_sofa(sofa_path: str, out_f32_path: str, angle_deg: float) -> dict:
    if not (15.0 <= angle_deg <= 45.0):
        raise ValueError(N_("SOFA single-side azimuth must be between 15° and 45°"))
    st = os.lstat(sofa_path)
    if st.st_size <= 0 or st.st_size > _MAX_SOFA_BYTES:
        raise ValueError(N_("Invalid SOFA file size (maximum 64 MiB)"))

    lib = _load_libmysofa()
    err = ctypes.c_int(0)
    hrtf_ptr = lib.mysofa_load(sofa_path.encode("utf-8"), ctypes.byref(err))
    if not hrtf_ptr or err.value != 0:
        raise _TextError(N_("Cannot read SOFA file (libmysofa error code {code})"), code=err.value)

    try:
        h = hrtf_ptr.contents
        conv_raw = lib.mysofa_getAttribute(h.attributes, b"SOFAConventions")
        conv = conv_raw.decode("utf-8", errors="replace").strip() if conv_raw else ""
        if conv == "SimpleFreeFieldHRIR":
            chk = lib.mysofa_check(hrtf_ptr)
            if chk != 0:
                raise _TextError(N_("SOFA file failed AES69 SimpleFreeFieldHRIR validation (error code {code})"), code=chk)
        elif conv == "SingleRoomSRIR":
            # libmysofa 1.3.x check.c hardcodes SimpleFreeFieldHRIR; enforce mandatory AES69 attributes here.
            std_raw = lib.mysofa_getAttribute(h.attributes, b"Conventions")
            std_conv = std_raw.decode("utf-8", errors="replace").strip() if std_raw else ""
            if std_conv != "SOFA":
                if not std_conv:
                    raise ValueError(N_("SOFA global Conventions attribute is missing or invalid (empty)"))
                raise _TextError(N_("SOFA global Conventions attribute is missing or invalid (found {value})"), value=std_conv)
            dtype_raw = lib.mysofa_getAttribute(h.attributes, b"DataType")
            dtype = dtype_raw.decode("utf-8", errors="replace").strip() if dtype_raw else ""
            if dtype != "FIR":
                if not dtype:
                    raise ValueError(N_("Only FIR SingleRoomSRIR data is supported (DataType is empty)"))
                raise _TextError(N_("Only FIR SingleRoomSRIR data is supported (DataType is {type})"), type=dtype)
        elif conv:
            raise _TextError(N_("Only SimpleFreeFieldHRIR or SingleRoomSRIR conventions are supported (found {convention})"), convention=conv)
        else:
            raise ValueError(N_("Only SimpleFreeFieldHRIR or SingleRoomSRIR conventions are supported (unknown)"))

        if h.I != 1 or h.C != 3 or h.R != 2 or h.E != 1:
            raise _TextError(N_("Unsupported SOFA dimensions (I={i}, C={c}, R={r}, E={e})"), i=h.I, c=h.C, r=h.R, e=h.E)
        if not (1 <= h.M <= _MAX_M) or not (1 <= h.N <= _MAX_N):
            raise _TextError(N_("SOFA measurement count or impulse length exceeds limits (M={m}, N={n})"), m=h.M, n=h.N)

        strict_srir = conv == "SingleRoomSRIR"
        m_cnt = int(h.M)
        n_cnt = int(h.N)

        _require_dim_list(
            lib,
            h.DataSamplingRate,
            "Data.SamplingRate",
            ("I", "M") if m_cnt == 1 else ("I",),
            required=strict_srir,
        )
        sr_units = _get_attr(lib, h.DataSamplingRate, b"Units")
        if strict_srir and (sr_units is None or sr_units == ""):
            raise ValueError(N_("SOFA Data.SamplingRate is missing the Units attribute"))
        if sr_units is not None and sr_units != "":
            if sr_units.lower() not in ("hertz", "hz"):
                raise _TextError(N_("Unsupported SOFA sample rate units ({units}); only hertz is supported"), units=sr_units)

        sr_arr = _copy_float_array(h.DataSamplingRate, 1)
        sr_f = float(sr_arr[0])
        sr = int(round(sr_f))
        if abs(sr_f - sr) > 1e-3 or not (_MIN_SR <= sr <= _MAX_SR):
            raise _TextError(
                N_("SOFA sample rate is outside the supported range [{low}, {high}] Hz (found {rate})"),
                low=_MIN_SR, high=_MAX_SR, rate=f"{sr_f:g}",
            )

        # Validate Data.IR and Data.Delay dimension order & units BEFORE any coordinate transform or reshape
        if int(h.DataIR.elements) != m_cnt * 2 * n_cnt:
            raise _TextError(
                N_("Unexpected SOFA Data.IR length (expected {expected}, found {actual})"),
                expected=m_cnt * 2 * n_cnt, actual=h.DataIR.elements,
            )
        _require_dim_list(lib, h.DataIR, "Data.IR", ("M,R,N",), required=strict_srir)

        del_els = int(h.DataDelay.elements)
        if del_els > 0:
            del_allowed = _allowed_im_dims(m_cnt, del_els, 2, "I,R", "M,R", "Data.Delay")
            _require_dim_list(lib, h.DataDelay, "Data.Delay", del_allowed, required=strict_srir)
        del_units = _get_attr(lib, h.DataDelay, b"Units")
        if del_units is not None and del_units != "":
            if del_units.lower() not in ("sample", "samples"):
                raise _TextError(N_("Unsupported SOFA Data.Delay units ({units}); only samples is supported"), units=del_units)

        # Validate mandatory geometry presence, DIMENSION_LIST, Type, Units and values BEFORE local-frame coordinate transform
        if int(h.SourcePosition.elements) == 0:
            raise ValueError(N_("SOFA file is missing required SourcePosition coordinates"))
        if strict_srir:
            for req_name in ("ListenerPosition", "ListenerView", "ListenerUp", "ReceiverPosition"):
                if int(getattr(h, req_name).elements) == 0:
                    raise _TextError(N_("SOFA file is missing required {field} geometry"), field=req_name)

        lp_rows: np.ndarray | None = None
        if int(h.ListenerPosition.elements) > 0:
            lp_els = int(h.ListenerPosition.elements)
            lp_allowed = _allowed_im_dims(m_cnt, lp_els, 3, "I,C", "M,C", "ListenerPosition")
            _require_dim_list(lib, h.ListenerPosition, "ListenerPosition", lp_allowed, required=strict_srir)
            lp_type, _ = _validate_coord_attrs(lib, h.ListenerPosition, "ListenerPosition")
            lp_raw = _copy_float_array(h.ListenerPosition, lp_els).reshape(-1, 3)
            lp_rows = _coords_mc_to_cartesian(lp_raw, lp_type, "ListenerPosition", allow_zero_r=True)
            lp_norms = np.linalg.norm(lp_rows, axis=1)
            if not np.all(lp_norms <= _ORIGIN_TOL_M):
                v_s, tol_s = _fmt_exceed_pair(float(np.max(lp_norms)), _ORIGIN_TOL_M)
                raise _TextError(
                    N_("Non-origin listener position is not supported (ListenerPosition norm {value} m > {tolerance} m; limit {limit} m)"),
                    value=v_s, tolerance=tol_s, limit=f"{_MAX_LISTENER_ORIGIN_M:g}",
                )

        lv_type: str | None = None
        lv_units: str | None = None
        lv_u: np.ndarray | None = None
        if int(h.ListenerView.elements) > 0:
            lv_els = int(h.ListenerView.elements)
            lv_allowed = _allowed_im_dims(m_cnt, lv_els, 3, "I,C", "M,C", "ListenerView")
            _require_dim_list(lib, h.ListenerView, "ListenerView", lv_allowed, required=strict_srir)
            lv_type, lv_units = _validate_coord_attrs(lib, h.ListenerView, "ListenerView")
            lv_raw = _copy_float_array(h.ListenerView, lv_els).reshape(-1, 3)
            lv_rows = _coords_mc_to_cartesian(lv_raw, lv_type, "ListenerView", allow_zero_r=False)
            lv_n = np.linalg.norm(lv_rows, axis=1)
            if not np.all(lv_n > 1e-6):
                raise ValueError(N_("Non-standard listener orientation is not supported (ListenerView is a zero vector)"))
            lv_u = lv_rows / lv_n[:, None]
            if not np.all(lv_u[:, 0] >= _MIN_AXIS_COS):
                raise _TextError(N_("Non-standard listener orientation is not supported (ListenerView deviates from +X by more than {limit}°)"), limit=f"{_MAX_AXIS_TILT_DEG:g}")

        lu_u: np.ndarray | None = None
        if int(h.ListenerUp.elements) > 0:
            lu_els = int(h.ListenerUp.elements)
            lu_allowed = _allowed_im_dims(m_cnt, lu_els, 3, "I,C", "M,C", "ListenerUp")
            _require_dim_list(lib, h.ListenerUp, "ListenerUp", lu_allowed, required=strict_srir)
            lu_type, _ = _validate_coord_attrs(
                lib,
                h.ListenerUp,
                "ListenerUp",
                inherit_type=lv_type,
                inherit_units=lv_units,
            )
            lu_raw = _copy_float_array(h.ListenerUp, lu_els).reshape(-1, 3)
            lu_rows = _coords_mc_to_cartesian(lu_raw, lu_type, "ListenerUp", allow_zero_r=False)
            lu_n = np.linalg.norm(lu_rows, axis=1)
            if not np.all(lu_n > 1e-6):
                raise ValueError(N_("Non-standard listener up axis is not supported (ListenerUp is a zero vector)"))
            lu_u = lu_rows / lu_n[:, None]
            if not np.all(lu_u[:, 2] >= _MIN_AXIS_COS):
                raise _TextError(N_("Non-standard listener up axis is not supported (ListenerUp deviates from +Z by more than {limit}°)"), limit=f"{_MAX_AXIS_TILT_DEG:g}")
            if lv_u is not None:
                n_rows = max(len(lv_u), len(lu_u))
                lv_chk = np.broadcast_to(lv_u, (n_rows, 3))
                lu_chk = np.broadcast_to(lu_u, (n_rows, 3))
                if not np.all(np.abs(np.sum(lv_chk * lu_chk, axis=1)) <= _MAX_ORTHO_DOT):
                    raise ValueError(N_("SOFA ListenerView and ListenerUp are not orthogonal"))

        if int(h.ReceiverPosition.elements) > 0:
            rp_els = int(h.ReceiverPosition.elements)
            rp_allowed = _allowed_im_dims(m_cnt, rp_els, 6, "R,C,I", "R,C,M", "ReceiverPosition")
            _require_dim_list(lib, h.ReceiverPosition, "ReceiverPosition", rp_allowed, required=strict_srir)
            rp_type, _ = _validate_coord_attrs(lib, h.ReceiverPosition, "ReceiverPosition")
            rp_raw = _copy_float_array(h.ReceiverPosition, rp_els).reshape(2, 3, -1)
            rp_cart = _coords_rcm_to_cartesian(rp_raw, rp_type, "ReceiverPosition", allow_zero_r=False)
            if not np.all((rp_cart[0, 1, :] > 0.0) & (rp_cart[1, 1, :] < 0.0)):
                raise ValueError(N_("SOFA receiver coordinates do not follow left ear (+Y) / right ear (-Y) order"))

        if int(h.EmitterPosition.elements) > 0:
            ep_els = int(h.EmitterPosition.elements)
            ep_allowed = _allowed_im_dims(m_cnt, ep_els, 3, "E,C,I", "E,C,M", "EmitterPosition")
            _require_dim_list(lib, h.EmitterPosition, "EmitterPosition", ep_allowed, required=strict_srir)
            ep_type, _ = _validate_coord_attrs(lib, h.EmitterPosition, "EmitterPosition")
            ep_raw = _copy_float_array(h.EmitterPosition, ep_els).reshape(1, 3, -1)
            ep_cart = _coords_rcm_to_cartesian(ep_raw, ep_type, "EmitterPosition", allow_zero_r=True)
            ep_norms = np.linalg.norm(ep_cart[0], axis=0)
            if not np.all(ep_norms <= _ORIGIN_TOL_M):
                v_s, tol_s = _fmt_exceed_pair(float(np.max(ep_norms)), _ORIGIN_TOL_M)
                raise _TextError(
                    N_("Non-zero emitter offset is not supported (EmitterPosition norm {value} m > {tolerance} m; limit {limit} m)"),
                    value=v_s, tolerance=tol_s, limit=f"{_MAX_LISTENER_ORIGIN_M:g}",
                )

        if int(h.SourcePosition.elements) != m_cnt * 3:
            raise _TextError(N_("Unsupported SOFA SourcePosition length ({length})"), length=h.SourcePosition.elements)
        _require_dim_list(lib, h.SourcePosition, "SourcePosition", ("M,C",), required=strict_srir)
        sp_type, _ = _validate_coord_attrs(lib, h.SourcePosition, "SourcePosition")
        sp_raw = _copy_float_array(h.SourcePosition, m_cnt * 3).reshape(m_cnt, 3)
        if sp_type == "spherical" and not np.all(sp_raw[:, 2] > 1e-4):
            raise ValueError(N_("SOFA SourcePosition contains a measurement with zero or negative distance"))
        src_pos = _coords_mc_to_cartesian(sp_raw, sp_type, "SourcePosition", allow_zero_r=False)
        if not np.all(np.linalg.norm(src_pos, axis=1) > 1e-4):
            raise ValueError(N_("SOFA SourcePosition contains a measurement with zero distance"))

        # Transform global SourcePosition into each measurement's right-handed listener-local frame
        lp_b = (
            np.zeros((m_cnt, 3), dtype=np.float64)
            if lp_rows is None
            else np.broadcast_to(lp_rows, (m_cnt, 3))
        )
        lv_b = (
            np.broadcast_to(np.array([[1.0, 0.0, 0.0]], dtype=np.float64), (m_cnt, 3))
            if lv_u is None
            else np.broadcast_to(lv_u, (m_cnt, 3))
        )
        lu_b = (
            np.broadcast_to(np.array([[0.0, 0.0, 1.0]], dtype=np.float64), (m_cnt, 3))
            if lu_u is None
            else np.broadcast_to(lu_u, (m_cnt, 3))
        )
        left_raw = np.cross(lu_b, lv_b)
        left_n = np.linalg.norm(left_raw, axis=1)
        if not np.all(left_n > 1e-6):
            raise ValueError(N_("SOFA listener coordinate frame is degenerate (ListenerView and ListenerUp are collinear)"))
        left_u = left_raw / left_n[:, None]
        up_u = np.cross(lv_b, left_u)

        rel = src_pos - lp_b
        radii = np.linalg.norm(rel, axis=1)
        if not np.all(radii > 1e-4):
            raise ValueError(N_("SOFA source and listener positions coincide or are too close (<= 0.1 mm)"))
        local_pos = np.stack(
            [
                np.sum(rel * lv_b, axis=1),
                np.sum(rel * left_u, axis=1),
                np.sum(rel * up_u, axis=1),
            ],
            axis=1,
        )
        local_u = local_pos / radii[:, None]

        # Median radius of horizontal-plane (|z/r| < 0.25) sources in listener-local frame for multi-radius tie-breaking
        horiz_mask = np.abs(local_u[:, 2]) < 0.25
        ref_r = float(np.median(radii[horiz_mask])) if np.any(horiz_mask) else float(np.median(radii))
        local_az_deg = np.degrees(np.arctan2(local_pos[:, 1], local_pos[:, 0]))
        max_ang_err = _MAX_ANG_ERR_DEG + _ANG_ERR_EPS_DEG
        side_az_thresh = _SIDE_AZ_MIN_DEG + _SIDE_AZ_EPS_DEG

        def _query_dir(az_deg: float) -> tuple[int, float, float]:
            rad = math.radians(az_deg)
            q_u = np.array([math.cos(rad), math.sin(rad), 0.0], dtype=np.float64)
            cross_n = np.linalg.norm(np.cross(local_u, q_u), axis=1)
            ang_errs = np.degrees(np.arctan2(cross_n, local_u @ q_u))
            if az_deg > 0.0:
                side_mask = (local_az_deg > side_az_thresh) & (local_pos[:, 1] > 0.0)
            else:
                side_mask = (local_az_deg < -side_az_thresh) & (local_pos[:, 1] < 0.0)
            if not np.any(side_mask):
                raise ValueError(N_("SOFA file lacks distinct symmetric left/right horizontal-plane measurements (sources cannot coincide or lie on the same side)"))
            elig = np.flatnonzero(side_mask & (ang_errs <= max_ang_err))
            if len(elig) == 0:
                best_err = float(np.min(ang_errs[side_mask]))
                raise _TextError(
                    N_("SOFA file lacks horizontal-plane measurements near ±{angle}° (nearest deviation {deviation}°)"),
                    angle=f"{abs(az_deg):.0f}", deviation=f"{best_err:.1f}",
                )
            min_ang = float(np.min(ang_errs[elig]))
            cands = elig[ang_errs[elig] <= min_ang + 1e-5]
            if len(cands) == 1:
                idx = int(cands[0])
            else:
                # Within 1e-5 deg float32 directional equivalence, prefer the primary shell closest to ref_r;
                # within the same-shell tolerance (relative to the larger of ref_r and the nearest candidate radius) (absorbs float32 SourcePosition radius rounding
                # at arbitrary sphere radii while still distinguishing genuine multi-radius shells), pick smallest angular error.
                r_diffs = np.abs(radii[cands] - ref_r)
                min_r_diff = float(np.min(r_diffs))
                r_tol = max(1e-6, 1e-6 * max(ref_r, float(np.min(radii[cands]))))
                best_r = cands[r_diffs <= min_r_diff + r_tol]
                idx = int(best_r[int(np.argmin(ang_errs[best_r]))])
            return idx, float(local_az_deg[idx]), float(ang_errs[idx])

        l_idx, l_az, l_err = _query_dir(+angle_deg)
        r_idx, r_az, r_err = _query_dir(-angle_deg)
        if (
            l_idx == r_idx
            or not (l_az > side_az_thresh and float(local_pos[l_idx, 1]) > 0.0)
            or not (r_az < -side_az_thresh and float(local_pos[r_idx, 1]) < 0.0)
        ):
            raise ValueError(N_("SOFA file lacks distinct symmetric left/right horizontal-plane measurements (sources cannot coincide or lie on the same side)"))

        ir_all = _copy_float_array(h.DataIR, m_cnt * 2 * n_cnt).reshape(m_cnt, 2, n_cnt)
        # Source-major 4-ch order matching brir_convolver.hpp: [LL, LR, RL, RR]
        raw_irs = [ir_all[l_idx, 0], ir_all[l_idx, 1], ir_all[r_idx, 0], ir_all[r_idx, 1]]

        # Read Data.Delay directly in samples at native Fs (immune to libmysofa interpolate.c:110 bug!)
        if del_els == 0 or not h.DataDelay.values:
            delays = [0.0, 0.0, 0.0, 0.0]
        elif del_els == 2:
            d2 = _copy_float_array(h.DataDelay, 2)
            delays = [float(d2[0]), float(d2[1]), float(d2[0]), float(d2[1])]
        else:
            dm = _copy_float_array(h.DataDelay, m_cnt * 2).reshape(m_cnt, 2)
            delays = [float(dm[l_idx, 0]), float(dm[l_idx, 1]), float(dm[r_idx, 0]), float(dm[r_idx, 1])]

        min_d = min(delays)
        if min_d < -64.0 or max(delays) > sr * 0.5:
            raise ValueError(N_("SOFA Data.Delay value is outside a valid acoustic range"))
        base_d = min(0.0, min_d)
        rel_delays = [d - base_d for d in delays]
        max_int_d = max(int(math.ceil(d)) for d in rel_delays)
        out_len = int(h.N) + max_int_d + 2 * _FRAC_HALF_TAPS
        if out_len <= 0 or out_len > int(sr * _MAX_DUR_SEC):
            raise ValueError(N_("HRIR length after applying delay exceeds the 2.5 s limit"))

        baked = np.stack([_apply_fractional_delay(raw_irs[c], rel_delays[c], out_len) for c in range(4)], axis=1)
        if not np.all(np.isfinite(baked)):
            raise ValueError(N_("Non-finite values occurred during HRIR fractional delay processing"))
        max_abs = float(np.max(np.abs(baked)))
        if max_abs <= 1e-6 or max_abs > _MAX_ABS_SAMPLE:
            raise _TextError(N_("Abnormal HRIR peak amplitude ({peak})"), peak=f"{max_abs:.4g}")
        if float(np.max(np.abs(baked[:, 0]))) <= 1e-6 or float(np.max(np.abs(baked[:, 3]))) <= 1e-6:
            raise ValueError(N_("Ipsilateral ear channel of HRIR contains no valid signal"))

        out_f32 = baked.astype("<f4", copy=False)
        with open(out_f32_path, "wb") as out_f:
            out_f.write(out_f32.tobytes())
            out_f.flush()

        return {
            "ok": True,
            "conventions": conv,
            "samplerate": sr,
            "frames": out_len,
            "channels": 4,
            "angle_deg": round(angle_deg, 2),
            "angle_req_deg": round(angle_deg, 2),
            "left_actual_deg": round(l_az, 2),
            "right_actual_deg": round(r_az, 2),
            "left_err_deg": round(l_err, 2),
            "right_err_deg": round(r_err, 2),
            "delays_samples": [round(d, 4) for d in rel_delays],
            "m_count": int(h.M),
            "orig_n": int(h.N),
        }
    finally:
        lib.mysofa_free(hrtf_ptr)


def main() -> int:
    if len(sys.argv) != 4:
        sys.stdout.write(json.dumps({"ok": False, "error": "invalid args"}) + "\n")
        return 2
    _apply_rlimits()
    try:
        info = _extract_sofa(sys.argv[1], sys.argv[2], float(sys.argv[3]))
        sys.stdout.write(json.dumps(info, ensure_ascii=False) + "\n")
        return 0
    except Exception as exc:
        report = {"ok": False, "error": str(exc)}
        if isinstance(exc, _TextError):
            report["values"] = exc.values
        sys.stdout.write(json.dumps(report, ensure_ascii=False) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
